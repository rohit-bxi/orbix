# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
from datetime import timedelta
from unittest.mock import patch

from odoo import fields
from odoo.exceptions import AccessDenied, AccessError, UserError
from odoo.tests import tagged

from odoo.addons.bxi_api_support.tests.common import ApiSupportHttpCase

CODE = 123456
PATCH_CODE = 'odoo.addons.bxi_demo_access.models.demo_email_code.secrets.randbelow'


class DemoAccessCase(ApiSupportHttpCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env
        cls.course, cls.batch = cls._create_class('DEMOT')
        cls.sample = cls._create_student('DEMO-SAMPLE-1', 'Sample', 'Student')
        cls.sample_enrollment = cls._enroll(cls.sample, cls.course, cls.batch)
        cls.subject = env['op.subject'].create({'name': 'Demo Maths', 'code': 'DEMO-MATHS'})
        teacher_user = env['res.users'].create({'name': 'Sample Teacher', 'login': 'demo.sample.teacher@test',
                                                'password': 'Sample@12345'})
        cls.sample_teacher = cls._create_faculty(teacher_user, 'Sample', 'Teacher')
        cls.sample_teacher.faculty_subject_ids = [(6, 0, cls.subject.ids)]
        cls.batch.class_teacher_id = cls.sample_teacher
        # The demo class and its sample people: shared demo records.
        for record in (cls.course, cls.batch, cls.sample, cls.sample_teacher, cls.sample_enrollment):
            record.write({'is_demo': True, 'demo_owner': 0})
        Param = env['ir.config_parameter'].sudo()
        Param.set_param('bxi_demo_access.template_student_id', cls.sample.id)
        Param.set_param('bxi_demo_access.template_teacher_id', cls.sample_teacher.id)
        Param.set_param('bxi_demo_access.notify_emails', 'office@demo.test')
        Param.set_param('bxi_demo_access.open', 'True')
        env.company.email = 'office@demo-school.test'
        cls.office = env['res.users'].create({
            'name': 'Demo Office', 'login': 'demo.office@test', 'password': 'Office@12345',
            'group_ids': [(6, 0, [env.ref('base.group_user').id,
                                  env.ref('openeducat_core.group_op_back_office_admin').id])],
        })
        cls.outsider = env['res.users'].create({
            'name': 'Demo Outsider', 'login': 'demo.outsider@test', 'password': 'Outsider@12345',
            'group_ids': [(6, 0, [env.ref('base.group_user').id])],
        })

    def setUp(self):
        super().setUp()
        self.sent = []
        Reg = type(self.env['bxi.demo.registration'])
        original = Reg._bxi_send

        def spy(rec, xmlid, **context):
            self.sent.append((rec.reference, xmlid, context))
            return original(rec, xmlid, **context)
        patcher = patch.object(Reg, '_bxi_send', spy)
        patcher.start()
        self.addCleanup(patcher.stop)
        # Odoo skips SMTP in tests: record what would be sent, mark it sent.
        self.mails = []

        def fake_send(mails, *args, **kwargs):
            for mail in mails:
                self.mails.append({'to': mail.email_to, 'subject': mail.subject, 'body': str(mail.body_html)})
            mails.write({'state': 'sent'})
            return True
        patcher = patch.object(type(self.env['mail.mail']), '_send', fake_send)
        patcher.start()
        self.addCleanup(patcher.stop)

    # -- helpers --------------------------------------------------------------------------

    def _post(self, url, body, headers=None):
        return self.url_open(url, json=body, headers=headers, method='POST')

    def _get(self, url, headers=None):
        return self.url_open(url, headers=headers)

    def _register(self, role='student', email='learner@demo.test', **extra):
        with patch(PATCH_CODE, return_value=CODE):
            resp = self._post('/api/v1/demo/otp-request', {'email': email})
        self.assertEqual(resp.status_code, 200, resp.text)
        body = dict({'role': role, 'name': 'Asha Verma', 'email': email, 'code': str(CODE),
                     'terms_accepted': True, 'phone': '+91 98765 43210', 'organisation': 'Green School'}, **extra)
        resp = self._post('/api/v1/demo/registrations', body)
        self.assertEqual(resp.status_code, 201, resp.text)
        return self.env['bxi.demo.registration'].search([('reference', '=', resp.json()['data']['reference'])])

    def _office_headers(self):
        return self._headers('demo.office@test', 'Office@12345')

    def _approve(self, reg, **body):
        resp = self._post(f'/api/v1/admin/demo-registrations/{reg.id}/approve', body, self._office_headers())
        self.assertEqual(resp.status_code, 200, resp.text)
        password = [ctx['password'] for ref, xmlid, ctx in self.sent
                    if ref == reg.reference and xmlid == 'mail_template_demo_approved'][-1]
        mail = [m for m in self.mails if m['to'] == reg.email][-1]
        self.assertIn(password, mail['body'])
        self.assertIn(reg.user_id.login, mail['body'])
        return password

    def _sign_in(self, login, password, new_password='MyDemo@2026'):
        """Login with the one-time password and change it; returns headers."""
        resp = self._post('/api/v1/auth/login', {'login': login, 'password': password})
        self.assertEqual(resp.status_code, 200, resp.text)
        headers = {'Authorization': 'Bearer %s' % resp.json()['data']['token']}
        resp = self._post('/api/v1/auth/password/change', {'old_password': password, 'new_password': new_password},
                          headers)
        self.assertEqual(resp.status_code, 200, resp.text)
        return headers



@tagged('post_install', '-at_install')
class TestDemoAccess(DemoAccessCase):

    # -- public ---------------------------------------------------------------------------

    def test_options(self):
        resp = self._get('/api/v1/demo/options')
        self.assertEqual(resp.status_code, 200)
        data = resp.json()['data']
        self.assertEqual(data['demo_days'], 15)
        self.assertEqual({r['value'] for r in data['roles']}, {'student', 'teacher', 'parent'})

    def test_closed(self):
        self.env['ir.config_parameter'].sudo().set_param('bxi_demo_access.open', '')
        self.assertEqual(self._get('/api/v1/demo/options').status_code, 404)
        resp = self._post('/api/v1/demo/otp-request', {'email': 'x@demo.test'})
        self.assertEqual(resp.json()['error']['code'], 'demo_closed')
        resp = self._post('/api/v1/demo/registrations', {'role': 'student'})
        self.assertEqual(resp.json()['error']['code'], 'demo_closed')
        resp = self._post('/api/v1/admin/demo-settings/update', {'registration_open': True}, self._office_headers())
        self.assertTrue(resp.json()['data']['registration_open'])
        self.assertEqual(self._get('/api/v1/demo/options').status_code, 200)

    def test_register_validation(self):
        self.assertEqual(self._post('/api/v1/demo/otp-request', {'email': 'not-an-email'}).status_code, 400)
        with patch(PATCH_CODE, return_value=CODE):
            self.assertEqual(self._post('/api/v1/demo/otp-request', {'email': 'v@demo.test'}).status_code, 200)
            resp = self._post('/api/v1/demo/otp-request', {'email': 'v@demo.test'})
        self.assertEqual(resp.status_code, 429)
        self.assertEqual(resp.json()['error']['code'], 'otp_throttled')
        base = {'role': 'student', 'name': 'V', 'email': 'v@demo.test', 'terms_accepted': True}
        cases = [
            (dict(base, role='admin', code='1'), 'invalid_role'),
            (dict(base, name='', code='1'), 'missing_name'),
            (dict(base, terms_accepted=False, code='1'), 'terms_not_accepted'),
            (dict(base, phone='abc', code='1'), 'invalid_phone'),
            (dict(base, name='x' * 200, code='1'), 'invalid_name'),
            (base, 'missing_code'),
            (dict(base, code='000000'), 'otp_invalid_code'),
        ]
        for body, code in cases:
            resp = self._post('/api/v1/demo/registrations', body)
            self.assertEqual(resp.status_code, 400, body)
            self.assertEqual(resp.json()['error']['code'], code)
        # The wrong code above counted as an attempt.
        self.assertEqual(self.env['bxi.demo.email.code'].search([('email', '=', 'v@demo.test')]).attempts, 1)
        resp = self._post('/api/v1/demo/registrations', dict(base, code=str(CODE)))
        self.assertEqual(resp.status_code, 201, resp.text)
        # The code is spent; the email now has an open registration.
        resp = self._post('/api/v1/demo/registrations', dict(base, code=str(CODE)))
        self.assertEqual(resp.json()['error']['code'], 'already_registered')
        resp = self._post('/api/v1/demo/otp-request', {'email': 'V@demo.test'})
        self.assertEqual(resp.json()['error']['code'], 'already_registered')

    def test_status(self):
        reg = self._register()
        self.assertTrue(reg.email_verified_at)
        self.assertEqual(reg.state, 'pending')
        self.assertTrue(self.env['mail.mail'].search([('email_to', '=', 'office@demo.test'),
                                                      ('subject', 'ilike', reg.reference)]))
        resp = self._post('/api/v1/demo/registrations/status', {'reference': reg.reference.lower(),
                                                                'email': 'LEARNER@demo.test'})
        self.assertEqual(resp.status_code, 200, resp.text)
        self.assertEqual(resp.json()['data']['state'], 'pending')
        self.assertIsNone(resp.json()['data']['login'])
        resp = self._post('/api/v1/demo/registrations/status', {'reference': reg.reference, 'email': 'x@demo.test'})
        self.assertEqual(resp.status_code, 404)

    # -- office ---------------------------------------------------------------------------

    def test_office_only(self):
        reg = self._register()
        outsider = self._headers('demo.outsider@test', 'Outsider@12345')
        for url in ('/api/v1/admin/demo-registrations', f'/api/v1/admin/demo-registrations/{reg.id}',
                    '/api/v1/admin/demo-settings'):
            self.assertEqual(self._get(url, outsider).status_code, 403, url)
        resp = self._post(f'/api/v1/admin/demo-registrations/{reg.id}/approve', {}, outsider)
        self.assertEqual(resp.status_code, 403)
        self.assertEqual(reg.state, 'pending')
        self.assertEqual(self._get('/api/v1/admin/demo-registrations').status_code, 401)

    def test_list_and_detail(self):
        reg = self._register()
        headers = self._office_headers()
        resp = self._get('/api/v1/admin/demo-registrations?state=pending&role=student&q=Green', headers)
        self.assertEqual(resp.status_code, 200, resp.text)
        body = resp.json()
        self.assertIn(reg.id, [r['id'] for r in body['data']])
        self.assertGreaterEqual(body['meta']['counts']['pending'], 1)
        self.assertEqual(self._get('/api/v1/admin/demo-registrations?state=nope', headers).status_code, 400)
        resp = self._get(f'/api/v1/admin/demo-registrations/{reg.id}', headers)
        self.assertEqual(resp.json()['data']['email_verified'], True)
        self.assertEqual(self._get('/api/v1/admin/demo-registrations/999999', headers).status_code, 404)

    def test_student_demo_lifecycle(self):
        reg = self._register()
        password = self._approve(reg, days=15)
        self.assertEqual(reg.state, 'approved')
        self.assertEqual(reg.days_left, 15)
        student = reg.student_id
        self.assertTrue(student)
        self.assertNotEqual(student, self.sample)
        self.assertEqual(student.course_detail_ids.batch_id, self.batch)
        self.assertEqual(reg.user_id.login, 'learner@demo.test')
        self.assertEqual(student.user_id, reg.user_id)
        headers = self._sign_in('learner@demo.test', password)
        me = self._get('/api/v1/auth/me', headers).json()['data']
        self.assertEqual(me['demo']['days_left'], 15)
        status = self._post('/api/v1/demo/registrations/status',
                            {'reference': reg.reference, 'email': reg.email}).json()['data']
        self.assertEqual(status['login'], 'learner@demo.test')

        # The demo time runs out: the open session and a new login are refused.
        reg.user_id.sudo().bxi_access_expires_at = fields.Datetime.now() - timedelta(minutes=1)
        resp = self._get('/api/v1/auth/me', headers)
        self.assertEqual(resp.status_code, 403)
        self.assertEqual(resp.json()['error']['code'], 'demo_expired')
        resp = self._post('/api/v1/auth/login', {'login': 'learner@demo.test', 'password': 'MyDemo@2026'})
        self.assertEqual(resp.status_code, 403)
        self.assertEqual(resp.json()['error']['code'], 'demo_expired')
        # A wrong password learns nothing about the demo.
        resp = self._post('/api/v1/auth/login', {'login': 'learner@demo.test', 'password': 'wrong'})
        self.assertEqual(resp.status_code, 401)
        # The web login is refused too.
        with self.assertRaises(AccessDenied):
            self.env['res.users'].authenticate(
                {'type': 'password', 'login': 'learner@demo.test', 'password': 'MyDemo@2026'},
                {'interactive': True})

        # The job ends it: login switched off, tokens revoked, email sent.
        reg.expires_at = reg.user_id.sudo().bxi_access_expires_at
        self.env['bxi.demo.registration']._cron_demo_access()
        self.assertEqual(reg.state, 'expired')
        self.assertFalse(reg.user_id.active)
        self.assertIn((reg.reference, 'mail_template_demo_ended'), [(r, x) for r, x, _c in self.sent])
        resp = self._post('/api/v1/auth/login', {'login': 'learner@demo.test', 'password': 'MyDemo@2026'})
        self.assertEqual(resp.json()['error']['code'], 'demo_expired')

        # The office extends it: the login works again.
        resp = self._post(f'/api/v1/admin/demo-registrations/{reg.id}/extend', {'days': 5}, self._office_headers())
        self.assertEqual(resp.status_code, 200, resp.text)
        self.assertEqual(reg.state, 'approved')
        self.assertTrue(reg.user_id.active)
        self.assertEqual(reg.days_left, 5)
        resp = self._post('/api/v1/auth/login', {'login': 'learner@demo.test', 'password': 'MyDemo@2026'})
        self.assertEqual(resp.status_code, 200, resp.text)

        # Ended early, then the copied data is deleted after the purge days.
        resp = self._post(f'/api/v1/admin/demo-registrations/{reg.id}/revoke', {}, self._office_headers())
        self.assertEqual(resp.status_code, 200, resp.text)
        self.assertEqual(reg.state, 'revoked')
        self.assertFalse(reg.user_id.active)
        reg.expires_at = fields.Datetime.now() - timedelta(days=31)
        self.env['bxi.demo.registration']._cron_demo_access()
        self.assertTrue(reg.data_purged)
        self.assertFalse(student.exists())
        self.assertTrue(self.sample.exists())
        self.assertTrue(self.sample_enrollment.exists())
        resp = self._post(f'/api/v1/admin/demo-registrations/{reg.id}/extend', {}, self._office_headers())
        self.assertEqual(resp.status_code, 400)
        # The email is free to register again (once the resend wait is over).
        self.env.cr.execute("UPDATE bxi_demo_email_code SET create_date = create_date - interval '2 hours'")
        self.env['bxi.demo.email.code'].invalidate_model(['create_date'])
        again = self._register()
        self.assertEqual(again.state, 'pending')
        self.assertFalse(reg.user_id.partner_id.email)
        # Its approval is not blocked by the ended demo's login or contact.
        self._approve(again)
        self.assertEqual(again.user_id.login, 'learner@demo.test')
        self.assertNotEqual(again.user_id, reg.user_id)

    def test_attendance_copied(self):
        """The app's attendance (hr.attendance) of the sample student is
        copied to the demo student, shows on the attendance screen, and
        goes with the purge; the sample keeps its own rows."""
        if 'employee_id' not in self.sample._fields:
            self.skipTest('bxi_student_attendance is not installed')
        self.sample._ensure_attendance_employee()
        Attendance = self.env['hr.attendance'].sudo()
        day = fields.Datetime.now().replace(hour=4, minute=0, second=0, microsecond=0)
        for offset, status in ((1, 'present'), (2, 'absent'), (3, 'late')):
            moment = day - timedelta(days=offset)
            Attendance.create({'employee_id': self.sample.employee_id.id, 'status': status,
                               'check_in': moment, 'check_out': moment})
        sample_rows = Attendance.search_count([('employee_id', '=', self.sample.employee_id.id)])
        reg = self._register()
        password = self._approve(reg)
        student = reg.student_id
        self.assertTrue(student.employee_id)
        self.assertNotEqual(student.employee_id, self.sample.employee_id)
        rows = student._get_attendance_rows()
        self.assertEqual(sorted(r['status'] for r in rows), ['absent', 'late', 'present'])
        headers = self._sign_in(reg.email, password)
        resp = self._get(f'/api/v1/parent/attendance?student_id={student.id}', headers)
        self.assertEqual(resp.status_code, 200, resp.text)
        self.assertEqual(resp.json()['data']['summary']['total'], 3)
        employee = student.employee_id
        reg.with_user(self.office).action_revoke()
        reg.expires_at = fields.Datetime.now() - timedelta(days=31)
        self.env['bxi.demo.registration']._cron_demo_access()
        self.assertTrue(reg.data_purged)
        self.assertFalse(Attendance.search_count([('employee_id', '=', employee.id)]))
        self.assertEqual(Attendance.search_count([('employee_id', '=', self.sample.employee_id.id)]), sample_rows)

    def test_reminder(self):
        reg = self._register()
        self._approve(reg)
        reg.expires_at = fields.Datetime.now() + timedelta(days=2)
        self.env['bxi.demo.registration']._cron_demo_access()
        self.assertTrue(reg.reminder_sent)
        self.assertEqual(reg.state, 'approved')
        self.env['bxi.demo.registration']._cron_demo_access()
        self.assertEqual([x for r, x, _c in self.sent if r == reg.reference].count('mail_template_demo_reminder'), 1)

    def test_teacher_demo(self):
        reg = self._register(role='teacher', email='teach@demo.test', designation='Maths')
        password = self._approve(reg, username='teach.demo')
        faculty = reg.faculty_id
        self.assertTrue(faculty)
        self.assertEqual(faculty.faculty_subject_ids, self.subject)
        # Its own copy of the sample section (see test_teacher_gets_own_class_copy).
        self.assertEqual(faculty.assigned_batch_ids.course_id, self.course)
        self.assertNotEqual(faculty.assigned_batch_ids, self.batch)
        self.assertEqual(reg.user_id._bxi_school_context()['teaching_batches'], faculty.assigned_batch_ids)
        self.assertEqual(reg.user_id.login, 'teach.demo')
        self.assertTrue(reg.user_id.has_group('openeducat_core.group_op_faculty'))
        headers = self._sign_in('teach.demo', password)
        self.assertEqual(self._get('/api/v1/auth/me', headers).status_code, 200)

    def test_parent_demo(self):
        reg = self._register(role='parent', email='mum@demo.test', child_name='Riya Verma')
        password = self._approve(reg)
        self.assertTrue(reg.parent_id)
        self.assertEqual(reg.parent_id.student_ids, reg.child_id)
        self.assertEqual(reg.child_id.name, 'Riya Verma')
        self.assertEqual(reg.child_id.course_detail_ids.batch_id, self.batch)
        self.assertEqual(reg.parent_id.user_id, reg.user_id)
        headers = self._sign_in('mum@demo.test', password)
        self.assertEqual(self._get('/api/v1/auth/me', headers).status_code, 200)

    def test_reject(self):
        reg = self._register()
        headers = self._office_headers()
        resp = self._post(f'/api/v1/admin/demo-registrations/{reg.id}/reject', {}, headers)
        self.assertEqual(resp.json()['error']['code'], 'missing_reason')
        resp = self._post(f'/api/v1/admin/demo-registrations/{reg.id}/reject', {'reason': 'Not a school'}, headers)
        self.assertEqual(resp.status_code, 200, resp.text)
        self.assertEqual(reg.state, 'rejected')
        self.assertIn((reg.reference, 'mail_template_demo_rejected'), [(r, x) for r, x, _c in self.sent])
        resp = self._post(f'/api/v1/admin/demo-registrations/{reg.id}/approve', {}, headers)
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.json()['error']['code'], 'not_allowed')

    def test_approve_errors(self):
        reg = self._register()
        headers = self._office_headers()
        resp = self._post(f'/api/v1/admin/demo-registrations/{reg.id}/approve', {'days': 500}, headers)
        self.assertEqual(resp.json()['error']['code'], 'invalid_days')
        resp = self._post(f'/api/v1/admin/demo-registrations/{reg.id}/approve', {'username': 'demo.office@test'},
                          headers)
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(reg.state, 'pending')
        self.assertFalse(reg.student_id)
        self.env['ir.config_parameter'].sudo().set_param('bxi_demo_access.template_student_id', False)
        resp = self._post(f'/api/v1/admin/demo-registrations/{reg.id}/approve', {}, headers)
        self.assertEqual(resp.status_code, 400)
        self.assertIn('sample student', resp.json()['error']['message'])

    def test_email_in_use(self):
        reg = self._register(role='teacher', email='taken@demo.test')
        self.env['res.partner'].create({'name': 'Someone Else', 'email': 'taken@demo.test'})
        resp = self._post(f'/api/v1/admin/demo-registrations/{reg.id}/approve', {}, self._office_headers())
        self.assertEqual(resp.status_code, 400)
        self.assertIn('Someone Else', resp.json()['error']['message'])
        self.assertEqual(reg.state, 'pending')

    def test_backend_buttons(self):
        reg = self._register()
        with self.assertRaises(UserError):
            reg.with_user(self.outsider).action_approve()
        with self.assertRaises(UserError):
            reg.with_user(self.office).action_open_reject()
        reg.with_user(self.office).action_approve()
        self.assertEqual(reg.state, 'approved')
        self.assertEqual(reg.approved_by, self.office)

    def test_settings(self):
        headers = self._office_headers()
        resp = self._post('/api/v1/admin/demo-settings/update', {
            'demo_days': 10, 'purge_days': 20, 'notify_emails': ['a@demo.test', 'b@demo.test']}, headers)
        self.assertEqual(resp.status_code, 200, resp.text)
        data = resp.json()['data']
        self.assertEqual((data['demo_days'], data['purge_days']), (10, 20))
        self.assertEqual(data['notify_emails'], ['a@demo.test', 'b@demo.test'])
        self.assertEqual(data['template_student']['id'], self.sample.id)
        for body, code in (({'demo_days': 0}, 'invalid_days'), ({'purge_days': 'x'}, None),
                           ({'notify_emails': ['nope']}, 'invalid_notify_emails'),
                           ({'template_student_id': 999999}, 'invalid_template_student_id')):
            resp = self._post('/api/v1/admin/demo-settings/update', body, headers)
            self.assertEqual(resp.status_code, 400, body)
            if code:
                self.assertEqual(resp.json()['error']['code'], code)
        self.assertEqual(self._get('/api/v1/demo/options').json()['data']['demo_days'], 10)


@tagged('post_install', '-at_install')
class TestDemoIsolation(DemoAccessCase):
    """Demo logins live in the school's database: they see and change only
    the demo, and the school never sees the demo."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env
        # A real class with a real student, parent and teacher.
        cls.real_course, cls.real_batch = cls._create_class('REALT')
        cls.real_student = cls._create_student('REAL-1', 'Kiran', 'Realname')
        cls._enroll(cls.real_student, cls.real_course, cls.real_batch)
        cls.real_student_user = env['res.users'].create({
            'name': 'Kiran Realname', 'login': 'kiran.real@test', 'password': 'Kiran@12345',
            'group_ids': [(6, 0, [env.ref('base.group_portal').id])]})
        cls.real_student.user_id = cls.real_student_user
        cls.school_admin = env['res.users'].create({
            'name': 'School Admin', 'login': 'school.admin@test', 'password': 'Admin@12345',
            'group_ids': [(6, 0, [env.ref('base.group_user').id,
                                  env.ref('openeducat_core.group_op_back_office_admin').id])]})
        cls.staff = env['res.users'].create({
            'name': 'School Staff', 'login': 'school.staff@test', 'password': 'Staff@12345',
            'group_ids': [(6, 0, [env.ref('base.group_user').id,
                                  env.ref('openeducat_core.group_op_faculty').id])]})

    def _demo_student(self, email='learner@demo.test'):
        reg = self._register(email=email)
        password = self._approve(reg)
        return reg, self._sign_in(email, password)

    def test_demo_sees_no_school_record(self):
        reg, headers = self._demo_student()
        real = self.real_student
        for url in (f'/api/v1/students/{real.id}/profile', f'/api/v1/attendance/students/{real.id}/summary',
                    f'/api/v1/parent/attendance?student_id={real.id}', f'/api/v1/parent/dashboard?student_id={real.id}'):
            resp = self._get(url, headers)
            self.assertIn(resp.status_code, (400, 403, 404), url)
            self.assertNotIn('Realname', resp.text, url)
        # Its own student works.
        resp = self._get(f'/api/v1/students/{reg.student_id.id}/profile', headers)
        self.assertEqual(resp.status_code, 200, resp.text)
        # Below the routes: inside the demo, school records do not exist.
        scoped = self.env['op.student'].with_context(bxi_demo_scope=reg.id).sudo()
        self.assertFalse(scoped.search([('id', '=', real.id)]))
        self.assertIn(reg.student_id, scoped.search([]))
        self.assertIn(self.sample, scoped.search([]))
        self.assertFalse(self.env['op.course'].with_context(bxi_demo_scope=reg.id).sudo().search(
            [('id', '=', self.real_course.id)]))
        with self.assertRaises(AccessError):
            scoped.browse(real.id).name  # noqa: B018 - reading is the test

    def test_route_gate(self):
        reg, headers = self._demo_student()
        for method, url in (('GET', '/api/v1/admin/demo-settings'), ('GET', '/api/v1/students'),
                            ('GET', '/api/v1/fees/structures'), ('POST', '/api/v1/community/posts'),
                            ('POST', '/api/v1/leaves'), ('GET', '/api/v1/teacher/dashboard'),
                            ('POST', f'/api/v1/students/{reg.student_id.id}/update')):
            resp = self._get(url, headers) if method == 'GET' else self._post(url, {}, headers)
            self.assertEqual(resp.status_code, 403, url)
            self.assertEqual(resp.json()['error']['code'], 'demo_not_available', url)
        self.assertEqual(self._get('/api/v1/student/dashboard', headers).status_code, 200)

    def test_student_paths_follow_the_shared_screen_list(self):
        """The student app's own paths (/student/support, /student/settings,
        /student/library) are allowed or refused exactly like the shared
        ones."""
        reg, headers = self._demo_student()
        for shared, alias in (('/api/v1/support/faqs', '/api/v1/student/support/faqs'),
                              ('/api/v1/me/preferences', '/api/v1/student/settings/preferences'),
                              ('/api/v1/library/history', '/api/v1/student/library/history'),
                              ('/api/v1/me/data-export', '/api/v1/student/settings/data-export'),
                              ('/api/v1/auth/2fa', '/api/v1/student/settings/2fa')):
            one, two = self._get(shared, headers), self._get(alias, headers)
            self.assertEqual(two.status_code, one.status_code, alias)
            if one.status_code == 403:
                self.assertEqual(two.json()['error']['code'], one.json()['error']['code'], alias)
        self.assertEqual(self._get('/api/v1/student/settings/data-export', headers).json()['error']['code'],
                         'demo_not_available')
        resp = self._post('/api/v1/student/support/tickets', {'subject': 'Demo question', 'description': 'Hi'},
                          headers)
        self.assertIn(resp.status_code, (200, 201), resp.text)

    def test_two_demos_apart(self):
        first, _h1 = self._demo_student('first@demo.test')
        second, headers = self._demo_student('second@demo.test')
        resp = self._get(f'/api/v1/students/{first.student_id.id}/profile', headers)
        self.assertIn(resp.status_code, (403, 404))
        scoped = self.env['op.student'].with_context(bxi_demo_scope=second.id).sudo()
        self.assertFalse(scoped.search([('id', '=', first.student_id.id)]))

    def test_demo_cannot_change_shared_or_school(self):
        reg, _headers = self._demo_student()
        scoped = self.env['op.student'].with_context(bxi_demo_scope=reg.id).sudo()
        with self.assertRaises(AccessError):
            scoped.browse(self.sample.id).write({'last_name': 'Changed'})
        with self.assertRaises(AccessError):
            scoped.browse(self.real_student.id).write({'last_name': 'Changed'})
        scoped.browse(reg.student_id.id).write({'middle_name': 'Own'})
        self.assertEqual(reg.student_id.middle_name, 'Own')
        # Made inside the demo: a demo record of this registration.
        course = self.env['op.course'].with_context(bxi_demo_scope=reg.id).sudo().create(
            {'name': 'Demo Made', 'code': 'DMADE', 'evaluation_type': 'normal'})
        self.assertTrue(course.is_demo)
        self.assertEqual(course.demo_owner, reg.id)

    def test_school_never_sees_demo(self):
        reg, _headers = self._demo_student()
        admin = self._headers('school.admin@test', 'Admin@12345')
        resp = self._get('/api/v1/students?limit=500', admin)
        self.assertEqual(resp.status_code, 200, resp.text)
        ids = [row['id'] for row in resp.json()['data']['students']]
        self.assertIn(self.real_student.id, ids)
        self.assertNotIn(reg.student_id.id, ids)
        self.assertNotIn(self.sample.id, ids)
        # Backend: staff see school records only; the demo office sees both.
        Student = self.env['op.student']
        self.assertFalse(Student.with_user(self.staff).search([('id', '=', reg.student_id.id)]))
        self.assertTrue(Student.with_user(self.staff).search([('id', '=', self.real_student.id)]))
        self.assertTrue(Student.with_user(self.office).search([('id', '=', reg.student_id.id)]))
        self.assertTrue(Student.with_user(self.office).search([('id', '=', self.real_student.id)]))
        self.assertFalse(Student.with_user(reg.user_id).search([('id', '=', self.real_student.id)]))

    def test_web_login_refused(self):
        reg = self._register()
        password = self._approve(reg)
        self._sign_in(reg.email, password)
        resp = self.url_open('/web/session/authenticate', json={'jsonrpc': '2.0', 'method': 'call', 'params': {
            'db': self.env.cr.dbname, 'login': reg.email, 'password': 'MyDemo@2026'}})
        self.assertIn('error', resp.json())

    def test_mail_kept_apart(self):
        reg, _headers = self._demo_student()
        demo_partner = reg.user_id.partner_id
        real_partner = self.real_student_user.partner_id
        real_partner.email = 'kiran.real@test.example'
        Mail = self.env['mail.mail'].sudo()
        # A school email (about a school record) never reaches the demo person.
        mail = Mail.create({'subject': 'Fees due', 'body_html': 'x', 'model': 'op.student',
                            'res_id': self.real_student.id,
                            'recipient_ids': [(6, 0, [demo_partner.id, real_partner.id])],
                            'email_to': '%s, other@school.test' % reg.email})
        self.assertEqual(mail.recipient_ids, real_partner)
        self.assertEqual(mail.email_to, 'other@school.test')
        mail = Mail.create({'subject': 'Fees due', 'body_html': 'x', 'model': 'op.student',
                            'res_id': self.real_student.id, 'recipient_ids': [(6, 0, demo_partner.ids)]})
        self.assertEqual(mail.state, 'cancel')
        # From inside the demo: never to a school person.
        mail = Mail.with_context(bxi_demo_scope=reg.id).create({
            'subject': 'Hi', 'body_html': 'x', 'recipient_ids': [(6, 0, [demo_partner.id, real_partner.id])]})
        self.assertEqual(mail.recipient_ids, demo_partner)
        # The demo's own emails still go.
        mail = Mail.create({'subject': 'Your demo', 'body_html': 'x', 'model': 'bxi.demo.registration',
                            'res_id': reg.id, 'email_to': reg.email})
        self.assertEqual(mail.email_to, reg.email)

    def test_notifications_kept_apart(self):
        reg, _headers = self._demo_student()
        Notification = self.env['bxi.notification']
        users = reg.user_id | self.real_student_user
        sent = Notification._notify(users, 'School trip', record=self.real_student, category='event')
        self.assertEqual(sent.user_id, self.real_student_user)
        sent = Notification.with_context(bxi_demo_scope=reg.id)._notify(users, 'Demo', category='homework')
        self.assertEqual(sent.user_id, reg.user_id)
        sent = Notification._notify(users, 'Homework', record=reg.student_id, category='homework')
        self.assertEqual(sent.user_id, reg.user_id | self.real_student_user)

    def test_ai_limit(self):
        reg, _headers = self._demo_student()
        reg.write({'ai_calls_day': fields.Date.today(), 'ai_calls_count': 5})
        with self.assertRaises(UserError):
            self.env['bxi.ai.client'].with_context(bxi_demo_scope=reg.id)._request([{'role': 'user', 'content': 'x'}])

    def test_template_must_be_demo(self):
        headers = self._office_headers()
        resp = self._post('/api/v1/admin/demo-settings/update', {'template_student_id': self.real_student.id},
                          headers)
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.json()['error']['code'], 'not_demo_template_student_id')
        self.env['ir.config_parameter'].sudo().set_param('bxi_demo_access.template_student_id',
                                                         self.real_student.id)
        reg = self._register()
        resp = self._post(f'/api/v1/admin/demo-registrations/{reg.id}/approve', {}, headers)
        self.assertEqual(resp.status_code, 400)
        self.assertFalse(reg.student_id)

    def test_limits_and_end_all(self):
        Param = self.env['ir.config_parameter'].sudo()
        reg, _headers = self._demo_student()
        Param.set_param('bxi_demo_access.max_active', 1)
        other = self._register(email='other@demo.test')
        resp = self._post(f'/api/v1/admin/demo-registrations/{other.id}/approve', {}, self._office_headers())
        self.assertEqual(resp.status_code, 400)
        self.assertIn('full', resp.json()['error']['message'])
        Param.set_param('bxi_demo_access.max_per_day', 2)
        with patch(PATCH_CODE, return_value=CODE):
            self._post('/api/v1/demo/otp-request', {'email': 'third@demo.test'})
        resp = self._post('/api/v1/demo/registrations', {
            'role': 'student', 'name': 'T', 'email': 'third@demo.test', 'code': str(CODE), 'terms_accepted': True})
        self.assertEqual(resp.status_code, 429)
        self.assertEqual(resp.json()['error']['code'], 'demo_busy')
        resp = self._post('/api/v1/admin/demo-registrations/end-all', {}, self._office_headers())
        self.assertEqual(resp.status_code, 200, resp.text)
        self.assertEqual(resp.json()['data']['ended'], 1)
        self.assertEqual(reg.state, 'revoked')
        self.assertFalse(Param.get_param('bxi_demo_access.open'))

    def test_demo_help_ticket_goes_to_leads(self):
        reg, headers = self._demo_student()
        resp = self._post('/api/v1/support/tickets', {'subject': 'How do fees work?', 'description': 'Hi'}, headers)
        self.assertIn(resp.status_code, (200, 201), resp.text)
        ticket = self.env['helpdesk.ticket'].search([('name', 'ilike', reg.reference)])
        self.assertTrue(ticket)
        self.assertEqual(ticket.team_id, self.env.ref('bxi_demo_access.helpdesk_team_demo_leads'))
        self.assertTrue(ticket.is_demo)

    def test_teacher_gets_own_class_copy(self):
        reg = self._register(role='teacher', email='teach.copy@demo.test')
        password = self._approve(reg)
        faculty = reg.faculty_id
        own_batch = faculty.assigned_batch_ids
        self.assertEqual(len(own_batch), 1)
        self.assertNotEqual(own_batch, self.batch)
        self.assertEqual((own_batch.is_demo, own_batch.demo_owner), (True, reg.id))
        self.assertEqual(own_batch.course_id, self.course)
        self.assertEqual(own_batch.class_teacher_id, faculty)
        copies = self.env['op.student.course'].search([('batch_id', '=', own_batch.id)]).student_id
        self.assertEqual(len(copies), 1)
        self.assertNotEqual(copies, self.sample)
        self.assertEqual(copies.name, self.sample.name)
        self.assertEqual((copies.is_demo, copies.demo_owner), (True, reg.id))
        headers = self._sign_in(reg.email, password)
        resp = self._get(f'/api/v1/teacher/classes/{own_batch.id}/students', headers)
        self.assertEqual(resp.status_code, 200, resp.text)
        # The shared sample section is not its to see; nor another demo's copy.
        other = self._register(role='teacher', email='teach.other@demo.test')
        self._approve(other)
        scoped = self.env['op.batch'].with_context(bxi_demo_scope=reg.id).sudo()
        self.assertFalse(scoped.search([('id', '=', other.faculty_id.assigned_batch_ids.id)]))
        # Deleted with the demo: nothing of it is left.
        reg.with_user(self.office).action_revoke()
        reg.expires_at = fields.Datetime.now() - timedelta(days=31)
        self.env['bxi.demo.registration']._cron_demo_access()
        self.assertTrue(reg.data_purged)
        for model in ('op.batch', 'op.student', 'op.faculty', 'hr.employee'):
            left = self.env[model].with_context(active_test=False).search(
                [('is_demo', '=', True), ('demo_owner', '=', reg.id)])
            self.assertFalse(left, model)
        self.assertTrue(self.batch.exists())
        self.assertTrue(self.sample.exists())


@tagged('post_install', '-at_install')
class TestDemoClassCopies(DemoAccessCase):
    """Each teacher demo gets its own copy of the demo class, made of the
    made-up people only, and every demo sees only its own people in it."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env
        # Codes as long as the fields allow (16): a copy must still get a
        # code of its own.
        exam_type = env['op.exam.type'].search([], limit=1) or env['op.exam.type'].create(
            {'name': 'Term', 'code': 'TERM'})
        today = fields.Date.today()
        cls.exam_session = env['op.exam.session'].create({
            'name': 'Demo Term 1', 'course_id': cls.course.id, 'batch_id': cls.batch.id,
            'exam_code': 'DEMOCLASS-TERM-1', 'start_date': today, 'end_date': today + timedelta(days=5),
            'exam_type': exam_type.id, 'is_demo': True, 'demo_owner': 0})
        start = fields.Datetime.now() + timedelta(days=1)
        cls.exam = env['op.exam'].create({
            'name': 'Demo Maths Paper', 'session_id': cls.exam_session.id, 'subject_id': cls.subject.id,
            'exam_code': 'DEMOCLASS-MATH-1', 'start_time': start, 'end_time': start + timedelta(hours=2),
            'total_marks': 100, 'min_marks': 35, 'is_demo': True, 'demo_owner': 0})
        cls.register_ = env['op.attendance.register'].create({
            'name': 'Demo Register', 'code': 'DEMOCLASS-ATTEND', 'course_id': cls.course.id,
            'batch_id': cls.batch.id, 'is_demo': True, 'demo_owner': 0})

    def _teacher(self, email):
        reg = self._register(role='teacher', email=email, name='Teacher %s' % email.split('@')[0])
        return reg, self._approve(reg)

    def test_every_teacher_demo_gets_own_copy(self):
        own = self.env['op.batch']
        for email in ('t1@demo.test', 't2@demo.test', 't3@demo.test'):
            reg, _password = self._teacher(email)
            batch = reg.faculty_id.assigned_batch_ids
            self.assertEqual(len(batch), 1, email)
            self.assertEqual((batch.is_demo, batch.demo_owner), (True, reg.id), email)
            self.assertNotIn(batch, own | self.batch, email)
            own |= batch
            session = self.env['op.exam.session'].search([('batch_id', '=', batch.id)])
            self.assertEqual(len(session), 1, email)
            self.assertLessEqual(len(session.exam_code), 16)
            self.assertEqual(len(session.exam_ids), 1, email)
            self.assertTrue(self.env['op.attendance.register'].search([('batch_id', '=', batch.id)]), email)
        # The shared sample data is untouched.
        self.assertEqual(self.exam_session.exam_code, 'DEMOCLASS-TERM-1')
        self.assertEqual(self.exam_session.batch_id, self.batch)

    def test_teacher_copy_has_no_other_visitor(self):
        visitor = self._register(email='priya.visitor@demo.test', name='Priya Visitor')
        self._approve(visitor)
        self.assertIn(visitor.student_id,
                      self.env['op.student.course'].search([('batch_id', '=', self.batch.id)]).student_id)
        reg, password = self._teacher('teach.copy2@demo.test')
        batch = reg.faculty_id.assigned_batch_ids
        copies = self.env['op.student.course'].search([('batch_id', '=', batch.id)]).student_id
        self.assertEqual(copies.mapped('name'), [self.sample.name])
        headers = self._sign_in(reg.email, password)
        resp = self._get(f'/api/v1/teacher/classes/{batch.id}/students', headers)
        self.assertEqual(resp.status_code, 200, resp.text)
        self.assertNotIn('Priya', resp.text)
        resp = self._get('/api/v1/teacher/classes', headers)
        self.assertEqual(resp.status_code, 200, resp.text)
        self.assertEqual([c['student_count'] for c in resp.json()['data']['classes']], [1])

    def test_class_copy_failure_refuses_approval(self):
        reg = self._register(role='teacher', email='teach.fail@demo.test')
        Reg = type(self.env['bxi.demo.registration'])
        with patch.object(Reg, '_bxi_copy_section', side_effect=ValueError('boom')):
            resp = self._post(f'/api/v1/admin/demo-registrations/{reg.id}/approve', {}, self._office_headers())
        self.assertEqual(resp.status_code, 400, resp.text)
        self.assertIn('copy of the demo class', resp.json()['error']['message'])
        self.assertEqual(reg.state, 'pending')
        self.assertFalse(reg.faculty_id)
        self.assertFalse(self.env['op.faculty'].search([('email', '=', reg.email)]))

    def test_classmates_are_only_made_up(self):
        first = self._register(email='first.visitor@demo.test', name='First Visitor')
        self._approve(first)
        second = self._register(email='second.visitor@demo.test', name='Second Visitor')
        headers = self._sign_in(second.email, self._approve(second))
        # Inside a demo, the shared class lists only the made-up students
        # and its own student, never another visitor.
        scoped = self.env['op.student.course'].with_context(bxi_demo_scope=second.id).sudo()
        self.assertEqual(scoped.search([('batch_id', '=', self.batch.id)]).student_id,
                         self.sample | second.student_id)
        sid = second.student_id.id
        for url in ('/api/v1/student/dashboard', f'/api/v1/student/timetable?student_id={sid}',
                    f'/api/v1/parent/attendance?student_id={sid}', f'/api/v1/student/report-card?student_id={sid}',
                    f'/api/v1/students/{sid}/profile', '/api/v1/assignments', f'/api/v1/exams/schedule?student_id={sid}'):
            resp = self._get(url, headers)
            self.assertEqual(resp.status_code, 200, url + ' ' + resp.text[:300])
            self.assertNotIn('First Visitor', resp.text, url)

    def test_refusal_message_is_clean(self):
        real_course, real_batch = self._create_class('REALC')
        real = self._create_student('REAL-C1', 'Kiran', 'Realperson')
        self._enroll(real, real_course, real_batch)
        reg = self._register(email='clean.msg@demo.test')
        headers = self._sign_in(reg.email, self._approve(reg))
        for url in (f'/api/v1/parent/attendance?student_id={real.id}', f'/api/v1/student/timetable?student_id={real.id}'):
            resp = self._get(url, headers)
            self.assertIn(resp.status_code, (403, 404), url)
            message = resp.json()['error']['message']
            for word in ('Uh-oh', 'cookies', 'id=', 'op.student', 'Realperson'):
                self.assertNotIn(word, message, url)
