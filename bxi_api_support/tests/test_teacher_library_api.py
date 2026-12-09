# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""The Digital Library for teachers and staff, who read as themselves, and
a Smart Book opened through an approved book request."""
import unittest
from datetime import timedelta

from odoo import fields
from odoo.exceptions import ValidationError
from odoo.tests import tagged

from odoo.addons.mail.tests.common import mail_new_test_user

from .common import ApiSupportHttpCase

PDF = b'%PDF-1.4 test '


@tagged('post_install', '-at_install')
class TestTeacherLibraryApi(ApiSupportHttpCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()

        def user(login, groups):
            return mail_new_test_user(cls.env, login=login, password='LibPass1!', groups=groups)

        cls.teacher_user = user('tlib_teacher', 'base.group_user,openeducat_core.group_op_faculty')
        cls.office_user = user('tlib_office', 'base.group_user,openeducat_core.group_op_back_office_admin')
        cls.physics = cls.env['op.subject'].create({'name': 'Tlib Physics', 'code': 'TLIB-PHY'})
        cls.history = cls.env['op.subject'].create({'name': 'Tlib History', 'code': 'TLIB-HIS'})
        cls.teacher = cls._create_faculty(cls.teacher_user, first_name='Tlib')
        cls.teacher.faculty_subject_ids = cls.physics
        cls.course, cls.section = cls._create_class('TLIB12')
        cls.other_course, _section = cls._create_class('TLIB11')
        genre = cls.env['op.media.genre'].create({'name': 'Tlib Genre'})

        def book(name, subject, course=None, curriculum=None):
            vals = {'name': name, 'subject_ids': [(6, 0, subject.ids)],
                    'attachment_ids': [(0, 0, {'name': '%s.pdf' % name, 'raw': PDF + name.encode(),
                                               'mimetype': 'application/pdf'})]}
            if course:
                vals['course_ids'] = [(6, 0, course.ids)]
            if curriculum:
                vals['curriculum_id'] = curriculum.id
            else:
                vals.update({'author_ids': [(0, 0, {'name': 'Tlib Author'})],
                             'publisher_ids': [(0, 0, {'name': 'Tlib Publisher'})], 'genre_id': genre.id})
            return cls.env['op.media'].create(vals)

        cls.reading = book('Tlib Optics', cls.physics)
        cls.recommended = book('Tlib Mechanics', cls.physics)
        cls.unrelated = book('Tlib Empires', cls.history)
        # Another genre: a book of the genre the teacher reads is recommended too.
        cls.unrelated.genre_id = cls.env['op.media.genre'].create({'name': 'Tlib Other Genre'})
        board = cls.env['bxi.board'].create({'name': 'Tlib Board'})
        curriculum = cls.env['bxi.curriculum'].create({'name': 'Tlib Curriculum', 'board_id': board.id,
                                                       'description': 'x', 'approval_status': 'approved'})
        cls.smart_book = book('Tlib Smart Physics', cls.physics, cls.other_course, curriculum)

    def _call(self, method, url, login='tlib_teacher', json=None):
        headers = self._headers(login, 'LibPass1!')
        if method == 'GET':
            return self.url_open(url, headers=headers)
        return self.url_open(url, json=json or {}, headers=headers)

    def test_teacher_reads_as_themselves(self):
        resp = self._call('POST', '/api/v1/library/catalog/%s/progress' % self.reading.id,
                          json={'current_page': 40, 'total_pages': 100, 'chapter': 'Chapter 3'})
        self.assertEqual(resp.status_code, 200, resp.text)
        self.assertEqual(resp.json()['data']['progress']['percent'], 40.0)
        progress = self.env['bxi.reading.progress'].search([('media_id', '=', self.reading.id)])
        self.assertEqual((progress.user_id, progress.student_id), (self.teacher_user, self.env['op.student']))

        resp = self._call('POST', '/api/v1/library/reading-list/%s' % self.recommended.id, json={'add': True})
        self.assertTrue(resp.json()['data']['in_reading_list'])
        listed = self._call('GET', '/api/v1/library/reading-list').json()['data']['books']
        self.assertEqual([b['id'] for b in listed], self.recommended.ids)

        data = self._call('GET', '/api/v1/library/digital').json()['data']
        self.assertEqual([b['id'] for b in data['continue_reading']], self.reading.ids)
        self.assertEqual((data['stats']['reading_now'], data['stats']['day_streak']), (1, 1))
        recommended = {b['id']: b for b in data['recommendations']}
        self.assertIn(self.recommended.id, recommended)
        self.assertNotIn(self.unrelated.id, recommended)
        self.assertEqual(recommended[self.recommended.id]['reason'], 'For your Tlib Physics lessons')

        # Office staff read as themselves too, apart from the teacher.
        office = self._call('GET', '/api/v1/library/digital', login='tlib_office').json()['data']
        self.assertEqual(office['continue_reading'], [])
        self.assertEqual(office['stats']['day_streak'], 0)

    def test_reader_row_belongs_to_one_reader(self):
        with self.assertRaises(ValidationError):
            self.env['bxi.reading.list.item'].create({'media_id': self.reading.id})

    def test_smart_book_opens_while_request_access_lasts(self):
        if 'bxi.library.book.request' not in self.env:
            raise unittest.SkipTest('Book requests are not installed.')
        url = '/api/v1/library/catalog/%s/file' % self.smart_book.id
        self.assertEqual(self._call('GET', url).status_code, 404)
        book_request = self.env['bxi.library.book.request'].create({
            'requester_user_id': self.teacher_user.id, 'media_id': self.smart_book.id, 'access_days': 15})
        book_request.action_approve()
        resp = self._call('GET', url)
        self.assertEqual(resp.status_code, 200, resp.text)
        self.assertTrue(resp.content.startswith(PDF))
        book_request.access_end = fields.Datetime.now() - timedelta(seconds=5)
        self.assertEqual(self._call('GET', url).status_code, 404)
