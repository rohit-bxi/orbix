# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
from datetime import timedelta
from unittest.mock import patch

from odoo import fields
from odoo.exceptions import AccessDenied, UserError
from odoo.tests import tagged

from odoo.addons.bxi_api_support.tests.common import ApiSupportHttpCase

CODE = 123456
PATCH_CODE = 'odoo.addons.bxi_demo_access.models.demo_email_code.secrets.randbelow'


@tagged('post_install', '-at_install')
class TestDemoAccess(ApiSupportHttpCase):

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
        self.assertEqual(faculty.assigned_batch_ids, self.batch)
        self.assertEqual(reg.user_id._bxi_school_context()['teaching_batches'], self.batch)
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
