# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""The teacher app's Attendance screens: Student tab, month grid and the
Teacher tab (own attendance and leave cards)."""
from datetime import datetime, timedelta

import pytz

from odoo import fields
from odoo.tests import tagged

from odoo.addons.mail.tests.common import mail_new_test_user

from .common import ApiSupportHttpCase

TZ = pytz.timezone('Asia/Kolkata')


def _utc(day, hour, minute=0):
    return TZ.localize(datetime.combine(day, datetime.min.time()).replace(hour=hour, minute=minute)) \
        .astimezone(pytz.utc).replace(tzinfo=None)


@tagged('post_install', '-at_install')
class TestTeacherAttendanceApi(ApiSupportHttpCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.company.resource_calendar_id.tz = 'Asia/Kolkata'
        cls.teacher_user = mail_new_test_user(cls.env, login='tat_teacher', password='TeacherPass1!',
                                              groups='base.group_user,openeducat_core.group_op_faculty',
                                              tz='Asia/Kolkata')
        cls.other_user = mail_new_test_user(cls.env, login='tat_other', password='OtherPass1!',
                                            groups='base.group_user,openeducat_core.group_op_faculty')
        mail_new_test_user(cls.env, login='tat_coord', password='CoordPass1!',
                           groups='base.group_user,bxi_academic_management.group_academic_coordinator')
        cls.maths = cls.env['op.subject'].create({'name': 'Tat Maths', 'code': 'TAT-M'})
        cls.science = cls.env['op.subject'].create({'name': 'Tat Science', 'code': 'TAT-S'})
        cls.course = cls.env['op.course'].create({'name': 'Tat Class 10', 'code': 'TAT-10'})
        cls.batch = cls.env['op.batch'].create({'name': 'Tat 10 A', 'code': 'TAT-10A', 'course_id': cls.course.id,
                                                'start_date': '2026-01-01', 'end_date': '2032-12-31'})
        cls.faculty = cls._create_faculty(cls.teacher_user, first_name='Tat')
        cls.employee = cls.env['hr.employee'].create({'name': 'Tat Teacher', 'user_id': cls.teacher_user.id})
        cls.faculty.emp_id = cls.employee
        cls.other_faculty = cls._create_faculty(cls.other_user, first_name='Tatother')
        cls.timing = cls.env['op.timing'].create({'name': 'Tat P1', 'hour': '9', 'minute': '00', 'am_pm': 'am',
                                                  'duration': 1.0})
        timetable = cls.env['bxi.timetable'].create({'course_id': cls.course.id, 'batch_id': cls.batch.id})
        cls.env['bxi.timetable.line'].create({'timetable_id': timetable.id, 'day': 'monday',
                                              'timing_id': cls.timing.id, 'subject_id': cls.maths.id,
                                              'teacher_id': cls.faculty.id})
        cls.students = cls.env['op.student']
        for n in range(4):
            student = cls._create_student('TAT-%d' % n, first_name='Tat%d' % n, last_name='Pupil')
            enrollment = cls._enroll(student, cls.course, cls.batch)
            enrollment.roll_number = '10A-%02d' % (n + 1)
            cls.students |= student
        cls.today = datetime.now(TZ).date()
        cls.yesterday = cls.today - timedelta(days=1)

    # -- helpers --------------------------------------------------------------

    def _get(self, url, login='tat_teacher', password='TeacherPass1!'):
        return self.url_open(url, headers=self._headers(login, password))

    def _post(self, url, body, login='tat_teacher', password='TeacherPass1!'):
        return self.url_open(url, headers=self._headers(login, password), json=body, method='POST')

    def _ok(self, resp):
        self.assertEqual(resp.status_code, 200, resp.text)
        return resp.json()['data']

    def _error(self, resp, status, code):
        self.assertEqual(resp.status_code, status, resp.text)
        self.assertEqual(resp.json()['error']['code'], code)

    def _period(self, day, hour, faculty=None, subject=None):
        return self.env['op.session'].create({
            'course_id': self.course.id, 'batch_id': self.batch.id, 'subject_id': (subject or self.maths).id,
            'faculty_id': (faculty or self.faculty).id, 'start_datetime': _utc(day, hour),
            'end_datetime': _utc(day, hour, 45), 'timing_id': self.timing.id})

    # -- Student tab ----------------------------------------------------------

    def test_student_tab_mark_and_summary(self):
        mine = self._period(self.today, 9)
        theirs = self._period(self.today, 10, faculty=self.other_faculty, subject=self.science)
        old = self._period(self.yesterday, 9)
        s0, s1, s2, s3 = self.students
        # Yesterday: s3 absent, the rest present (overall % and alerts).
        self._ok(self._post('/api/v1/teacher/attendance/mark', {
            'section_id': self.batch.id, 'date': fields.Date.to_string(self.yesterday),
            'marks': [{'student_id': s.id, 'status': 'absent' if s == s3 else 'present'} for s in self.students]}))
        self.assertEqual(self.env['hr.attendance'].search_count([('session_id', '=', old.id)]), 4)

        data = self._ok(self._get('/api/v1/teacher/attendance?section_id=%s' % self.batch.id))
        self.assertEqual((data['date'], data['is_today'], data['can_mark']),
                         (fields.Date.to_string(self.today), True, True))
        self.assertEqual(data['mark_period_ids'], mine.ids, 'Only my own period is marked by ✓ / ✗.')
        self.assertEqual([p['id'] for p in data['periods']], [mine.id, theirs.id])
        self.assertEqual(data['cards'], {'total_students': 4, 'present': 0, 'absent': 0, 'late': 0, 'excused': 0,
                                         'not_marked': 4, 'today_pct': None})
        self.assertEqual([r['roll_number'] for r in data['students']], ['10A-01', '10A-02', '10A-03', '10A-04'])

        data = self._ok(self._post('/api/v1/teacher/attendance/mark', {
            'section_id': self.batch.id,
            'marks': [{'student_id': s0.id, 'status': 'present'}, {'student_id': s1.id, 'status': 'absent'},
                      {'student_id': s2.id, 'status': 'late', 'remark': 'Bus'}]}))
        self.assertEqual(data['cards'], {'total_students': 4, 'present': 2, 'absent': 1, 'late': 1, 'excused': 0,
                                         'not_marked': 1, 'today_pct': 66.7})
        rows = {r['student']['id']: r for r in data['students']}
        self.assertEqual((rows[s1.id]['today_status'], rows[s1.id]['today_letter']), ('absent', 'A'))
        self.assertEqual(rows[s0.id]['overall_pct'], 100.0)
        self.assertEqual(rows[s1.id]['overall_pct'], 50.0)
        self.assertEqual(self.env['hr.attendance'].search_count([('session_id', '=', theirs.id)]), 0,
                         "The other teacher's period is left alone.")
        # A second mark of the day updates, never duplicates.
        self._ok(self._post('/api/v1/teacher/attendance/mark', {
            'section_id': self.batch.id, 'marks': [{'student_id': s1.id, 'status': 'present'}]}))
        self.assertEqual(self.env['hr.attendance'].search_count([('session_id', '=', mine.id),
                                                                 ('student_id', '=', s1.id)]), 1)
        # The day's status is the worst of its periods.
        self.env['hr.attendance'].create({'employee_id': s0.employee_id.id, 'session_id': theirs.id,
                                          'status': 'absent'})
        data = self._ok(self._get('/api/v1/teacher/attendance?section_id=%s&threshold=80' % self.batch.id))
        rows = {r['student']['id']: r for r in data['students']}
        self.assertEqual(rows[s0.id]['today_status'], 'absent')
        self.assertEqual(data['class_summary']['lowest_student']['id'], s3.id)
        self.assertEqual(data['class_summary']['lowest_pct'], 0.0)
        self.assertEqual([a['student']['id'] for a in data['alerts']][0], s3.id)
        self.assertEqual(data['alerts'][0]['level'], 'serious')
        # One subject only; search.
        data = self._ok(self._get('/api/v1/teacher/attendance?section_id=%s&subject_id=%s&q=10a-02'
                                  % (self.batch.id, self.maths.id)))
        self.assertEqual([p['id'] for p in data['periods']], [mine.id])
        self.assertEqual([r['student']['id'] for r in data['students']], [s1.id])

    def test_student_tab_refusals(self):
        self._period(self.today, 9)
        url = '/api/v1/teacher/attendance'
        self._error(self._get(url), 400, 'missing_section_id')
        self._error(self._get(url + '?section_id=%s&date=2026-13-01' % self.batch.id), 400, 'invalid_date')
        self._error(self._get(url + '?section_id=%s&threshold=0' % self.batch.id), 400, 'invalid_threshold')
        self._error(self._get(url + '?section_id=%s' % self.batch.id, 'tat_other', 'OtherPass1!'), 403, 'forbidden')
        mark = url + '/mark'
        s0 = self.students[0]
        body = {'section_id': self.batch.id, 'marks': [{'student_id': s0.id, 'status': 'present'}]}
        self._error(self._post(mark, dict(body, date=fields.Date.to_string(self.today + timedelta(days=1)))),
                    400, 'future_date')
        self._error(self._post(mark, dict(body, date=fields.Date.to_string(self.yesterday - timedelta(days=3)))),
                    400, 'no_period')
        self._error(self._post(mark, dict(body, marks=[{'student_id': s0.id, 'status': 'gone'}])), 400,
                    'invalid_status')
        stranger = self._create_student('TAT-X', first_name='Tatx', last_name='Pupil')
        self._error(self._post(mark, dict(body, marks=[{'student_id': stranger.id, 'status': 'present'}])), 400,
                    'not_in_class')
        self._error(self._post(mark, dict(body, marks='all')), 400, 'invalid_marks')
        self._error(self._post(mark, body, 'tat_other', 'OtherPass1!'), 403, 'forbidden')
        self.env['resource.calendar.leaves'].create({
            'name': 'Tat Holiday', 'resource_id': False, 'calendar_id': False, 'company_id': self.env.company.id,
            'date_from': _utc(self.today, 0), 'date_to': _utc(self.today, 23)})
        self._error(self._post(mark, body), 400, 'holiday')
        data = self._ok(self._get(url + '?section_id=%s' % self.batch.id))
        self.assertEqual((data['is_holiday'], data['holiday'], data['can_mark']), (True, 'Tat Holiday', False))
        # A coordinator sees and marks any section.
        self._ok(self._get(url + '?section_id=%s' % self.batch.id, 'tat_coord', 'CoordPass1!'))

    # -- month grid -----------------------------------------------------------

    def test_month_grid(self):
        first = self.today.replace(day=1)
        day1 = first if first < self.today else self.today
        period = self._period(day1, 9)
        s0, s1 = self.students[:2]
        for student, status in ((s0, 'present'), (s1, 'absent')):
            if not student.employee_id:
                student._ensure_attendance_employee()
            self.env['hr.attendance'].create({'employee_id': student.employee_id.id, 'session_id': period.id,
                                              'status': status})
        holiday_day = first + timedelta(days=1) if first + timedelta(days=1) != day1 else first + timedelta(days=2)
        self.env['resource.calendar.leaves'].create({
            'name': 'Tat Fest', 'resource_id': False, 'calendar_id': False, 'company_id': self.env.company.id,
            'date_from': _utc(holiday_day, 0), 'date_to': _utc(holiday_day, 23)})
        month = first.strftime('%Y-%m')
        data = self._ok(self._get('/api/v1/teacher/attendance/grid?section_id=%s&month=%s' % (self.batch.id, month)))
        self.assertEqual(data['month'], month)
        self.assertEqual(len(data['days']), (first.replace(day=28) + timedelta(days=4)).replace(day=1).__sub__(
            timedelta(days=1)).day)
        days = {d['date']: d for d in data['days']}
        self.assertEqual(days[fields.Date.to_string(holiday_day)]['holiday'], 'Tat Fest')
        self.assertTrue(days[fields.Date.to_string(day1)]['is_school_day'])
        rows = {r['student']['id']: r for r in data['students']}
        self.assertEqual(rows[s0.id]['days'][fields.Date.to_string(day1)], 'P')
        self.assertEqual(rows[s1.id]['days'][fields.Date.to_string(day1)], 'A')
        self.assertEqual(rows[s1.id]['days'][fields.Date.to_string(holiday_day)], 'H')
        self.assertEqual((rows[s0.id]['pct'], rows[s1.id]['pct']), (100.0, 0.0))
        self.assertEqual(data['month_pct'], 50.0)
        self.assertEqual([c['code'] for c in data['legend']], ['P', 'A', 'L', 'E', 'H'])
        self._error(self._get('/api/v1/teacher/attendance/grid?section_id=%s&month=2026-1' % self.batch.id), 400,
                    'invalid_month')
        page = self.url_open('/api/v1/teacher/attendance/grid?section_id=%s&limit=2' % self.batch.id,
                             headers=self._headers('tat_teacher', 'TeacherPass1!')).json()
        self.assertEqual((len(page['data']['students']), page['meta']['total']), (2, 4))

    # -- Teacher tab ----------------------------------------------------------

    def test_my_attendance_and_leave_cards(self):
        sick = self.env['hr.leave.type'].create({
            'name': 'Tat Sick Leave', 'requires_allocation': True, 'request_unit': 'day',
            'leave_validation_type': 'no_validation', 'company_id': self.env.company.id})
        allocation = self.env['hr.leave.allocation'].create({
            'name': 'Tat sick days', 'employee_id': self.employee.id, 'holiday_status_id': sick.id,
            'number_of_days': 6, 'date_from': self.today.replace(month=1, day=1)})
        allocation.action_approve()
        # Last month: the first working day present (so a change is shown).
        last_month = (self.today.replace(day=1) - timedelta(days=1)).replace(day=1)
        self.env['hr.attendance'].create({'employee_id': self.employee.id, 'check_in': _utc(last_month, 9),
                                          'check_out': _utc(last_month, 15)})
        # This month: a check-in on the 1st (unless the 1st is today).
        first = self.today.replace(day=1)
        self.env['hr.attendance'].create({'employee_id': self.employee.id, 'check_in': _utc(first, 9),
                                          'check_out': _utc(first, 16)})
        data = self._ok(self._get('/api/v1/teacher/my-attendance'))
        days = {d['date']: d for d in data['days']}
        first_day = days[fields.Date.to_string(first)]
        self.assertEqual(first_day['status'], 'present')
        self.assertEqual(first_day['hours'], 7.0)
        self.assertGreaterEqual(data['present_days'], 1)
        self.assertEqual(data['month'], first.strftime('%Y-%m'))
        cards = {c['key']: c for c in data['leave_cards']}
        self.assertEqual(cards['sick']['type']['id'], sick.id)
        self.assertEqual((cards['sick']['allocated'], cards['sick']['remaining']), (6.0, 6.0))
        self.assertIsNone(cards['casual']['type'])
        self.assertIsNotNone(data['previous_month_pct'])
        self.assertIn('holidays_this_year', data)
        for day in data['days']:
            self.assertIn(day['status'], ('present', 'absent', 'leave', 'holiday', 'weekend', 'future',
                                          'not_checked_in'))
        # Approved time off is "leave", with its type.
        leave_day = next((d for d in data['days'] if d['status'] in ('absent', 'not_checked_in', 'future')
                          and fields.Date.to_date(d['date']) != first), None)
        if leave_day:
            day = fields.Date.to_date(leave_day['date'])
            leave = self.env['hr.leave'].with_context(leave_skip_state_check=True).create({
                'employee_id': self.employee.id, 'holiday_status_id': sick.id,
                'request_date_from': day, 'request_date_to': day})
            if leave.state != 'validate':
                leave.action_approve()
            data = self._ok(self._get('/api/v1/teacher/my-attendance'))
            self.assertEqual({d['date']: d for d in data['days']}[leave_day['date']]['status'], 'leave')
            self.assertEqual(data['absent_reason'], 'Tat Sick Leave')
        # Another month; staff need teacher_id; a student has no teacher tab.
        self._ok(self._get('/api/v1/teacher/my-attendance?month=%s' % last_month.strftime('%Y-%m')))
        self._error(self._get('/api/v1/teacher/my-attendance?month=13'), 400, 'invalid_month')
        self._error(self._get('/api/v1/teacher/my-attendance', 'tat_coord', 'CoordPass1!'), 400, 'missing_teacher_id')
        self._ok(self._get('/api/v1/teacher/my-attendance?teacher_id=%s' % self.faculty.id, 'tat_coord',
                           'CoordPass1!'))
        self._error(self._get('/api/v1/teacher/my-attendance?teacher_id=%s' % self.faculty.id, 'tat_other',
                              'OtherPass1!'), 403, 'forbidden')
