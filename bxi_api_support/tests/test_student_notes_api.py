# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""Student-wise subject notes: the list by subject, one note with its file
links, read marks, and who may open and write study notes."""
from unittest.mock import patch

from odoo.tests import tagged

from odoo.addons.mail.tests.common import mail_new_test_user

from ..controllers import file_links
from .common import ApiSupportHttpCase

PDF = b'%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n'
URL = '/api/v1/student/notes'


@tagged('post_install', '-at_install')
class TestStudentNotesApi(ApiSupportHttpCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()

        def user(login, groups):
            return mail_new_test_user(cls.env, login=login, password='NotesPass1!', groups=groups)

        teacher_groups = 'base.group_user,openeducat_core.group_op_faculty'
        cls.student_user = user('sn_student', 'base.group_portal')
        cls.other_user = user('sn_other', 'base.group_portal')
        cls.parent_user = user('sn_parent', 'base.group_portal')
        cls.teacher_user = user('sn_teacher', teacher_groups)
        cls.stranger_user = user('sn_stranger', teacher_groups)
        user('sn_coord', 'base.group_user,bxi_academic_management.group_academic_coordinator')
        user('sn_office', 'base.group_user,openeducat_core.group_op_back_office_admin')
        cls.course, cls.section = cls._create_class('SN9')
        cls.section_b = cls.env['op.batch'].create({
            'name': 'SN9 B', 'code': 'SN9-B2', 'course_id': cls.course.id,
            'start_date': '2026-01-01', 'end_date': '2027-12-31'})
        Subject = cls.env['op.subject']
        cls.maths = Subject.create({'name': 'SN Mathematics', 'code': 'SN-MATH'})
        cls.science = Subject.create({'name': 'SN Science', 'code': 'SN-SCI'})
        cls.art = Subject.create({'name': 'SN Art', 'code': 'SN-ART'})
        cls.course.subject_ids = [(6, 0, (cls.maths | cls.science | cls.art).ids)]
        cls.student = cls._create_student('SN-001', first_name='Riya', user=cls.student_user)
        cls.enrollment = cls._enroll(cls.student, cls.course, cls.section)
        cls.other = cls._create_student('SN-002', first_name='Other', user=cls.other_user)
        cls._enroll(cls.other, cls.course, cls.section_b)
        cls._create_parent(cls.parent_user, cls.student)
        cls.teacher = cls._create_faculty(cls.teacher_user)
        cls.section.class_teacher_id = cls.teacher
        cls.stranger = cls._create_faculty(cls.stranger_user)
        board = cls.env['bxi.board'].create({'name': 'SN Board'})
        curriculum = cls.env['bxi.curriculum'].create({
            'name': 'SN Curriculum', 'board_id': board.id, 'description': 'x',
            'class_ids': [(6, 0, cls.course.ids)]})
        cls.env['bxi.subject.mapping'].create({
            'subject_id': cls.maths.id, 'class_id': cls.course.id, 'teacher_id': cls.teacher.id,
            'curriculum_id': curriculum.id})
        cls.algebra = cls._note('Algebra', cls.maths, '2026-11-01 06:00:00', chapter='Chapter 1', priority='high',
                                files=['Sheet.pdf'], tags=['Exam Topic'])
        cls.geometry = cls._note('Geometry', cls.maths, '2026-11-10 20:00:00', chapter='Chapter 2')
        cls.cells = cls._note('Cells', cls.science, '2026-11-05 06:00:00', teacher=cls.stranger, summary='Biology')
        cls.draft = cls._note('Draft', cls.maths, False, state='draft')
        cls.note_b = cls._note('Only section B', cls.maths, '2026-11-06 06:00:00', sections=cls.section_b)

    @classmethod
    def _note(cls, name, subject, published, teacher=None, sections=None, files=(), tags=(), state='published', **vals):
        return cls.env['bxi.study.note'].create(dict({
            'name': name, 'subject_id': subject.id, 'course_id': cls.course.id,
            'faculty_id': (teacher or cls.teacher).id, 'state': state, 'publish_date': published,
            'batch_ids': [(6, 0, sections.ids if sections else [])], 'content': '<p>%s text</p>' % name,
            'tag_ids': [(0, 0, {'name': tag}) for tag in tags],
            'attachment_ids': [(0, 0, {'name': f, 'raw': PDF, 'mimetype': 'application/pdf'}) for f in files],
        }, **vals))

    def _get(self, url, login='sn_student'):
        return self.url_open(url, headers=self._headers(login, 'NotesPass1!'))

    def _post(self, url, body=None, login='sn_student'):
        return self.url_open(url, headers=self._headers(login, 'NotesPass1!'), json=body or {}, method='POST')

    def _data(self, resp, status=200):
        self.assertEqual(resp.status_code, status, resp.text)
        return resp.json()['data']

    def _error(self, resp, status, code):
        self.assertEqual((resp.status_code, resp.json()['error']['code']), (status, code), resp.text)

    def _ids(self, query, login='sn_student'):
        return [n['id'] for s in self._data(self._get('%s?%s' % (URL, query), login))['subjects'] for n in s['notes']]

    # -- list ---------------------------------------------------------------------

    def test_list_by_subject(self):
        resp = self._get(URL)
        data = self._data(resp)
        self.assertEqual([(s['name'], s['note_count'], s['unread'], [n['title'] for n in s['notes']])
                          for s in data['subjects']],
                         [('SN Art', 0, 0, []), ('SN Mathematics', 2, 2, ['Geometry', 'Algebra']),
                          ('SN Science', 1, 1, ['Cells'])])
        self.assertEqual((data['total_notes'], data['unread'], data['student']['id']), (3, 3, self.student.id))
        self.assertEqual(resp.json()['meta'], {'total': 3, 'limit': None, 'offset': 0})
        row = data['subjects'][1]['notes'][1]
        self.assertEqual((row['chapter'], row['attachment_count'], row['read'], row['read_on'], row['details_url']),
                         ('Chapter 1', 1, False, None, '%s/%s' % (URL, self.algebra.id)))
        self.assertIn(self.note_b.id, self._ids('', 'sn_other'))

    def test_only_the_students_own_subjects_when_chosen(self):
        self.enrollment.subject_ids = [(6, 0, self.maths.ids)]
        self.assertEqual([s['name'] for s in self._data(self._get(URL))['subjects']],
                         ['SN Mathematics', 'SN Science'], 'Art was not chosen; Science has a note.')

    def test_filters(self):
        algebra, geometry, cells = self.algebra.id, self.geometry.id, self.cells.id
        self.algebra.bookmark_user_ids = [(4, self.student_user.id)]
        for query, expected in (
                ('subject_id=%s' % self.science.id, [cells]), ('chapter=chapter 2', [geometry]),
                ('tag=exam', [algebra]), ('priority=high', [algebra]), ('teacher_id=%s' % self.stranger.id, [cells]),
                ('q=biology', [cells]), ('q=%00', [geometry, algebra, cells]), ('bookmarked=1', [algebra]),
                ('date_from=2026-11-05', [geometry, cells]), ('date_to=2026-11-05', [algebra, cells]),
                ('date_from=2026-11-05&date_to=2026-11-05', [cells]),
                ('subject_id=%s&q=algebra' % self.maths.id, [algebra]), ('q=nothing', [])):
            self.assertEqual(self._ids(query), expected, query)
        self.assertEqual([s['name'] for s in self._data(self._get(URL + '?q=biology'))['subjects']], ['SN Science'])
        data = self._data(self._get('%s?subject_id=%s' % (URL, self.art.id)))
        self.assertEqual([(s['name'], s['note_count']) for s in data['subjects']], [('SN Art', 0)])

    def test_dates_are_the_callers_days(self):
        self.student_user.tz = 'Asia/Kolkata'
        # 20:00 UTC on the 10th is already the 11th in India.
        self.assertEqual(self._ids('date_from=2026-11-11&date_to=2026-11-11'), [self.geometry.id])
        self.assertEqual(self._ids('date_from=2026-11-10&date_to=2026-11-10'), [])

    def test_paging_keeps_the_counts(self):
        resp = self._get(URL + '?limit=1&offset=1')
        data = self._data(resp)
        self.assertEqual([n['id'] for s in data['subjects'] for n in s['notes']], [self.algebra.id])
        self.assertEqual((data['total_notes'], data['subjects'][1]['note_count']), (3, 2))
        self.assertEqual(resp.json()['meta'], {'total': 3, 'limit': 1, 'offset': 1})

    def test_wrong_values(self):
        for query, code in (
                ('subject_id=abc', 'invalid_subject_id'), ('subject_id=99999999', 'invalid_subject_id'),
                ('teacher_id=99999999', 'invalid_teacher_id'), ('priority=low', 'invalid_priority'),
                ('date_from=hello', 'invalid_date_from'), ('date_to=2026-02-31', 'invalid_date_to'),
                ('date_to=9999-12-31', 'invalid_date_to'), ('limit=x', 'invalid_limit')):
            self._error(self._get('%s?%s' % (URL, query)), 400, code)

    def test_blank_values_mean_not_given(self):
        # Apps send unused filters blank: `?x=` is the same as no `x`.
        everything = self._ids('')
        blank = 'subject_id=&teacher_id=&priority=&tag=&q=&date_from=&date_to=&bookmarked=&limit=&offset=&view='
        self.assertEqual(self._ids(blank), everything)
        self.assertEqual(self._ids('limit=%20&offset='), everything)
        # A blank value beside a real one changes nothing either.
        self.assertEqual(self._ids('subject_id=%s&date_from=' % self.maths.id), self._ids('subject_id=%s' % self.maths.id))
        # Staff still have to say which student: blank is the same as missing.
        self._error(self._get(URL + '?student_id=', 'sn_office'), 400, 'missing_student_id')

    def test_who_may_ask(self):
        ask = 'student_id=%s' % self.student.id
        self.assertEqual(self.url_open(URL).status_code, 401)
        for login in ('sn_parent', 'sn_teacher', 'sn_coord', 'sn_office'):
            self.assertEqual(len(self._ids(ask, login)), 3, login)
        self.assertEqual(len(self._ids('', 'sn_parent')), 3)
        for login in ('sn_other', 'sn_stranger'):
            self._error(self._get('%s?%s' % (URL, ask), login), 403, 'forbidden')
        self._error(self._get(URL, 'sn_office'), 400, 'missing_student_id')
        self.enrollment.state = 'finished'
        self.assertEqual(self._data(self._get(URL))['subjects'], [])

    # -- details and links --------------------------------------------------------

    def test_details_and_links(self):
        data = self._data(self._get('%s/%s' % (URL, self.algebra.id)))
        self.assertEqual((data['title'], data['read'], data['tags'], data['student']['id']),
                         ('Algebra', False, ['Exam Topic'], self.student.id))
        self.assertIn('Algebra text', data['content'])
        self.assertNotIn('attachments', data)
        file = data['files'][0]
        self.assertEqual((file['name'], file['kind']), ('Sheet.pdf', 'pdf'))
        view = self.url_open(file['view_url'])
        self.assertEqual((view.status_code, view.content), (200, PDF))
        self.assertTrue(view.headers['Content-Disposition'].startswith('inline'))
        self.assertIn('private', view.headers['Cache-Control'])
        self.assertTrue(self.url_open(file['download_url']).headers['Content-Disposition'].startswith('attachment'))
        # Odoo renders reports as HTML while tests run.
        pdf = self.url_open(data['pdf']['view_url'])
        self.assertEqual(pdf.status_code, 200, pdf.text)
        self.assertIn(b'Algebra', pdf.content)
        self.assertTrue(pdf.headers['Content-Disposition'].startswith('inline'))
        self.assertTrue(
            self.url_open(data['pdf']['download_url']).headers['Content-Disposition'].startswith('attachment'))

    def test_details_access(self):
        for hidden in (self.draft, self.note_b):
            self._error(self._get('%s/%s' % (URL, hidden.id)), 404, 'not_found')
        self._error(self._get('%s/999999' % URL), 404, 'not_found')
        ask = '%s/%s?student_id=%s' % (URL, self.algebra.id, self.student.id)
        for login in ('sn_parent', 'sn_teacher', 'sn_coord', 'sn_office'):
            data = self._data(self._get(ask, login))
            self.assertEqual(self.url_open(data['files'][0]['view_url']).status_code, 200, login)
        self._error(self._get(ask, 'sn_stranger'), 403, 'forbidden')

    def test_links_cannot_be_changed_or_outlive_access(self):
        data = self._data(self._get('%s/%s' % (URL, self.algebra.id)))
        url, pdf = data['files'][0]['view_url'], data['pdf']['view_url']
        file_id = data['files'][0]['id']
        base, token = url.split('?token=')
        for changed in (base, base + '?token=abc', url[:-1] + ('0' if url[-1] != '0' else '1'),
                        url.replace('notes/%s/' % self.algebra.id, 'notes/%s/' % self.cells.id),
                        pdf.split('?')[0] + '?token=' + token,                           # the file's, for the PDF
                        url.split('?')[0] + '?' + pdf.split('?')[1],                     # the PDF's, for the file
                        '%s/api/v1/student/books/%s/files/%s?token=%s' % (               # the note's, for a book
                            self.base_url(), self.algebra.id, file_id, token)):
            self._error(self.url_open(changed), 403, 'invalid_link')
        with patch.object(file_links, 'LINK_TTL', -1):
            old = self._data(self._get('%s/%s' % (URL, self.algebra.id)))['files'][0]['view_url']
        self._error(self.url_open(old), 403, 'link_expired')
        self.algebra.action_unpublish()
        for link in (url, pdf):
            self._error(self.url_open(link), 404, 'not_found')
        self.algebra.action_publish()
        self.assertEqual(self.url_open(url).status_code, 200)
        self.student_user.active = False
        self._error(self.url_open(url), 404, 'not_found')

    # -- read marks ---------------------------------------------------------------

    def test_read(self):
        url = '%s/%s/read' % (URL, self.algebra.id)
        first = self._data(self._post(url))
        self.assertEqual((first['id'], first['read']), (self.algebra.id, True))
        self.assertEqual(self._data(self._post(url)), first, 'The first time is kept.')
        self.assertEqual(self.env['bxi.study.note.read'].search_count([('note_id', '=', self.algebra.id)]), 1)
        data = self._data(self._get(URL))
        self.assertEqual((data['unread'], data['subjects'][1]['unread']), (2, 1))
        self.assertEqual(self._ids('unread=1'), [self.geometry.id, self.cells.id])
        # The parent sees what the child has read; a class mate is not affected.
        self.assertEqual(self._data(self._get('%s/%s' % (URL, self.algebra.id), 'sn_parent'))['read_on'],
                         first['read_on'])
        self.assertIn(self.algebra.id, self._ids('unread=1', 'sn_other'))

    def test_only_the_student_marks_as_read(self):
        for login in ('sn_parent', 'sn_teacher', 'sn_office'):
            self._error(self._post('%s/%s/read' % (URL, self.algebra.id), login=login), 403, 'forbidden')
        for hidden in (self.draft, self.note_b):
            self._error(self._post('%s/%s/read' % (URL, hidden.id)), 404, 'not_found')

    # -- /notes: access fixes -----------------------------------------------------

    def test_unpublished_note_is_for_its_teacher_and_coordinators(self):
        for login, status in (('sn_teacher', 200), ('sn_coord', 200), ('sn_stranger', 404), ('sn_office', 404),
                              ('sn_student', 404)):
            for path in ('', '/comments'):
                resp = self._get('/api/v1/notes/%s%s' % (self.draft.id, path), login)
                self.assertEqual(resp.status_code, status, (login, resp.text))

    def test_office_opens_a_published_note(self):
        self.assertEqual(self._data(self._get('/api/v1/notes/%s' % self.algebra.id, 'sn_office'))['title'], 'Algebra')
        self._error(self._post('/api/v1/notes/%s/update' % self.algebra.id, {'title': 'X'}, 'sn_office'), 403,
                    'forbidden')

    def test_related_notes_are_the_students_own(self):
        for url in ('/api/v1/notes/%s', URL + '/%s'):
            for login in ('sn_student', 'sn_parent'):
                related = self._data(self._get(url % self.algebra.id, login))['related']
                self.assertEqual([r['id'] for r in related], [self.geometry.id])
        related = self._data(self._get('/api/v1/notes/%s' % self.algebra.id, 'sn_teacher'))['related']
        self.assertEqual({r['id'] for r in related}, {self.geometry.id, self.note_b.id})

    def test_deleted_note_is_gone(self):
        self._data(self._post('/api/v1/notes/%s/delete' % self.algebra.id, login='sn_teacher'))
        for login in ('sn_teacher', 'sn_coord', 'sn_student'):
            self._error(self._get('/api/v1/notes/%s' % self.algebra.id, login), 404, 'not_found')
        self.assertNotIn(self.algebra.id, self._ids(''))

    def _create(self, subject, login='sn_teacher', **extra):
        return self._post('/api/v1/notes', dict({
            'title': 'New', 'subject_id': subject.id, 'class_id': self.course.id}, **extra), login)

    def test_teacher_writes_for_what_they_teach(self):
        self._data(self._create(self.maths), 201)
        self._error(self._create(self.art), 403, 'not_your_subject')
        self._error(self._create(self.maths, 'sn_stranger'), 403, 'not_your_subject')
        self._data(self._create(self.art, 'sn_coord', teacher_id=self.teacher.id), 201)
        # Class teacher (the class is theirs) with Art among their subjects.
        self.teacher.faculty_subject_ids = [(4, self.art.id)]
        self._data(self._create(self.art), 201)
        # The same subject, but not their class.
        self.stranger.faculty_subject_ids = [(4, self.art.id)]
        self._error(self._create(self.art, 'sn_stranger'), 403, 'not_your_subject')

    def test_timetable_counts_as_teaching(self):
        timing = self.env['op.timing'].search([('is_break', '=', False)], limit=1) or self.env['op.timing'].create(
            {'name': 'SN Period', 'hour': '9', 'minute': '00', 'am_pm': 'am', 'duration': 1.0})
        timetable = self.env['bxi.timetable'].create({'course_id': self.course.id, 'batch_id': self.section_b.id})
        self.env['bxi.timetable.line'].create({
            'timetable_id': timetable.id, 'day': 'monday', 'timing_id': timing.id, 'subject_id': self.science.id,
            'teacher_id': self.stranger.id})
        self._data(self._create(self.science, 'sn_stranger'), 201)

    def test_teacher_moves_a_note_only_to_what_they_teach(self):
        url = '/api/v1/notes/%s/update' % self.algebra.id
        self._error(self._post(url, {'subject_id': self.art.id}, 'sn_teacher'), 403, 'not_your_subject')
        self._data(self._post(url, {'title': 'Algebra 2'}, 'sn_teacher'))
        # A note of a subject they no longer teach can still be corrected.
        self._data(self._post('/api/v1/notes/%s/update' % self.cells.id, {'title': 'Cells 2'}, 'sn_stranger'))
        self._data(self._post(url, {'subject_id': self.art.id}, 'sn_coord'))
