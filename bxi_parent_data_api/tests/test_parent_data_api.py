# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
from datetime import timedelta

from odoo import fields
from odoo.tests import HttpCase, tagged

from odoo.addons.mail.tests.common import mail_new_test_user


@tagged('post_install', '-at_install')
class TestBxiParentDataApi(HttpCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()

        cls.student = cls.env['op.student'].create({
            'first_name': 'Dashboard', 'last_name': 'Kid', 'gr_no': 'DASH-001', 'gender': 'f',
        })

        cls.parent_user = mail_new_test_user(
            cls.env, login='dash_parent', groups='base.group_portal', password='ParentPass1!')
        cls.other_user = mail_new_test_user(
            cls.env, login='dash_other', groups='base.group_portal', password='OtherPass1!')
        cls.staff_user = mail_new_test_user(
            cls.env, login='dash_staff', groups='base.group_user', password='StaffPass1!')
        relationship = cls.env['op.parent.relationship'].search([], limit=1) or cls.env['op.parent.relationship'].create({
            'name': 'Guardian',
        })
        cls.parent = cls.env['op.parent'].create({
            'name': cls.env['res.partner'].create({'name': 'Dashboard Parent', 'is_parent': True}).id,
            'relationship_id': relationship.id,
            'user_id': cls.parent_user.id,
            'student_ids': [(6, 0, [cls.student.id])],
        })

        cls.course = cls.env['op.course'].create({'name': 'Grade 5', 'code': 'G5DASH'})
        cls.batch = cls.env['op.batch'].create({
            'name': 'Batch A', 'code': 'BADASH', 'course_id': cls.course.id,
            'end_date': fields.Date.today() + timedelta(days=180),
        })
        cls.subject = cls.env['op.subject'].create({'name': 'Mathematics', 'code': 'MATHDASH'})
        cls.faculty = cls.env['op.faculty'].create({
            'first_name': 'Dash', 'last_name': 'Teacher', 'birth_date': '1985-01-01', 'gender': 'female',
        })

        # -- attendance fixture ------------------------------------------------
        # hr.attendance is the attendance system of record: five hand-marked
        # days (instant rows, no period) - 3 present, 2 absent.
        today = fields.Date.today()
        now = fields.Datetime.now()
        for i, present in enumerate([True, True, False, True, False]):
            stamp = now - timedelta(days=i, minutes=1)
            cls.env['hr.attendance'].create({
                'employee_id': cls.student.employee_id.id,
                'status': 'present' if present else 'absent',
                'check_in': stamp,
                'check_out': stamp,
            })

        # -- timetable fixture ---------------------------------------------------
        cls.session_soon = cls.env['op.session'].create({
            'start_datetime': fields.Datetime.now() + timedelta(hours=2),
            'end_datetime': fields.Datetime.now() + timedelta(hours=3),
            'course_id': cls.course.id, 'batch_id': cls.batch.id, 'subject_id': cls.subject.id,
            'faculty_id': cls.faculty.id,
            'student_ids': [(6, 0, [cls.student.id])],
            'state': 'confirm',
        })
        cls.session_past = cls.env['op.session'].create({
            'start_datetime': fields.Datetime.now() - timedelta(days=2),
            'end_datetime': fields.Datetime.now() - timedelta(days=2) + timedelta(hours=1),
            'course_id': cls.course.id, 'batch_id': cls.batch.id, 'subject_id': cls.subject.id,
            'faculty_id': cls.faculty.id,
            'student_ids': [(6, 0, [cls.student.id])],
            'state': 'done',
        })

        # -- exam result fixture ---------------------------------------------------
        cls.exam_type = cls.env['op.exam.type'].create({'name': 'Unit Test', 'code': 'UTDASH'})
        cls.exam_session = cls.env['op.exam.session'].create({
            'name': 'Term 1', 'course_id': cls.course.id, 'batch_id': cls.batch.id,
            'exam_code': 'ESDASH', 'start_date': today, 'end_date': today, 'exam_type': cls.exam_type.id,
            'state': 'schedule',
        })
        cls.exam = cls.env['op.exam'].create({
            'session_id': cls.exam_session.id, 'subject_id': cls.subject.id, 'exam_code': 'EXDASH',
            'start_time': fields.Datetime.now(), 'end_time': fields.Datetime.now() + timedelta(hours=1),
            'name': 'Maths Term 1', 'total_marks': 100, 'min_marks': 35, 'state': 'done',
        })
        cls.result_template = cls.env['op.result.template'].create({
            'exam_session_id': cls.exam_session.id, 'name': 'Template',
        })
        cls.marksheet_register = cls.env['op.marksheet.register'].create({
            'exam_session_id': cls.exam_session.id, 'name': 'Marksheet Register',
            'result_template_id': cls.result_template.id, 'state': 'validated',
        })
        cls.marksheet_line = cls.env['op.marksheet.line'].create({
            'marksheet_reg_id': cls.marksheet_register.id, 'student_id': cls.student.id,
        })
        cls.env['op.result.line'].create({
            'marksheet_line_id': cls.marksheet_line.id, 'exam_id': cls.exam.id,
            'student_id': cls.student.id, 'marks': 82,
        })

    def _headers(self, login, password):
        resp = self.url_open('/api/v1/auth/login', json={'login': login, 'password': password})
        return {'Authorization': f'Bearer {resp.json()["data"]["token"]}'}

    # -- exam results ---------------------------------------------------------------

    def test_exam_results_returns_validated_marksheet(self):
        resp = self.url_open(
            f'/api/v1/parent/exam-results?student_id={self.student.id}',
            headers=self._headers('dash_parent', 'ParentPass1!'))
        self.assertEqual(resp.status_code, 200)
        results = resp.json()['data']['results']
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]['status'], 'pass')
        self.assertEqual(results[0]['subjects'][0]['marks'], 82)

    def test_exam_results_forbidden_for_unrelated_user(self):
        resp = self.url_open(
            f'/api/v1/parent/exam-results?student_id={self.student.id}',
            headers=self._headers('dash_other', 'OtherPass1!'))
        self.assertEqual(resp.status_code, 403)

    def test_exam_results_requires_auth(self):
        resp = self.url_open(f'/api/v1/parent/exam-results?student_id={self.student.id}')
        self.assertEqual(resp.status_code, 401)

    # -- attendance ---------------------------------------------------------------------

    def test_attendance_summary_computed_correctly(self):
        resp = self.url_open(
            f'/api/v1/parent/attendance?student_id={self.student.id}',
            headers=self._headers('dash_parent', 'ParentPass1!'))
        self.assertEqual(resp.status_code, 200)
        summary = resp.json()['data']['summary']
        self.assertEqual(summary['total'], 5)
        self.assertEqual(summary['present'], 3)
        self.assertEqual(summary['absent'], 2)
        self.assertEqual(summary['attendance_percentage'], 60.0)

    # -- timetable -----------------------------------------------------------------------

    def test_timetable_returns_only_future_sessions_by_default(self):
        resp = self.url_open(
            f'/api/v1/parent/timetable?student_id={self.student.id}',
            headers=self._headers('dash_parent', 'ParentPass1!'))
        self.assertEqual(resp.status_code, 200)
        sessions = resp.json()['data']['sessions']
        self.assertEqual(len(sessions), 1)
        self.assertEqual(sessions[0]['id'], self.session_soon.id)

    # -- dashboard -----------------------------------------------------------------------

    def test_dashboard_aggregates_everything(self):
        resp = self.url_open(
            f'/api/v1/parent/dashboard?student_id={self.student.id}',
            headers=self._headers('dash_parent', 'ParentPass1!'))
        self.assertEqual(resp.status_code, 200)
        data = resp.json()['data']
        self.assertEqual(data['student']['id'], self.student.id)
        self.assertIn('fee_summary', data)
        self.assertEqual(data['attendance_last_30_days']['present'], 3)
        self.assertEqual(len(data['upcoming_sessions']), 1)
        self.assertEqual(data['latest_exam_result']['status'], 'pass')

    def test_dashboard_forbidden_for_unrelated_user(self):
        resp = self.url_open(
            f'/api/v1/parent/dashboard?student_id={self.student.id}',
            headers=self._headers('dash_other', 'OtherPass1!'))
        self.assertEqual(resp.status_code, 403)

    def test_missing_student_id_rejected(self):
        resp = self.url_open('/api/v1/parent/dashboard', headers=self._headers('dash_parent', 'ParentPass1!'))
        self.assertEqual(resp.status_code, 400)

    # -- shared auth/authorization gaps across all routes ----------------------------

    def test_exam_results_student_not_found(self):
        resp = self.url_open(
            '/api/v1/parent/exam-results?student_id=999999999',
            headers=self._headers('dash_parent', 'ParentPass1!'))
        self.assertEqual(resp.status_code, 404)

    def test_exam_results_missing_student_id(self):
        resp = self.url_open('/api/v1/parent/exam-results', headers=self._headers('dash_parent', 'ParentPass1!'))
        self.assertEqual(resp.status_code, 400)

    def test_exam_results_accessible_by_staff_user(self):
        resp = self.url_open(
            f'/api/v1/parent/exam-results?student_id={self.student.id}',
            headers=self._headers('dash_staff', 'StaffPass1!'))
        self.assertEqual(resp.status_code, 200)

    # -- attendance ---------------------------------------------------------------------

    def test_attendance_forbidden_for_unrelated_user(self):
        resp = self.url_open(
            f'/api/v1/parent/attendance?student_id={self.student.id}',
            headers=self._headers('dash_other', 'OtherPass1!'))
        self.assertEqual(resp.status_code, 403)

    def test_attendance_requires_auth(self):
        resp = self.url_open(f'/api/v1/parent/attendance?student_id={self.student.id}')
        self.assertEqual(resp.status_code, 401)

    def test_attendance_missing_student_id(self):
        resp = self.url_open('/api/v1/parent/attendance', headers=self._headers('dash_parent', 'ParentPass1!'))
        self.assertEqual(resp.status_code, 400)

    def test_attendance_student_not_found(self):
        resp = self.url_open(
            '/api/v1/parent/attendance?student_id=999999999',
            headers=self._headers('dash_parent', 'ParentPass1!'))
        self.assertEqual(resp.status_code, 404)

    def test_attendance_custom_date_range_narrows_records(self):
        today = fields.Date.today()
        date_from = fields.Date.to_string(today - timedelta(days=1))
        resp = self.url_open(
            f'/api/v1/parent/attendance?student_id={self.student.id}'
            f'&date_from={date_from}&date_to={fields.Date.to_string(today)}',
            headers=self._headers('dash_parent', 'ParentPass1!'))
        self.assertEqual(resp.status_code, 200)
        summary = resp.json()['data']['summary']
        # Only the two most recent marked days (today, yesterday) fall in range.
        self.assertEqual(summary['total'], 2)

    # -- timetable -----------------------------------------------------------------------

    def test_timetable_forbidden_for_unrelated_user(self):
        resp = self.url_open(
            f'/api/v1/parent/timetable?student_id={self.student.id}',
            headers=self._headers('dash_other', 'OtherPass1!'))
        self.assertEqual(resp.status_code, 403)

    def test_timetable_requires_auth(self):
        resp = self.url_open(f'/api/v1/parent/timetable?student_id={self.student.id}')
        self.assertEqual(resp.status_code, 401)

    def test_timetable_missing_student_id(self):
        resp = self.url_open('/api/v1/parent/timetable', headers=self._headers('dash_parent', 'ParentPass1!'))
        self.assertEqual(resp.status_code, 400)

    def test_timetable_student_not_found(self):
        resp = self.url_open(
            '/api/v1/parent/timetable?student_id=999999999',
            headers=self._headers('dash_parent', 'ParentPass1!'))
        self.assertEqual(resp.status_code, 404)

    def test_timetable_custom_date_range_includes_past_session(self):
        date_from = fields.Datetime.to_string(fields.Datetime.now() - timedelta(days=3))
        date_to = fields.Datetime.to_string(fields.Datetime.now() - timedelta(days=1))
        resp = self.url_open(
            f'/api/v1/parent/timetable?student_id={self.student.id}'
            f'&date_from={date_from}&date_to={date_to}',
            headers=self._headers('dash_parent', 'ParentPass1!'))
        self.assertEqual(resp.status_code, 200)
        sessions = resp.json()['data']['sessions']
        self.assertEqual(len(sessions), 1)
        self.assertEqual(sessions[0]['id'], self.session_past.id)

    # -- dashboard -----------------------------------------------------------------------

    def test_dashboard_requires_auth(self):
        resp = self.url_open(f'/api/v1/parent/dashboard?student_id={self.student.id}')
        self.assertEqual(resp.status_code, 401)

    def test_dashboard_student_not_found(self):
        resp = self.url_open(
            '/api/v1/parent/dashboard?student_id=999999999',
            headers=self._headers('dash_parent', 'ParentPass1!'))
        self.assertEqual(resp.status_code, 404)

    def test_dashboard_accessible_by_staff_user(self):
        resp = self.url_open(
            f'/api/v1/parent/dashboard?student_id={self.student.id}',
            headers=self._headers('dash_staff', 'StaffPass1!'))
        self.assertEqual(resp.status_code, 200)

    def test_dashboard_empty_state_for_student_with_no_data(self):
        bare_student = self.env['op.student'].create({
            'first_name': 'Bare', 'last_name': 'Kid', 'gr_no': 'DASH-002', 'gender': 'm',
        })
        resp = self.url_open(
            f'/api/v1/parent/dashboard?student_id={bare_student.id}',
            headers=self._headers('dash_staff', 'StaffPass1!'))
        self.assertEqual(resp.status_code, 200)
        data = resp.json()['data']
        self.assertEqual(data['attendance_last_30_days']['total'], 0)
        self.assertEqual(data['attendance_last_30_days']['attendance_percentage'], 0.0)
        self.assertEqual(data['upcoming_sessions'], [])
        self.assertIsNone(data['latest_exam_result'])

    # -- the student's own login ------------------------------------------------------

    def _student_headers(self):
        """Signs the fixture student in through their own portal account."""
        if not self.student.user_id:
            user = mail_new_test_user(
                self.env, login='dash_student', groups='base.group_portal', password='StudentPass1!')
            self.student.user_id = user
        return self._headers('dash_student', 'StudentPass1!')

    def test_student_reads_own_data(self):
        headers = self._student_headers()
        for path in ('exam-results', 'attendance', 'timetable', 'dashboard'):
            resp = self.url_open(f'/api/v1/parent/{path}?student_id={self.student.id}', headers=headers)
            self.assertEqual(resp.status_code, 200, path)

    def test_student_defaults_to_own_record(self):
        headers = self._student_headers()
        resp = self.url_open('/api/v1/parent/dashboard', headers=headers)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()['data']['student']['id'], self.student.id)
        resp = self.url_open('/api/v1/parent/exam-results', headers=headers)
        self.assertEqual(resp.json()['data']['results'][0]['subjects'][0]['marks'], 82)

    def test_student_cannot_read_another_student(self):
        headers = self._student_headers()
        classmate = self.env['op.student'].create({
            'first_name': 'Class', 'last_name': 'Mate', 'gr_no': 'DASH-003', 'gender': 'm',
        })
        for path in ('exam-results', 'attendance', 'timetable', 'dashboard'):
            resp = self.url_open(f'/api/v1/parent/{path}?student_id={classmate.id}', headers=headers)
            self.assertEqual(resp.status_code, 403, path)

    # -- student app: subject-wise attendance, holidays, export -----------------------

    def test_attendance_by_subject_previous_period_and_reason(self):
        science = self.env['op.subject'].create({'name': 'Dash Science', 'code': 'SCIDASH'})
        now = fields.Datetime.now()
        for days_ago, subject, status, remark in ((3, self.subject, 'present', False),
                                                  (4, science, 'absent', 'Medical leave'),
                                                  (5, science, 'present', False)):
            start = now - timedelta(days=days_ago, hours=1)
            session = self.env['op.session'].create({
                'start_datetime': start, 'end_datetime': start + timedelta(minutes=50),
                'course_id': self.course.id, 'batch_id': self.batch.id, 'subject_id': subject.id,
                'faculty_id': self.faculty.id, 'student_ids': [(6, 0, self.student.ids)], 'state': 'done'})
            self.env['hr.attendance'].create({
                'employee_id': self.student.employee_id.id, 'session_id': session.id, 'status': status,
                'remark': remark, 'check_in': start, 'check_out': start})
        data = self.url_open(f'/api/v1/parent/attendance?student_id={self.student.id}',
                             headers=self._headers('dash_parent', 'ParentPass1!')).json()['data']
        subjects = {s['subject']: s for s in data['subjects']}
        self.assertEqual((subjects['Dash Science']['present'], subjects['Dash Science']['total'],
                          subjects['Dash Science']['percentage']), (1, 2, 50.0))
        self.assertEqual(subjects['Dash Science']['teacher']['id'], self.faculty.id)
        self.assertIn('change', data['previous_period'])
        reasons = [d['remark'] for d in data['days'] if d['remark']]
        self.assertEqual(reasons, ['Medical leave'])

    def test_attendance_of_one_subject(self):
        science = self.env['op.subject'].create({'name': 'Dash Science', 'code': 'SCIDASH'})
        unused = self.env['op.subject'].create({'name': 'Dash Art', 'code': 'ARTDASH'})
        now = fields.Datetime.now()
        # The last one is in the 30 days before.
        for days_ago, subject, status in ((3, self.subject, 'present'), (4, science, 'absent'),
                                          (5, science, 'present'), (40, science, 'present')):
            start = now - timedelta(days=days_ago, hours=1)
            session = self.env['op.session'].create({
                'start_datetime': start, 'end_datetime': start + timedelta(minutes=50),
                'course_id': self.course.id, 'batch_id': self.batch.id, 'subject_id': subject.id,
                'faculty_id': self.faculty.id, 'student_ids': [(6, 0, self.student.ids)], 'state': 'done'})
            self.env['hr.attendance'].create({
                'employee_id': self.student.employee_id.id, 'session_id': session.id, 'status': status,
                'check_in': start, 'check_out': start})

        def get(query=''):
            return self.url_open(f'/api/v1/parent/attendance?student_id={self.student.id}{query}',
                                 headers=self._headers('dash_parent', 'ParentPass1!'))

        data = get(f'&subject_id={science.id}').json()['data']
        self.assertEqual(data['subject'], {'id': science.id, 'name': 'Dash Science'})
        self.assertEqual([s['subject'] for s in data['subjects']], ['Dash Science'])
        self.assertEqual((data['summary']['total'], data['summary']['present'], data['summary']['absent'],
                          data['summary']['attendance_percentage']), (2, 1, 1, 50.0))
        self.assertEqual({r['subject_id'] for r in data['records']}, {science.id})
        self.assertEqual((len(data['records']), len(data['days'])), (2, 2))
        self.assertEqual(data['previous_period'], {'attendance_percentage': 100.0, 'change': -50.0})
        # A subject without marks: nothing, not everything.
        data = get(f'&subject_id={unused.id}').json()['data']
        self.assertEqual((data['summary']['total'], data['subjects'], data['records']), (0, [], []))
        # Without the filter: all subjects, as before.
        data = get().json()['data']
        self.assertIsNone(data['subject'])
        self.assertGreater(data['summary']['total'], 2)
        for value, status, code in (('abc', 400, 'invalid_subject_id'), ('99999999', 404, 'subject_not_found')):
            resp = get('&subject_id=' + value)
            self.assertEqual((resp.status_code, resp.json()['error']['code']), (status, code), resp.text)

    def test_wrong_dates_are_refused(self):
        headers = self._headers('dash_parent', 'ParentPass1!')
        for path in ('attendance', 'timetable', 'timetable/export'):
            url = f'/api/v1/parent/{path}?student_id={self.student.id}'
            for key in ('date_from', 'date_to'):
                for value in ('abc', '2026-02-31', '31/12/2026', '0001-01-01', '9999-12-31'):
                    resp = self.url_open(f'{url}&{key}={value}', headers=headers)
                    self.assertEqual((resp.status_code, resp.json()['error']['code']), (400, 'invalid_date'),
                                     (path, key, value, resp.text))
                    self.assertIn(key, resp.json()['error']['message'])
            good = self.url_open(f'{url}&date_from=2026-08-01&date_to=2026-08-31', headers=headers)
            self.assertEqual(good.status_code, 200, good.text)

    def test_timetable_marks_holidays_and_exports_ics(self):
        holiday = self.env['resource.calendar.leaves'].create({
            'name': 'Dash Holiday', 'date_from': self.session_soon.start_datetime - timedelta(minutes=30),
            'date_to': self.session_soon.end_datetime + timedelta(minutes=30), 'resource_id': False,
            'calendar_id': False, 'company_id': self.env.company.id})
        headers = self._headers('dash_parent', 'ParentPass1!')
        data = self.url_open(f'/api/v1/parent/timetable?student_id={self.student.id}', headers=headers).json()['data']
        session = next(s for s in data['sessions'] if s['id'] == self.session_soon.id)
        self.assertTrue(session['is_holiday'])
        self.assertEqual([h['id'] for h in data['holidays']], holiday.ids)

        holiday.unlink()
        resp = self.url_open(f'/api/v1/parent/timetable/export?student_id={self.student.id}', headers=headers)
        self.assertEqual(resp.status_code, 200, resp.text)
        self.assertIn('text/calendar', resp.headers['Content-Type'])
        body = resp.text
        self.assertTrue(body.startswith('BEGIN:VCALENDAR'))
        self.assertIn('UID:orbix-session-%s@' % self.session_soon.id, body)
        self.assertIn('SUMMARY:Mathematics', body)
        too_long = self.url_open(f'/api/v1/parent/timetable/export?student_id={self.student.id}'
                                 '&date_from=2026-01-01&date_to=2026-12-31', headers=headers)
        self.assertEqual(too_long.json()['error']['code'], 'range_too_long')

    def test_attendance_month_calendar(self):
        """?month: the Attendance screen's calendar, day counts and the
        change from the month before."""
        calendar = self.env.company.resource_calendar_id
        calendar.tz = 'Asia/Kolkata'
        open_days = {int(line.dayofweek) for line in calendar.attendance_ids if not line.display_type}

        def mark(day, status, remark=False):
            stamp = fields.Datetime.to_datetime('%s 08:00:00' % day)
            self.env['hr.attendance'].create({'employee_id': self.student.employee_id.id, 'status': status,
                                              'remark': remark, 'check_in': stamp, 'check_out': stamp})

        mark('2026-02-10', 'present')
        mark('2026-02-11', 'absent')
        mark('2026-03-02', 'present')
        mark('2026-03-03', 'late')
        mark('2026-03-04', 'absent', 'Medical Leave')
        mark('2026-03-05', 'absent', 'Medical Leave')
        mark('2026-03-06', 'excused')
        # Holi, a school closure: 10 March in the school's time zone.
        self.env['resource.calendar.leaves'].create({
            'name': 'Holi', 'date_from': '2026-03-09 18:30:00', 'date_to': '2026-03-10 18:29:59',
            'resource_id': False, 'calendar_id': calendar.id})
        headers = self._headers('dash_parent', 'ParentPass1!')
        data = self.url_open(f'/api/v1/parent/attendance?student_id={self.student.id}&month=2026-03',
                             headers=headers).json()['data']
        self.assertEqual((data['month'], data['date_from'], data['date_to']), ('2026-03', '2026-03-01', '2026-03-31'))
        self.assertEqual(data['day_summary'], {'school_days': 5, 'present_days': 2, 'absent_days': 2,
                                               'excused_days': 1, 'late_days': 1, 'absent_reason': 'Medical Leave'})
        # Periods: 1 present of 5 = 20%; February 1 of 2 = 50%.
        self.assertEqual(data['summary']['attendance_percentage'], 20.0)
        self.assertEqual(data['previous_period'], {'attendance_percentage': 50.0, 'change': -30.0})
        days = {day['date']: day for day in data['calendar']}
        self.assertEqual(len(days), 31)
        self.assertEqual([days['2026-03-0%s' % n]['status'] for n in range(2, 7)],
                         ['present', 'late', 'absent', 'absent', 'excused'])
        self.assertEqual((days['2026-03-10']['status'], days['2026-03-10']['holiday']), ('holiday', 'Holi'))
        self.assertEqual(days['2026-03-02']['weekday'], 'Mon')
        for date_text, day in days.items():
            if day['status'] in ('present', 'late', 'absent', 'excused', 'holiday'):
                continue
            weekday = fields.Date.to_date(date_text).weekday()
            self.assertEqual(day['status'], 'no_record' if weekday in open_days else 'weekend', date_text)
        for bad in ('2026-13', '26-03', 'march'):
            resp = self.url_open(f'/api/v1/parent/attendance?student_id={self.student.id}&month={bad}',
                                 headers=headers)
            self.assertEqual((resp.status_code, resp.json()['error']['code']), (400, 'invalid_month'))
