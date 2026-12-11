# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""The parent app's screens: /parent/home, /parent/profile (+ PDF and
documents), /parent/exams, /parent/assessments, /parent/teachers,
/parent/communication, PTM remarks and /parent/fees, plus "Write message
to Teacher" with a subject on /messages/threads."""
import base64
from datetime import timedelta

from odoo import fields
from odoo.tests import tagged

from odoo.addons.mail.tests.common import mail_new_test_user

from .common import ApiSupportHttpCase

PASSWORD = 'ParentApp1!'
PDF = b'%PDF-1.4\n%test\n'


@tagged('post_install', '-at_install')
class TestParentAppScreensApi(ApiSupportHttpCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env
        cls.parent_user = mail_new_test_user(env, login='pa_parent', password=PASSWORD, groups='base.group_portal')
        cls.other_user = mail_new_test_user(env, login='pa_other', password=PASSWORD, groups='base.group_portal')
        cls.teacher_user = mail_new_test_user(env, login='pa_teacher', password=PASSWORD,
                                              groups='base.group_user,openeducat_core.group_op_faculty')
        cls.outsider_user = mail_new_test_user(env, login='pa_outsider', password=PASSWORD,
                                               groups='base.group_user,openeducat_core.group_op_faculty')
        cls.faculty = cls._create_faculty(cls.teacher_user, first_name='Devika', last_name='Sharma')
        cls.outsider = cls._create_faculty(cls.outsider_user, first_name='Out', last_name='Sider')

        today = fields.Date.today()
        cls.year = env['op.academic.year'].create({
            'name': 'PA Year', 'start_date': today - timedelta(days=120), 'end_date': today + timedelta(days=240)})
        cls.course, cls.batch = cls._create_class('PA')
        cls.batch.class_teacher_id = cls.faculty
        cls.subject = env['op.subject'].create({'name': 'PA Science', 'code': 'PASCI'})
        cls.course.subject_ids = cls.subject
        board = env['bxi.board'].create({'name': 'PA Board'})
        curriculum = env['bxi.curriculum'].create({'name': 'PA Curriculum', 'board_id': board.id,
                                                   'description': 'Test', 'class_ids': [(6, 0, cls.course.ids)]})
        curriculum.approval_status = 'approved'
        env['bxi.subject.mapping'].create({'subject_id': cls.subject.id, 'class_id': cls.course.id,
                                           'teacher_id': cls.faculty.id, 'curriculum_id': curriculum.id})

        cls.student = cls._create_student('PA-001', first_name='Aarav', last_name='Sharma')
        cls.sibling = cls._create_student('PA-002', first_name='Isha', last_name='Sharma')
        cls._enroll(cls.student, cls.course, cls.batch)
        cls._enroll(cls.sibling, cls.course, cls.batch)
        father = env['op.parent.relationship'].search([('name', '=', 'Father')], limit=1) or \
            env['op.parent.relationship'].create({'name': 'Father'})
        cls.parent = env['op.parent'].create({
            'name': cls.parent_user.partner_id.id, 'relationship_id': father.id, 'user_id': cls.parent_user.id,
            'mobile': '+91 98111 22233', 'student_ids': [(6, 0, (cls.student | cls.sibling).ids)],
        })
        cls.other_student = cls._create_student('PA-003', first_name='Other')
        cls._create_parent(cls.other_user, cls.other_student)

        emergency = env['res.partner'].create({'name': 'Uncle Raj', 'phone': '+91 90000 11111'})
        cls.student.write({
            'emergency_contact': emergency.id, 'emergency_contact_relation': 'Uncle', 'bxi_house': 'Blue House',
            'blood_group': 'B+', 'birth_date': '2011-06-14',
            'birth_certificate_ids': [(0, 0, {'name': 'birth.pdf', 'raw': PDF, 'mimetype': 'application/pdf'})],
        })

    def _get(self, url, login='pa_parent'):
        return self.url_open(url, headers=self._headers(login, PASSWORD))

    def _post(self, url, body=None, login='pa_parent'):
        return self.url_open(url, headers=self._headers(login, PASSWORD), json=body or {}, method='POST')

    def _data(self, resp, status=200):
        self.assertEqual(resp.status_code, status, resp.text[:800])
        return resp.json()['data']

    def _error(self, resp, status, code):
        self.assertEqual(resp.status_code, status, resp.text[:500])
        self.assertEqual(resp.json()['error']['code'], code)

    # -- access ---------------------------------------------------------------------

    def test_every_screen_needs_the_child(self):
        for url in ('/api/v1/parent/home', '/api/v1/parent/profile', '/api/v1/parent/exams',
                    '/api/v1/parent/assessments', '/api/v1/parent/teachers', '/api/v1/parent/communication',
                    '/api/v1/parent/fees'):
            # Two children: which one must be said.
            self._error(self._get(url), 400, 'missing_student_id')
            # Someone else's child.
            self._error(self._get('%s?student_id=%s' % (url, self.other_student.id)), 403, 'forbidden')
            self._error(self._get('%s?student_id=abc' % url), 400, 'invalid_student_id')
            self._data(self._get('%s?student_id=%s' % (url, self.student.id)))
            self.assertEqual(self.url_open(url).status_code, 401)

    # -- dashboard ------------------------------------------------------------------

    def test_home(self):
        tomorrow = fields.Datetime.now() + timedelta(days=1)
        self.env['bxi.ptm.meeting'].create({
            'name': 'Term PTM', 'start_datetime': tomorrow, 'end_datetime': tomorrow + timedelta(hours=3),
            'venue': 'Hall', 'class_ids': [(6, 0, self.course.ids)]})
        data = self._data(self._get('/api/v1/parent/home?student_id=%s' % self.student.id))
        self.assertEqual({c['id'] for c in data['children']}, {self.student.id, self.sibling.id})
        self.assertEqual([c['selected'] for c in data['children'] if c['id'] == self.student.id], [True])
        self.assertEqual(data['student']['name'], self.student.name)
        self.assertEqual(data['student']['class_label'], 'PA Class – PA Section')
        self.assertIn('Term PTM', [item['title'] for item in data['upcoming_events']])
        self.assertEqual(data['academic_progress']['subjects'], [])
        self.assertIsNone(data['fees']['next_due'])
        self.assertIn('/api/v1/parent/timetable?student_id=%s' % self.student.id, data['links']['timetable'])
        self.assertIn('month=', data['links']['attendance_calendar'])

    # -- profile --------------------------------------------------------------------

    def test_profile(self):
        data = self._data(self._get('/api/v1/parent/profile?student_id=%s' % self.student.id))
        self.assertEqual(data['student']['admission_number'], 'PA-001')
        self.assertEqual(data['basic_details']['blood_group'], 'B+')
        self.assertEqual(data['basic_details']['birth_date'], '2011-06-14')
        school = data['school_details']
        self.assertEqual(school['board']['name'], 'PA Board')
        self.assertEqual(school['house'], 'Blue House')
        self.assertEqual(school['medium'], self.env.company.bxi_school_medium)
        self.assertEqual(data['parent_guardian']['father_name'], self.parent_user.partner_id.name)
        self.assertEqual(data['parent_guardian']['contact_number'], '+91 98111 22233')
        self.assertEqual(data['emergency'], {'name': 'Uncle Raj', 'phone': '+91 90000 11111', 'relationship': 'Uncle'})
        slots = {slot['key']: slot for slot in data['documents']}
        self.assertEqual(list(slots), ['birth_certificate', 'aadhaar_card', 'id_proof', 'previous_report_card'])
        self.assertTrue(slots['birth_certificate']['uploaded'])
        self.assertFalse(slots['aadhaar_card']['uploaded'])
        url = slots['birth_certificate']['files'][0]['url']
        resp = self._get(url)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.content, PDF)
        # A file the family uploaded opens from its signed link, no header.
        upload = self.env['bxi.student.document'].create({
            'student_id': self.student.id, 'name': 'id.pdf', 'doc_type': 'id_proof',
            'file': base64.b64encode(PDF)})
        data = self._data(self._get('/api/v1/parent/profile?student_id=%s' % self.student.id))
        family = [f for slot in data['documents'] if slot['key'] == 'id_proof' for f in slot['files']]
        self.assertEqual([(f['id'], f['source']) for f in family], [(upload.id, 'family')])
        self.assertIn('token=', family[0]['url'])
        opened = self.url_open(family[0]['url'])
        self.assertEqual(opened.status_code, 200, opened.text[:300])
        self.assertEqual(opened.content, PDF)
        # Another family cannot open it.
        self._error(self._get(url, login='pa_other'), 403, 'forbidden')
        # Not one of the student's files.
        stray = self.env['ir.attachment'].create({'name': 'x.pdf', 'raw': PDF})
        self._error(self._get('/api/v1/parent/profile/documents/%s?student_id=%s' % (stray.id, self.student.id)),
                    404, 'not_found')

    def test_profile_medium_override_and_admin_fields(self):
        self.sibling.bxi_medium = 'Hindi'
        data = self._data(self._get('/api/v1/parent/profile?student_id=%s' % self.sibling.id))
        self.assertEqual(data['school_details']['medium'], 'Hindi')
        self.assertIsNone(data['emergency']['name'])

    def test_profile_pdf(self):
        resp = self._get('/api/v1/parent/profile/pdf?student_id=%s' % self.student.id)
        self.assertEqual(resp.status_code, 200, resp.text[:300])
        self.assertTrue(resp.content)  # HTML in tests: no PDF engine there

    # -- exams / assessments --------------------------------------------------------

    def _exam_session(self):
        exam_type = self.env['op.exam.type'].create({'name': 'Unit Test', 'code': 'PAUT'})
        today = fields.Date.today()
        session = self.env['op.exam.session'].create({
            'name': 'PA Unit Test 1', 'course_id': self.course.id, 'batch_id': self.batch.id, 'exam_code': 'PAUT1',
            'start_date': today - timedelta(days=1), 'end_date': today + timedelta(days=10),
            'exam_type': exam_type.id, 'state': 'schedule'})
        start = fields.Datetime.now() + timedelta(days=2)
        exam = self.env['op.exam'].create({
            'session_id': session.id, 'subject_id': self.subject.id, 'exam_code': 'PAUT1-SCI',
            'start_time': start, 'end_time': start + timedelta(hours=2), 'name': 'Science Unit Test',
            'total_marks': 40, 'min_marks': 14})
        exam.state = 'schedule'
        return session, exam

    def test_exams(self):
        session, exam = self._exam_session()
        data = self._data(self._get('/api/v1/parent/exams?student_id=%s' % self.student.id))
        self.assertEqual([e['id'] for e in data['upcoming_exams']], [exam.id])
        self.assertEqual(data['upcoming_exams'][0]['exam_type']['name'], 'Unit Test')
        self.assertIsNone(data['marks_overview'])
        terms = data['report_cards']['terms']
        self.assertEqual([(t['session']['id'], t['status']) for t in terms], [(session.id, 'pending')])
        self._error(self._get('/api/v1/parent/exams?student_id=%s&academic_year_id=999999' % self.student.id),
                    400, 'invalid_academic_year_id')

    def test_assessments(self):
        _session, exam = self._exam_session()
        self.env['bxi.student.remark'].create({
            'student_id': self.student.id, 'faculty_id': self.faculty.id, 'subject_id': self.subject.id,
            'academic_year_id': self.year.id, 'remark': 'Understands concepts but needs practice in numericals.'})
        data = self._data(self._get('/api/v1/parent/assessments?student_id=%s' % self.student.id))
        upcoming = [row for row in data['upcoming'] if row['kind'] == 'exam']
        self.assertEqual(upcoming[0]['id'], exam.id)
        self.assertEqual(upcoming[0]['title'], 'PA Science – Unit Test')
        self.assertEqual(data['subject_performance']['remarks'][0]['subject']['name'], 'PA Science')
        self.assertEqual(data['insight']['trend']['key'], None)
        self.assertEqual(data['recent'], [])

    # -- teachers, messages, PTM ----------------------------------------------------

    def test_teachers_and_message_with_subject(self):
        data = self._data(self._get('/api/v1/parent/teachers?student_id=%s' % self.student.id))
        teacher = [t for t in data['teachers'] if t['id'] == self.faculty.id][0]
        self.assertEqual(teacher['role'], 'Class Teacher')
        self.assertIsNone(teacher['thread_id'])

        self._error(self._post('/api/v1/messages/threads', {
            'student_id': self.student.id, 'teacher_id': self.faculty.id, 'subject': 'Maths'}), 400, 'missing_message')
        self._error(self._post('/api/v1/messages/threads', {
            'student_id': self.student.id, 'teacher_id': self.faculty.id, 'subject': 'x' * 201, 'message': 'Hi'}),
            400, 'invalid_subject')
        sent = self._data(self._post('/api/v1/messages/threads', {
            'student_id': self.student.id, 'teacher_id': self.faculty.id,
            'subject': 'Numericals', 'message': 'How can we help with numericals?'}))
        self.assertTrue(sent['message_id'])
        thread = self.env['bxi.message.thread'].browse(sent['thread_id'])
        self.assertEqual(thread.subject, 'Numericals')
        self.assertEqual(thread.message_ids.subject, 'Numericals')
        data = self._data(self._get('/api/v1/parent/teachers?student_id=%s' % self.student.id))
        self.assertEqual([t['thread_id'] for t in data['teachers'] if t['id'] == self.faculty.id], [thread.id])

        # The teacher answers: it shows under "Message from Teachers", unread.
        self._data(self._post('/api/v1/messages/threads/%s/messages' % thread.id,
                              {'body': 'Please ensure regular practice of numericals.'}, login='pa_teacher'))
        data = self._data(self._get('/api/v1/parent/communication?student_id=%s' % self.student.id))
        self.assertEqual(data['messages_from_teachers'][0]['role'], 'Class Teacher')
        self.assertEqual(data['messages_from_teachers'][0]['body'], 'Please ensure regular practice of numericals.')
        self.assertEqual(data['status']['unread_messages'], 1)
        self.assertTrue(data['status']['last_teacher_interaction'])
        threads = self._data(self._get('/api/v1/messages/threads'))['threads']
        self.assertEqual([t['subject'] for t in threads if t['id'] == thread.id], ['Numericals'])

    def test_ptm_information_and_remarks(self):
        now = fields.Datetime.now()
        upcoming = self.env['bxi.ptm.meeting'].create({
            'name': 'Next PTM', 'start_datetime': now + timedelta(days=3), 'end_datetime': now + timedelta(days=3, hours=3),
            'venue': 'Online', 'mode': 'online', 'meeting_url': 'https://meet.example.com/pa',
            'class_ids': [(6, 0, self.course.ids)]})
        previous = self.env['bxi.ptm.meeting'].create({
            'name': 'Last PTM', 'start_datetime': now - timedelta(days=30), 'end_datetime': now - timedelta(days=30) + timedelta(hours=3),
            'venue': 'Hall', 'class_ids': [(6, 0, self.course.ids)]})
        url = '/api/v1/academic/ptm-meetings/%s/remarks' % previous.id
        self._error(self._post(url, {'student_id': self.student.id, 'remark': 'Good'}), 403, 'forbidden')
        self._error(self._post(url, {'student_id': self.student.id, 'remark': 'Good'}, login='pa_outsider'), 403,
                    'forbidden')
        self._error(self._post(url, {'student_id': self.student.id, 'remark': ' '}, login='pa_teacher'), 400,
                    'missing_remark')
        self._error(self._post(url, {'student_id': self.other_student.id, 'remark': 'x'}, login='pa_teacher'), 400,
                    'not_invited')
        self._data(self._post(url, {'student_id': self.student.id, 'remark': 'Good progress'}, login='pa_teacher'),
                   201)
        again = self._data(self._post(url, {'student_id': self.student.id, 'remark': 'Good progress shown'},
                                      login='pa_teacher'))
        self.assertEqual(again['remark'], 'Good progress shown')
        self.assertEqual(len(self._data(self._get(url, login='pa_teacher'))['remarks']), 1)
        self.assertEqual(self._data(self._get(url, login='pa_outsider'))['remarks'], [])

        data = self._data(self._get('/api/v1/parent/communication?student_id=%s' % self.student.id))
        self.assertEqual(data['ptm']['upcoming']['id'], upcoming.id)
        self.assertEqual(data['ptm']['upcoming']['mode'], {'key': 'online', 'label': 'Online'})
        self.assertEqual(data['ptm']['upcoming']['meeting_url'], 'https://meet.example.com/pa')
        self.assertEqual(data['ptm']['previous']['id'], previous.id)
        self.assertEqual(data['ptm']['previous']['remarks'][0]['remark'], 'Good progress shown')

    # -- fees -----------------------------------------------------------------------

    def test_fees(self):
        env = self.env
        tuition = env['product.product'].create({'name': 'PA Tuition', 'property_account_income_id': self.income_account.id,
                                                 'taxes_id': [(5, 0, 0)]})
        transport = env['product.product'].create({'name': 'PA Transport',
                                                   'property_account_income_id': self.income_account.id,
                                                   'taxes_id': [(5, 0, 0)]})
        structure = env['op.fees.terms'].create({
            'name': 'PA Structure', 'code': 'PAFS', 'fees_terms': 'fixed_date',
            'line_ids': [(0, 0, {'due_date': fields.Date.today(), 'value': 100.0})],
            'category_line_ids': [
                (0, 0, {'category_id': env['bxi.fee.category'].create({
                    'name': 'PA Tuition', 'code': 'PATU', 'product_id': tuition.id}).id, 'amount': 12000.0}),
                (0, 0, {'category_id': env['bxi.fee.category'].create({
                    'name': 'PA Transport', 'code': 'PATR', 'product_id': transport.id}).id, 'amount': 3000.0}),
            ],
            'installment_type': 'one_time', 'first_due_date': fields.Date.today(), 'allow_partial_payment': True,
        })
        structure._sync_category_lines_to_elements()
        lines = env['op.student.fees.details']
        for months in (0, 1):
            lines |= env['op.student.fees.details'].create({
                'student_id': self.student.id, 'fees_line_id': structure.line_ids[0].id, 'product_id': tuition.id,
                'amount': 7500.0, 'date': fields.Date.today() + timedelta(days=31 * months), 'state': 'draft'})
        data = self._data(self._get('/api/v1/parent/fees?student_id=%s' % self.student.id))
        heads = {h['name']: h['amount'] for h in data['fee_details']['heads']}
        self.assertEqual(heads, {'PA Tuition': 12000.0, 'PA Transport': 3000.0})
        self.assertEqual(data['fee_details']['total'], 15000.0)
        self.assertEqual([row['id'] for row in data['fee_summary']], lines.ids)
        self.assertTrue(all(row['selectable'] and row['status'] == 'pending' for row in data['fee_summary']))
        self.assertEqual(data['next_due']['id'], lines[0].id)
        self.assertEqual(data['totals']['pending'], 15000.0)
        self.assertEqual(data['payment_history'], [])
        self.assertIn('available', data['online_payment'])
        # The sibling has none.
        other = self._data(self._get('/api/v1/parent/fees?student_id=%s' % self.sibling.id))
        self.assertEqual(other['fee_summary'], [])

    def test_timetable_live_flag(self):
        data = self._data(self._get('/api/v1/parent/timetable?student_id=%s' % self.student.id))
        self.assertIn('now', data)
        self.assertTrue(all('is_live' in row for row in data['sessions']))
