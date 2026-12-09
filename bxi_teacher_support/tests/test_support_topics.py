# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""Contact Support: Quick Help topics, the ticket form's choices and
tickets with a topic, issue type, ticked boxes, priority, module, date,
assessment and screenshots."""
import base64
import unittest
from datetime import timedelta

from odoo import fields
from odoo.tests import HttpCase, tagged

from odoo.addons.mail.tests.common import mail_new_test_user

PNG = base64.b64encode(b'\x89PNG\r\n\x1a\n' + b'0' * 64).decode()


@tagged('post_install', '-at_install')
class TestSupportTopics(HttpCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.teacher_user = mail_new_test_user(
            cls.env, login='stp_teacher', groups='base.group_user', password='TeacherPass1!')
        cls.faculty = cls.env['op.faculty'].create({
            'first_name': 'Stp', 'last_name': 'Teacher', 'birth_date': '1985-01-01', 'gender': 'male',
            'user_id': cls.teacher_user.id,
        })
        cls.other_user = mail_new_test_user(
            cls.env, login='stp_other', groups='base.group_user', password='OtherPass1!')
        cls.env['op.faculty'].create({
            'first_name': 'Stp', 'last_name': 'Other', 'birth_date': '1985-01-01', 'gender': 'male',
            'user_id': cls.other_user.id,
        })
        cls.student_user = mail_new_test_user(
            cls.env, login='stp_student', groups='base.group_portal', password='StudentPass1!')
        cls.student = cls.env['op.student'].create({
            'first_name': 'Stp', 'last_name': 'Student', 'gr_no': 'STP-001', 'gender': 'f',
            'user_id': cls.student_user.id,
        })
        cls.assignment = None
        if 'op.assignment' in cls.env and 'grading.assignment.type' in cls.env:
            subject = cls.env['op.subject'].create({'name': 'Stp Maths', 'code': 'STP-M'})
            course = cls.env['op.course'].create({'name': 'Stp Class 6', 'code': 'STP-6',
                                                  'subject_ids': [(6, 0, subject.ids)]})
            batch = cls.env['op.batch'].create({'name': 'Stp 6 A', 'code': 'STP-6A', 'course_id': course.id,
                                                'start_date': '2026-01-01', 'end_date': '2032-12-31'})
            hw_type = cls.env['grading.assignment.type'].create({'name': 'Stp Homework', 'code': 'STP-HW'})
            cls.assignment = cls.env['op.assignment'].create({
                'name': 'Stp Fractions', 'description': 'Do it', 'course_id': course.id, 'batch_id': batch.id,
                'subject_id': subject.id, 'assignment_type': hw_type.id, 'faculty_id': cls.faculty.id,
                'issued_date': fields.Datetime.now() - timedelta(days=3),
                'submission_date': fields.Datetime.now() + timedelta(days=3), 'marks': 10,
                'allocation_ids': [(6, 0, cls.student.ids)]})

    def _headers(self, login, password):
        resp = self.url_open('/api/v1/auth/login', json={'login': login, 'password': password})
        return {'Authorization': 'Bearer %s' % resp.json()['data']['token']}

    def _get(self, url, login='stp_teacher', password='TeacherPass1!'):
        return self.url_open(url, headers=self._headers(login, password))

    def _post(self, payload, login='stp_teacher', password='TeacherPass1!'):
        return self.url_open('/api/v1/support/tickets', json=payload, headers=self._headers(login, password))

    def _error(self, resp, status, code):
        self.assertEqual(resp.status_code, status, resp.text)
        self.assertEqual(resp.json()['error']['code'], code, resp.text)

    def test_topics_and_topic_screen(self):
        resp = self._get('/api/v1/support/topics')
        self.assertEqual(resp.status_code, 200, resp.text)
        keys = [t['key'] for t in resp.json()['data']['topics']]
        self.assertEqual(keys, ['login', 'attendance_reports', 'assignments_evaluation', 'timetable_calendar',
                                'technical_errors', 'account_profile'])
        found = self._get('/api/v1/support/topics?q=otp').json()['data']['topics']
        self.assertEqual([t['key'] for t in found], ['login'])

        login = self._get('/api/v1/support/topics/login').json()['data']
        self.assertEqual(login['sub_issues'], ['Login Issues', 'Unable to Login', 'Account Locked',
                                               'OTP Not Received'])
        self.assertEqual(login['tips_title'], 'Quick Solutions')
        self.assertEqual(len(login['tips']), 3)
        self.assertEqual(login['submit_label'], 'Submit Login Issue')
        self.assertEqual(len(login['other_topics']), 5)
        self.assertFalse(login['fields']['issue_type'])

        attendance = self._get('/api/v1/support/topics/attendance_reports').json()['data']
        self.assertEqual(attendance['fields'], {'issue_type': True, 'priority': True, 'date': True,
                                                'assessment': False})
        self.assertEqual([p['key'] for p in attendance['priorities']], ['low', 'normal', 'high', 'urgent'])
        evaluation = self._get('/api/v1/support/topics/assignments_evaluation').json()['data']
        self.assertTrue(evaluation['fields']['assessment'])
        if self.assignment:
            self.assertIn('assignment:%s' % self.assignment.id, [a['key'] for a in evaluation['assessments']])
        self._error(self._get('/api/v1/support/topics/nope'), 404, 'not_found')

        # An archived topic disappears; one for parents only is not a teacher's.
        self.env.ref('bxi_teacher_support.support_topic_login').active = False
        self.env.ref('bxi_teacher_support.support_topic_technical_errors').audience = 'parent'
        keys = [t['key'] for t in self._get('/api/v1/support/topics').json()['data']['topics']]
        self.assertNotIn('login', keys)
        self.assertNotIn('technical_errors', keys)

    def test_ticket_options(self):
        data = self._get('/api/v1/support/ticket-options').json()['data']
        values = [item['value'] for item in data['issue_types']]
        self.assertIn('Attendance Missing', values)
        self.assertIn('Login Issues', values)  # a topic without types stands for itself
        self.assertEqual(values[-1], 'Other')
        self.assertEqual(data['default_priority'], 'normal')
        self.assertIn('attendance', [m['key'] for m in data['related_modules']])
        self.assertEqual(data['screenshots']['max_files'], 5)
        if self.assignment:
            self.assertEqual([a['key'] for a in data['assessments'] if a['type'] == 'assignment'],
                             ['assignment:%s' % self.assignment.id])
            # The student sees the homework allocated to them; another teacher does not.
            student = self._get('/api/v1/support/ticket-options', 'stp_student', 'StudentPass1!').json()['data']
            self.assertIn('assignment:%s' % self.assignment.id, [a['key'] for a in student['assessments']])
            other = self._get('/api/v1/support/ticket-options', 'stp_other', 'OtherPass1!').json()['data']
            self.assertEqual(other['assessments'], [])

    def test_ticket_from_topic_with_screenshots(self):
        yesterday = fields.Date.to_string(fields.Date.today() - timedelta(days=1))
        resp = self._post({
            'topic': 'attendance_reports', 'issue_type': 'attendance missing', 'priority': 'high',
            'related_module': 'attendance', 'date': yesterday, 'description': 'Period 3 is blank.',
            'attachments': [{'name': 'shot.png', 'mimetype': 'image/png', 'data': PNG}]})
        self.assertEqual(resp.status_code, 200, resp.text)
        data = resp.json()['data']
        self.assertEqual(data['name'], 'Attendance & Reports: Attendance Missing')
        self.assertEqual((data['issue_type'], data['priority'], data['status']), ('Attendance Missing', 'high', 'open'))
        self.assertEqual((data['related_module'], data['date']), ('attendance', yesterday))
        self.assertEqual(data['topic']['key'], 'attendance_reports')
        self.assertTrue(data['number'].startswith('#'))
        self.assertIn('Attendance & Reports', data['tags'])
        self.assertIn('Teacher', data['tags'])
        self.assertEqual(len(data['screenshots']), 1)
        ticket = self.env['helpdesk.ticket'].browse(data['id'])
        self.assertEqual(ticket.priority, '2')

        file_resp = self._get(data['screenshots'][0]['url'])
        self.assertEqual(file_resp.status_code, 200)
        self.assertTrue(file_resp.content.startswith(b'\x89PNG'))
        self._error(self._get(data['screenshots'][0]['url'], 'stp_other', 'OtherPass1!'), 404, 'not_found')

        listed = self._get('/api/v1/support/tickets?status=open&limit=2').json()
        self.assertEqual(listed['data']['tickets'][0]['id'], ticket.id)
        self.assertEqual(listed['data']['tickets'][0]['issue_type'], 'Attendance Missing')
        self.assertEqual(self._get('/api/v1/support/tickets?status=resolved').json()['data']['tickets'], [])
        self._error(self._get('/api/v1/support/tickets?status=done'), 400, 'invalid_status')

        # Ticked boxes, no subject: the subject comes from the topic and the boxes.
        resp = self._post({'topic': 'technical_errors', 'sub_issues': ['App Crash', 'slow performance']})
        self.assertEqual(resp.status_code, 200, resp.text)
        data = resp.json()['data']
        self.assertEqual(data['sub_issues'], ['App Crash', 'Slow Performance'])
        self.assertEqual(data['name'], 'Technical Errors: App Crash, Slow Performance')
        self.assertEqual(data['priority'], 'normal')

    def test_ticket_assessment(self):
        if not self.assignment:
            raise unittest.SkipTest('Homework is not installed.')
        key = 'assignment:%s' % self.assignment.id
        resp = self._post({'topic': 'assignments_evaluation', 'issue_type': 'Marks Not Updated', 'assessment': key})
        self.assertEqual(resp.status_code, 200, resp.text)
        self.assertEqual(resp.json()['data']['assessment']['name'], 'Stp Fractions')
        self._error(self._post({'topic': 'assignments_evaluation', 'assessment': key}, 'stp_other', 'OtherPass1!'),
                    400, 'invalid_assessment')
        self._error(self._post({'topic': 'assignments_evaluation', 'assessment': 'quiz:1'}), 400,
                    'invalid_assessment')

    def test_ticket_refusals(self):
        self._error(self._post({'description': ''}), 400, 'missing_subject')
        self._error(self._post({'topic': 'nope'}), 400, 'invalid_topic')
        self._error(self._post({'topic': 'login', 'issue_type': 'Wrong Timetable'}), 400, 'invalid_issue_type')
        self._error(self._post({'topic': 'login', 'sub_issues': ['App Crash']}), 400, 'invalid_sub_issues')
        self._error(self._post({'subject': 'x', 'sub_issues': ['App Crash']}), 400, 'invalid_sub_issues')
        self._error(self._post({'subject': 'x', 'sub_issues': 'App Crash'}), 400, 'invalid_sub_issues')
        self._error(self._post({'subject': 'x', 'priority': 'asap'}), 400, 'invalid_priority')
        self._error(self._post({'subject': 'x', 'related_module': 'cafeteria'}), 400, 'invalid_related_module')
        self._error(self._post({'subject': 'x', 'date': '2026-13-40'}), 400, 'invalid_date')
        self._error(self._post({'subject': 'x', 'date': 20260101}), 400, 'invalid_date')
        tomorrow = fields.Date.to_string(fields.Date.today() + timedelta(days=2))
        self._error(self._post({'subject': 'x', 'date': tomorrow}), 400, 'invalid_date')
        self._error(self._post({'subject': 'x', 'attachments': [
            {'name': 'a.txt', 'mimetype': 'text/plain', 'data': PNG}]}), 400, 'invalid_file_type')
        self._error(self._post({'subject': 'x', 'attachments': [
            {'name': 's%s.png' % i, 'mimetype': 'image/png', 'data': PNG} for i in range(6)]}), 400, 'too_many_files')
        big = base64.b64encode(b'0' * (5 * 1024 * 1024 + 1)).decode()
        self._error(self._post({'subject': 'x', 'attachments': [
            {'name': 'big.png', 'mimetype': 'image/png', 'data': big}]}), 413, 'file_too_large')
        # The old form still works: a subject and nothing else.
        resp = self._post({'subject': 'Plain ticket', 'issue_type': 'Other'})
        self.assertEqual(resp.status_code, 200, resp.text)
        self.assertEqual(resp.json()['data']['issue_type'], 'Other')

    def test_multipart_ticket(self):
        headers = self._headers('stp_teacher', 'TeacherPass1!')
        resp = self.url_open('/api/v1/support/tickets', data={
            'topic': 'account_profile', 'sub_issues': '["Role Access Issue"]', 'description': 'Cannot see Admin.',
        }, files={'files': ('s.png', base64.b64decode(PNG), 'image/png')}, headers=headers)
        self.assertEqual(resp.status_code, 200, resp.text)
        data = resp.json()['data']
        self.assertEqual(data['sub_issues'], ['Role Access Issue'])
        self.assertEqual(len(data['screenshots']), 1)
