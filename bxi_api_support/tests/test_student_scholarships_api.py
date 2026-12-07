# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""The student app's Scholarship Tracking / Details screens, applying, the
file links, who may see what, and the deadline reminders."""
import base64
from datetime import timedelta
from unittest.mock import patch

from odoo import fields
from odoo.exceptions import ValidationError
from odoo.tests import tagged

from odoo.addons.mail.tests.common import mail_new_test_user

from ..controllers import file_links
from .common import ApiSupportHttpCase

PDF = b'%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n'
URL = '/api/v1/student/scholarships'


@tagged('post_install', '-at_install')
class TestStudentScholarshipsApi(ApiSupportHttpCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()

        def user(login, groups='base.group_portal'):
            return mail_new_test_user(cls.env, login=login, password='SchPass1!', groups=groups)

        cls.student_user = user('ss_student')
        cls.parent_user = user('ss_parent')
        cls.other_user = user('ss_other')
        cls.teacher_user = user('ss_teacher', 'base.group_user,openeducat_core.group_op_faculty')
        cls.staff_user = user('ss_staff', 'base.group_user,bxi_school_scholarship.group_scholarship_staff')
        user('ss_office', 'base.group_user,openeducat_core.group_op_back_office_admin')
        cls.course, cls.section = cls._create_class('SS9')
        cls.course_b, cls.section_b = cls._create_class('SS10')
        cls.student = cls._create_student('SS-001', first_name='Riya', user=cls.student_user)
        cls._enroll(cls.student, cls.course, cls.section)
        cls.sibling = cls._create_student('SS-003', first_name='Sib')
        cls._enroll(cls.sibling, cls.course_b, cls.section_b)
        cls.other = cls._create_student('SS-002', first_name='Other', user=cls.other_user)
        cls._enroll(cls.other, cls.course, cls.section)
        cls._create_parent(cls.parent_user, cls.student | cls.sibling)
        cls.teacher = cls._create_faculty(cls.teacher_user)
        cls.section.class_teacher_id = cls.teacher
        cls.today = fields.Date.today()
        cls.year = cls.env['op.academic.year'].create({
            'name': 'SS Year', 'start_date': cls.today - timedelta(days=60),
            'end_date': cls.today + timedelta(days=300)})
        cls.env['bxi.scholarship.program'].search([]).write({'is_published': False})
        cls.merit = cls._program('SS Merit', award_amount=15000, duration_years=4, deadline=20,
                                 requires_income_certificate=True, description='About merit',
                                 eligibility_ids=[(0, 0, {'kind': 'academic', 'name': 'GPA 3.8'}),
                                                  (0, 0, {'kind': 'additional', 'name': 'Community service'})],
                                 step_ids=[(0, 0, {'sequence': 1, 'name': 'Apply', 'kind': 'application'}),
                                           (0, 0, {'sequence': 2, 'name': 'Papers', 'kind': 'documents'}),
                                           (0, 0, {'sequence': 3, 'name': 'Interview', 'kind': 'interview'}),
                                           (0, 0, {'sequence': 4, 'name': 'Decision', 'kind': 'decision'})])
        cls.arts = cls._program('SS Arts', award_amount=8000, category='arts', award_period='one_time', deadline=5,
                                requires_essay=False, requires_marksheet=False)
        cls.closed = cls._program('SS Closed', deadline=-1)
        cls.hidden = cls._program('SS Hidden', is_published=False)
        cls.other_class = cls._program('SS Other class', course_ids=[(6, 0, cls.course_b.ids)])
        cls.office_draft = cls._office('draft')

    @classmethod
    def _program(cls, name, deadline=None, **vals):
        return cls.env['bxi.scholarship.program'].create(dict({
            # The older, short form: the full one is tested on its own.
            'form_personal': False, 'form_academic': False,
            'name': name, 'is_published': True, 'academic_year_id': cls.year.id, 'open_date': cls.today - timedelta(days=9)
            if deadline is None or deadline >= 0 else cls.today - timedelta(days=30),
            'deadline_date': cls.today + timedelta(days=deadline) if deadline is not None else False,
        }, **vals))

    @classmethod
    def _office(cls, status, **vals):
        return cls.env['bxi.student.scholarship'].create(dict({
            'student_id': cls.student.id, 'academic_year_id': cls.year.id, 'approval_status': status,
            'coverage_type': 'fixed_amount', 'fixed_amount': 500, 'valid_until': cls.today + timedelta(days=90),
        }, **vals))

    def _get(self, url='', login='ss_student'):
        return self.url_open(URL + url, headers=self._headers(login, 'SchPass1!'))

    def _post(self, url='', body=None, login='ss_student'):
        return self.url_open(URL + url, headers=self._headers(login, 'SchPass1!'), json=body or {}, method='POST')

    def _data(self, resp, status=200):
        self.assertEqual(resp.status_code, status, resp.text)
        return resp.json()['data']

    def _error(self, resp, status, code):
        self.assertEqual(resp.status_code, status, resp.text)
        self.assertEqual(resp.json()['error']['code'], code)

    def _start(self, program=None, **body):
        return self._data(self._post('', dict({'program_id': (program or self.merit).id}, **body)), 201)

    def _upload(self, scholarship_id, doc_type, content=PDF, name='file.pdf', login='ss_student'):
        return self._post('/%s/documents' % scholarship_id, {
            'doc_type': doc_type,
            'attachments': [{'name': name, 'data': base64.b64encode(content).decode()}]}, login)

    def _complete(self):
        app = self._start(essay='My essay')
        for doc_type in ('marksheet', 'income_certificate'):
            self._data(self._upload(app['id'], doc_type), 201)
        return app['id']

    # -- access -----------------------------------------------------------------

    def test_login_needed(self):
        for url in ('', '/export', '/programs', '/programs/1', '/resources', '/1', '/1/award-letter'):
            self.assertEqual(self.url_open(URL + url).status_code, 401, url)
        for url in ('', '/1/update', '/1/documents', '/1/documents/1/delete', '/1/submit'):
            self.assertEqual(self.url_open(URL + url, json={}, method='POST').status_code, 401, url)

    def test_teacher_and_office_are_refused(self):
        for login in ('ss_teacher', 'ss_office', 'ss_other'):
            self._error(self._get('?student_id=%s' % self.student.id, login), 403, 'forbidden')
            self._error(self._get('/programs?student_id=%s' % self.student.id, login), 403, 'forbidden')
            app = self._office('pending')
            self._error(self._get('/%s' % app.id, login), 404, 'not_found')
            self._error(self._get('/%s/award-letter' % app.id, login), 404, 'not_found')

    def test_scholarship_staff_reads_but_does_not_apply(self):
        self._data(self._get('?student_id=%s' % self.student.id, 'ss_staff'))
        app = self._start()
        self._data(self._get('/%s' % app['id'], 'ss_staff'))
        self._error(self._post('', {'program_id': self.arts.id, 'student_id': self.student.id}, 'ss_staff'),
                    403, 'forbidden')
        self._error(self._post('/%s/update' % app['id'], {'essay': 'x'}, 'ss_staff'), 403, 'forbidden')
        self._error(self._post('/%s/submit' % app['id'], {}, 'ss_staff'), 403, 'forbidden')

    def test_other_family_cannot_touch_an_application(self):
        app = self._start()
        for url in ('/update', '/documents', '/submit', '/documents/1/delete'):
            self._error(self._post('/%s%s' % (app['id'], url), {}, 'ss_other'), 404, 'not_found')

    def test_parent_of_two_must_choose(self):
        self._error(self._get('', 'ss_parent'), 400, 'missing_student_id')
        self._data(self._get('?student_id=%s' % self.student.id, 'ss_parent'))
        self._error(self._post('', {'program_id': self.arts.id}, 'ss_parent'), 400, 'missing_student_id')
        self._data(self._post('', {'program_id': self.arts.id, 'student_id': self.sibling.id}, 'ss_parent'), 201)

    def test_office_drafts_are_hidden(self):
        self.assertEqual(self._data(self._get())['summary']['total_applications'], 0)
        self._error(self._get('/%s' % self.office_draft.id), 404, 'not_found')
        old = self.url_open('/api/v1/scholarships', headers=self._headers('ss_student', 'SchPass1!')).json()['data']
        self.assertFalse(old['scholarships'])
        one = self.url_open('/api/v1/scholarships/%s' % self.office_draft.id,
                            headers=self._headers('ss_student', 'SchPass1!'))
        self.assertEqual(one.status_code, 404)

    # -- tracker ----------------------------------------------------------------

    def test_tracker_totals_and_cards(self):
        approved = self._office('approved', program_id=self.arts.id)
        self._office('pending', fixed_amount=700)
        draft = self._start()
        data = self._data(self._get())
        self.assertEqual({k: data['summary'][k] for k in ('total_applications', 'approved', 'in_progress')},
                         {'total_applications': 3, 'approved': 1, 'in_progress': 2})
        # Approved 8000 (the program's) + pending 700; the draft is not counted.
        self.assertEqual(data['summary']['total_amount'], 8700)
        cards = {c['id']: c for c in data['scholarships']}
        self.assertEqual(cards[approved.id]['status'], 'approved')
        self.assertTrue(cards[approved.id]['deadline']['completed'])
        self.assertTrue(cards[approved.id]['award_letter_url'])
        card = cards[draft['id']]
        self.assertEqual((card['status'], card['award_amount'], card['deadline']['days_left']),
                         ('in_progress', 15000, 20))
        self.assertEqual(card['next_step']['key'], 'essay')
        self.assertEqual(card['progress'], 0)
        self.assertEqual(len(data['tips']), 4)

    def test_tracker_filters_and_sort(self):
        self._office('approved', program_id=self.arts.id)
        self._start()
        names = lambda q: [c['name'] for c in self._data(self._get(q))['scholarships']]  # noqa: E731
        self.assertEqual(names('?q=meri'), ['SS Merit'])
        self.assertEqual(names('?category=arts'), ['SS Arts'])
        self.assertEqual(names('?status=in_progress'), ['SS Merit'])
        self.assertEqual(names('?sort=amount'), ['SS Merit', 'SS Arts'])
        self.assertEqual(names('?sort=name'), ['SS Arts', 'SS Merit'])
        self.assertEqual(names('?sort=deadline'), ['SS Merit', 'SS Arts'])
        self.assertEqual(names('?sort=name&limit=1&offset=1'), ['SS Merit'])
        for query, code in (('?status=x', 'invalid_status'), ('?category=x', 'invalid_category'),
                            ('?sort=x', 'invalid_sort'), ('?limit=x', 'invalid_limit')):
            self._error(self._get(query), 400, code)

    def test_upcoming_deadlines(self):
        rows = self._data(self._get())['upcoming_deadlines']
        self.assertEqual([(r['name'], r['days_left'], r['urgency']) for r in rows],
                         [('SS Arts', 5, 'high'), ('SS Merit', 20, 'low')])
        app = self._start(self.arts)
        self._data(self._post('/%s/submit' % app['id']))
        self.assertEqual([r['name'] for r in self._data(self._get())['upcoming_deadlines']], ['SS Merit'])

    def test_real_discount_wins_once_approved(self):
        fee = self.env['product.product'].create({'name': 'SS Tuition', 'lst_price': 1000})
        scholarship = self._office('approved', program_id=self.merit.id, fixed_amount=400, fee_line_ids=[
            (0, 0, {'fee_category_id': fee.id, 'total_amount': 1000})])
        self.assertEqual(scholarship.award_amount, 400)
        self.assertEqual(self._data(self._get('/%s' % scholarship.id))['details']['total_value'], 1600)

    # -- programs and resources -------------------------------------------------

    def test_programs(self):
        rows = {p['name']: p for p in self._data(self._get('/programs'))['programs']}
        self.assertEqual(set(rows), {'SS Merit', 'SS Arts', 'SS Closed'})
        self.assertTrue(rows['SS Merit']['can_apply'])
        self.assertEqual(rows['SS Closed']['cannot_apply_reason']['code'], 'deadline_passed')
        can = self._data(self._get('/programs?can_apply=1'))['programs']
        self.assertEqual([p['name'] for p in can], ['SS Arts', 'SS Merit'])
        self._error(self._get('/programs/%s' % self.hidden.id), 404, 'not_found')
        self._error(self._get('/programs/%s' % self.other_class.id), 404, 'not_found')
        detail = self._data(self._get('/programs/%s' % self.merit.id))
        self.assertEqual(detail['eligibility'], {'academic': ['GPA 3.8'], 'additional': ['Community service']})
        self.assertEqual([d['doc_type'] for d in detail['requirements']['documents']],
                         ['income_certificate', 'marksheet'])
        self.assertEqual(detail['details']['total_value'], 60000)
        self.assertEqual([s['kind'] for s in detail['process']], ['application', 'documents', 'interview', 'decision'])

    def test_resources_and_links(self):
        Resource = self.env['bxi.scholarship.resource']
        Resource.search([]).unlink()
        Resource.create([{'name': 'Guide', 'file': base64.b64encode(PDF), 'file_name': 'guide.pdf'},
                         {'name': 'Site', 'url': 'https://example.com'},
                         {'name': 'Secret', 'url': 'https://example.com', 'program_id': self.hidden.id}])
        rows = {r['name']: r for r in self._data(self._get('/resources'))['resources']}
        self.assertEqual(set(rows), {'Guide', 'Site'})
        opened = self.opener.get(rows['Guide']['file']['view_url'])
        self.assertEqual((opened.status_code, opened.content), (200, PDF))
        with self.assertRaises(ValidationError):
            Resource.create({'name': 'Bad', 'url': 'javascript:alert(1)'})
        with self.assertRaises(ValidationError):
            Resource.create({'name': 'Empty'})

    # -- applying ---------------------------------------------------------------

    def test_apply_start_to_submit(self):
        app = self._start()
        scholarship = self.env['bxi.student.scholarship'].browse(app['id'])
        self.assertEqual((scholarship.origin, scholarship.applicant_user_id, scholarship.approval_status),
                         ('family', self.student_user, 'draft'))
        self.assertEqual(scholarship.valid_until, self.year.end_date)
        self._error(self._post('/%s/submit' % app['id']), 400, 'incomplete')
        data = self._data(self._post('/%s/update' % app['id'], {'essay': '  Why me  '}))
        self.assertEqual((data['essay'], data['progress']), ('Why me', 25))
        self._data(self._upload(app['id'], 'marksheet'), 201)
        data = self._data(self._upload(app['id'], 'income_certificate'), 201)
        self.assertEqual((data['progress'], data['next_step']['key'], data['can_submit']), (75, 'submit', True))
        self.assertTrue(scholarship.academic_marksheet_submitted)
        data = self._data(self._post('/%s/submit' % app['id']))
        self.assertEqual((data['status'], data['progress'], data['submitted_date']),
                         ('pending', 100, fields.Date.to_string(self.today)))
        for url in ('/submit', '/update', '/documents'):
            self._error(self._post('/%s%s' % (app['id'], url)), 400, 'already_submitted')

    def test_family_never_sets_money_or_status(self):
        app = self._start(self.arts, approval_status='approved', fixed_amount=99999, coverage_percentage=100,
                          award_amount=99999, origin='office')
        self._post('/%s/update' % app['id'], {'approval_status': 'approved', 'fixed_amount': 99999})
        scholarship = self.env['bxi.student.scholarship'].browse(app['id'])
        scholarship.invalidate_recordset()
        self.assertEqual((scholarship.approval_status, scholarship.fixed_amount, scholarship.coverage_percentage),
                         ('draft', 0, 0))

    def test_apply_refusals(self):
        self._error(self._post('', {}), 400, 'missing_program_id')
        self._error(self._post('', {'program_id': 'x'}), 400, 'invalid_program_id')
        self._error(self._post('', {'program_id': self.hidden.id}), 404, 'not_found')
        self._error(self._post('', {'program_id': self.closed.id}), 400, 'deadline_passed')
        self._error(self._post('', {'program_id': self.other_class.id}), 400, 'class_not_eligible')
        self._error(self._post('', {'program_id': self.merit.id, 'essay': 5}), 400, 'invalid_essay')
        self._error(self._post('', {'program_id': self.merit.id, 'essay': 'x' * 10001}), 400, 'essay_too_long')
        self.arts.open_date = self.today + timedelta(days=1)
        self._error(self._post('', {'program_id': self.arts.id}), 400, 'not_open_yet')

    def test_one_live_application_per_program(self):
        app = self._start()
        self._error(self._post('', {'program_id': self.merit.id}), 409, 'already_applied')
        self.env['bxi.student.scholarship'].browse(app['id']).action_reject()
        self._start()

    def test_the_database_refuses_a_second_application(self):
        # What a second tap meets when the first is not committed yet.
        self._start()
        with patch.object(type(self.env['bxi.scholarship.program']), '_apply_error', return_value=None):
            self._error(self._post('', {'program_id': self.merit.id}), 409, 'already_applied')

    def test_no_submit_after_the_deadline(self):
        app_id = self._complete()
        self.merit.write({'open_date': self.today - timedelta(days=9), 'deadline_date': self.today - timedelta(days=1)})
        data = self._data(self._get('/%s' % app_id))
        self.assertEqual((data['can_submit'], data['cannot_submit_reason']['code']), (False, 'deadline_passed'))
        self._error(self._post('/%s/submit' % app_id), 400, 'deadline_passed')
        self.merit.deadline_date = self.today
        self._data(self._post('/%s/submit' % app_id))

    def test_documents(self):
        app = self._start()
        self._error(self._upload(app['id'], 'passport'), 400, 'invalid_doc_type')
        self._error(self._upload(app['id'], 'other', b'<script>alert(1)</script>', 'x.pdf'), 400, 'invalid_file_type')
        self._error(self._post('/%s/documents' % app['id'], {'doc_type': 'other'}), 400, 'missing_files')
        self._error(self._upload(app['id'], 'other', b'%PDF-1.4' + b'0' * (5 * 1024 * 1024)), 413, 'file_too_large')
        data = self._data(self._upload(app['id'], 'marksheet'), 201)
        document = data['documents'][0]
        opened = self.opener.get(document['view_url'])
        self.assertEqual((opened.status_code, opened.content), (200, PDF))
        self.assertIn('attachment', self.opener.get(document['download_url']).headers['Content-Disposition'])
        for broken in (document['view_url'] + 'x', document['view_url'].split('?')[0]):
            self._error(self.opener.get(broken), 403, 'invalid_link')
        with patch.object(file_links.time, 'time', return_value=file_links.time.time() + 3700):
            self._error(self.opener.get(document['view_url']), 403, 'link_expired')
        attachment = self.env['bxi.student.scholarship.document'].browse(document['id']).attachment_id
        data = self._data(self._post('/%s/documents/%s/delete' % (app['id'], document['id'])))
        self.assertFalse(data['documents'])
        self.assertFalse(attachment.exists())
        self.assertIn('marksheet', [m['key'] for m in data['missing']])
        self._error(self._post('/%s/documents/%s/delete' % (app['id'], document['id'])), 404, 'not_found')
        self._error(self.opener.get(document['view_url']), 404, 'not_found')

    def test_ten_documents_at_most(self):
        app = self._start()
        files = [{'name': 'f.pdf', 'data': base64.b64encode(PDF).decode()}] * 11
        self._error(self._post('/%s/documents' % app['id'], {'attachments': files}), 400, 'too_many_files')

    def test_a_link_stops_when_access_ends(self):
        app = self._start()
        link = self._data(self._upload(app['id'], 'other'), 201)['documents'][0]['view_url']
        self.student.user_id = False
        self._error(self.opener.get(link), 404, 'not_found')

    # -- details ----------------------------------------------------------------

    def test_details_of_an_award(self):
        app_id = self._complete()
        self._data(self._post('/%s/submit' % app_id))
        scholarship = self.env['bxi.student.scholarship'].browse(app_id)
        self._error(self._get('/%s/award-letter' % app_id), 404, 'not_approved')
        row = scholarship.step_line_ids
        self.assertEqual(row.step_id.kind, 'interview')
        row.done = True
        self.assertEqual(row.done_date, self.today)
        scholarship.interview_date = self.today
        scholarship.action_approve()
        data = self._data(self._get('/%s' % app_id))
        self.assertEqual([s['done'] for s in data['steps']], [True] * 4)
        self.assertEqual(data['steps'][-1]['status_label'], 'Awarded')
        self.assertEqual(data['award']['approved_on'], fields.Date.to_string(self.today))
        self.assertIsNone(data['award']['certificate'])
        self.assertEqual([d['key'] for d in data['important_dates']], ['submitted', 'interview', 'decision'])
        self.assertEqual(data['details']['duration_years'], 4)

    def test_steps_while_under_review(self):
        app_id = self._complete()
        data = self._data(self._post('/%s/submit' % app_id))
        self.assertEqual([s['done'] for s in data['steps']], [True, True, False, False])
        scholarship = self.env['bxi.student.scholarship'].browse(app_id)
        scholarship.action_reject()
        data = self._data(self._get('/%s' % app_id))
        self.assertEqual((data['status'], data['award']), ('rejected', None))
        scholarship.action_reset_to_draft()
        data = self._data(self._get('/%s' % app_id))
        self.assertEqual((data['status'], data['submitted_date'], data['decision_date']), ('in_progress', None, None))

    def test_a_scholarship_without_a_program(self):
        scholarship = self._office('pending')
        data = self._data(self._get('/%s' % scholarship.id))
        self.assertEqual((data['name'], data['award_amount'], data['steps']), ('Merit-Based', 500, []))

    def test_pdfs(self):
        self._error(self._get('/export'), 404, 'no_applications')
        scholarship = self._office('approved', program_id=self.merit.id, internal_notes='TOP SECRET')
        for url in ('/export', '/%s/award-letter' % scholarship.id):
            resp = self._get(url)
            self.assertEqual(resp.status_code, 200, url)
            self.assertTrue(resp.headers['Content-Disposition'].count('.pdf'))
            self.assertNotIn(b'TOP SECRET', resp.content)
            self.assertIn(b'SS Merit', resp.content)

    # -- reminders --------------------------------------------------------------

    def _reminders(self, user):
        return self.env['bxi.notification'].search([
            ('user_id', '=', user.id), ('category', '=', 'scholarship_reminder'), ('res_id', '=', self.arts.id)])

    def test_deadline_reminders(self):
        Program = self.env['bxi.scholarship.program']
        self.arts.deadline_date = self.today + timedelta(days=7)
        Program._cron_bxi_deadline_reminders()
        Program._cron_bxi_deadline_reminders()
        self.assertEqual(len(self._reminders(self.student_user)), 1)
        self.assertEqual(len(self._reminders(self.other_user)), 1)
        self.assertEqual(len(self._reminders(self.parent_user)), 1)

    def test_last_days_only_remind_unfinished_drafts(self):
        self._start(self.arts)
        self.arts.deadline_date = self.today + timedelta(days=1)
        self.env['bxi.scholarship.program']._cron_bxi_deadline_reminders()
        self.assertEqual(len(self._reminders(self.student_user)), 1)
        self.assertFalse(self._reminders(self.other_user))

    def test_reminder_switch(self):
        headers = self._headers('ss_student', 'SchPass1!')
        prefs = self.url_open('/api/v1/me/preferences', headers=headers).json()['data']['notifications']
        self.assertTrue(prefs['scholarship_reminders'])
        resp = self.url_open('/api/v1/me/preferences', headers=headers,
                             json={'notifications': {'scholarship_reminders': False}})
        self.assertFalse(resp.json()['data']['notifications']['scholarship_reminders'])
        self.arts.deadline_date = self.today + timedelta(days=7)
        self.env['bxi.scholarship.program']._cron_bxi_deadline_reminders()
        self.assertEqual(self._reminders(self.student_user).push_state, 'disabled')
