# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""Request Book Access: the form's choices, the new request fields,
REQ-LIB numbers, the timeline and the access window."""
from datetime import timedelta

from odoo import fields
from odoo.tests import HttpCase, tagged

from odoo.addons.mail.tests.common import mail_new_test_user


@tagged('post_install', '-at_install')
class TestRequestBookAccess(HttpCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.teacher_user = mail_new_test_user(
            cls.env, login='rba_teacher', groups='base.group_user', password='TeacherPass1!',
            email='rba.teacher@example.com')
        cls.librarian_user = mail_new_test_user(
            cls.env, login='rba_librarian',
            groups='base.group_user,bxi_library_book_request.group_book_request_librarian',
            password='LibrarianPass1!')
        cls.subject = cls.env['op.subject'].create({'name': 'Rba Physics', 'code': 'RBA-PHY'})
        cls.course = cls.env['op.course'].create({'name': 'Rba Grade 12', 'code': 'RBA-12',
                                                  'subject_ids': [(6, 0, cls.subject.ids)]})
        cls.faculty = cls.env['op.faculty'].create({
            'first_name': 'Rba', 'last_name': 'Teacher', 'birth_date': '1985-01-01', 'gender': 'male',
            'user_id': cls.teacher_user.id, 'faculty_subject_ids': [(6, 0, cls.subject.ids)],
        })
        genre = cls.env['op.media.genre'].create({'name': 'Rba Genre'})
        cls.media = cls.env['op.media'].create({
            'name': 'Introduction to Quantum Physics', 'genre_id': genre.id,
            'author_ids': [(6, 0, cls.env['op.author'].create({'name': 'Rba Author'}).ids)],
            'publisher_ids': [(6, 0, cls.env['op.publisher'].create({'name': 'Rba Pub'}).ids)],
            'attachment_ids': [(0, 0, {'name': 'quantum.pdf', 'raw': b'%PDF-1.4 test', 'mimetype': 'application/pdf'})],
        })
        cls.print_only = cls.env['op.media'].create({
            'name': 'Printed Atlas', 'genre_id': genre.id,
            'author_ids': [(0, 0, {'name': 'Rba Atlas Author'})], 'publisher_ids': [(0, 0, {'name': 'Rba Atlas Pub'})],
        })

    def _headers(self, login, password):
        resp = self.url_open('/api/v1/auth/login', json={'login': login, 'password': password})
        return {'Authorization': 'Bearer %s' % resp.json()['data']['token']}

    def _teacher(self):
        return self._headers('rba_teacher', 'TeacherPass1!')

    def _send(self, **values):
        payload = dict({'media_id': self.media.id, 'book_format': 'pdf', 'access_days': 30,
                        'purpose': 'course_study', 'course_id': self.course.id, 'subject_id': self.subject.id,
                        'notes': 'For chapter 4.', 'terms_accepted': True}, **values)
        return self.url_open('/api/v1/library/book-requests', json=payload, headers=self._teacher())

    def _error(self, resp, status, code):
        self.assertEqual(resp.status_code, status, resp.text)
        self.assertEqual(resp.json()['error']['code'], code, resp.text)

    def test_options(self):
        self.env['ir.config_parameter'].sudo().set_param('bxi_library_book_request.processing_time', '6-12 hours')
        resp = self.url_open('/api/v1/library/book-requests/options', headers=self._teacher())
        self.assertEqual(resp.status_code, 200, resp.text)
        data = resp.json()['data']
        self.assertEqual([f['key'] for f in data['formats']], ['pdf', 'epub', 'both'])
        self.assertEqual([d['days'] for d in data['access_durations']], [15, 30, 90])
        self.assertEqual(data['default_access_days'], 30)
        self.assertIn('course_study', [p['key'] for p in data['purposes']])
        self.assertEqual(data['processing_time'], '6-12 hours')
        self.assertEqual(data['requester']['role'], 'teacher')
        self.assertEqual(data['requester']['email'], 'rba.teacher@example.com')
        self.assertEqual([s['id'] for s in data['requester']['subjects']], self.subject.ids)
        self.assertTrue(data['terms'])

    def test_request_review_and_access(self):
        resp = self._send()
        self.assertEqual(resp.status_code, 200, resp.text)
        data = resp.json()['data']
        year = fields.Date.today().year
        self.assertTrue(data['number'].startswith('REQ-LIB-%s-' % year), data['number'])
        self.assertEqual((data['status'], data['book_format'], data['access_days']), ('pending', 'pdf', 30))
        self.assertEqual(data['purpose']['key'], 'course_study')
        self.assertEqual((data['course']['id'], data['subject']['id']), (self.course.id, self.subject.id))
        self.assertEqual(data['teacher']['id'], self.faculty.id)
        self.assertTrue(data['terms_accepted'])
        self.assertEqual([(s['key'], s['state']) for s in data['timeline']], [
            ('submitted', 'done'), ('under_review', 'current'), ('approved', 'upcoming'),
            ('access_granted', 'upcoming')])
        self.assertFalse(data['access']['active'])

        # One open request per book.
        self._error(self._send(), 409, 'duplicate_request')

        url = '/api/v1/library/book-requests/%s' % data['id']
        approved = self.url_open(url + '/approve', json={'notes': 'Enjoy.'},
                                 headers=self._headers('rba_librarian', 'LibrarianPass1!')).json()['data']
        self.assertEqual(approved['status'], 'approved')
        self.assertTrue(approved['access']['active'])
        self.assertEqual(approved['access']['days_left'], 30)
        self.assertEqual([s['state'] for s in approved['timeline']], ['done'] * 4)
        book_request = self.env['bxi.library.book.request'].browse(data['id'])
        self.assertAlmostEqual(book_request.access_end - book_request.access_start, timedelta(days=30),
                               delta=timedelta(seconds=1))
        self.assertTrue(self.env['bxi.library.book.request']._bxi_active_access(self.teacher_user, self.media))
        note = self.env['bxi.notification'].search([('user_id', '=', self.teacher_user.id),
                                                    ('res_model', '=', 'bxi.library.book.request')])
        self.assertEqual(len(note), 1)
        self._error(self._send(), 409, 'duplicate_request')

        # Once access ends the book closes and a new request may be sent.
        book_request.access_end = fields.Datetime.now() - timedelta(minutes=1)
        mine = self.url_open(url, headers=self._teacher()).json()['data']
        self.assertFalse(mine['access']['active'])
        self.assertEqual(mine['timeline'][-1]['key'], 'access_ended')
        self.assertFalse(self.env['bxi.library.book.request']._bxi_active_access(self.teacher_user, self.media))
        self.assertEqual(self._send(access_days=15).status_code, 200)

        listed = self.url_open('/api/v1/library/book-requests?status=pending&limit=5', headers=self._teacher()).json()
        self.assertEqual([r['access_days'] for r in listed['data']['requests']], [15])
        self.assertEqual(listed['meta']['total'], 1)
        self._error(self.url_open('/api/v1/library/book-requests?status=done', headers=self._teacher()), 400,
                    'invalid_status')

    def test_rejected_timeline(self):
        data = self._send().json()['data']
        url = '/api/v1/library/book-requests/%s' % data['id']
        rejected = self.url_open(url + '/reject', json={'notes': 'Not in stock.'},
                                 headers=self._headers('rba_librarian', 'LibrarianPass1!')).json()['data']
        self.assertEqual([(s['key'], s['state']) for s in rejected['timeline']], [
            ('submitted', 'done'), ('under_review', 'done'), ('rejected', 'done'), ('access_granted', 'skipped')])
        self.assertFalse(rejected['access']['active'])

    def test_refusals(self):
        self._error(self._send(book_format='mobi'), 400, 'invalid_book_format')
        self._error(self._send(access_days=45), 400, 'invalid_access_days')
        self._error(self._send(access_days=True), 400, 'invalid_access_days')
        self._error(self._send(purpose='fun'), 400, 'invalid_purpose')
        self._error(self._send(notes=5), 400, 'invalid_notes')
        self._error(self._send(notes='x' * 2001), 400, 'invalid_notes')
        self._error(self._send(course_id=999999), 400, 'invalid_course_id')
        self._error(self._send(subject_id='abc'), 400, 'invalid_subject_id')
        self._error(self._send(terms_accepted=False), 400, 'terms_required')
        self.assertEqual(self._send(access_days='90').json()['data']['access_days'], 90)

    def test_needs_a_digital_copy(self):
        self._error(self._send(media_id=self.print_only.id), 400, 'no_digital_copy')
        self._error(self._send(book_format='epub'), 400, 'format_unavailable')
        self._error(self._send(book_format='both'), 400, 'format_unavailable')
        self.media.attachment_ids = [(0, 0, {'name': 'quantum.epub', 'raw': b'PK epub',
                                             'mimetype': 'application/epub+zip'})]
        resp = self._send(book_format='both')
        self.assertEqual(resp.status_code, 200, resp.text)
        self.assertEqual(resp.json()['data']['book_format'], 'both')
