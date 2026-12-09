# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""The teacher's Smart Calendar (items, Today's Events, banner, Work
Areas), holidays and cancelled periods on the timetable, and Export
Schedule (PDF / .ics)."""
from datetime import datetime, timedelta
from unittest.mock import patch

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
class TestTeacherCalendarApi(ApiSupportHttpCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.company.resource_calendar_id.tz = 'Asia/Kolkata'
        cls.teacher_user = mail_new_test_user(cls.env, login='tcal_teacher', password='TeacherPass1!',
                                              groups='base.group_user,openeducat_core.group_op_faculty',
                                              tz='Asia/Kolkata')
        mail_new_test_user(cls.env, login='tcal_coord', password='CoordPass1!',
                           groups='base.group_user,bxi_academic_management.group_academic_coordinator')
        cls.maths = cls.env['op.subject'].create({'name': 'Tcal Maths', 'code': 'TCAL-M'})
        cls.course = cls.env['op.course'].create({'name': 'Tcal Class 9', 'code': 'TCAL-9',
                                                  'subject_ids': [(6, 0, cls.maths.ids)]})
        cls.batch = cls.env['op.batch'].create({'name': 'Tcal 9 A', 'code': 'TCAL-9A', 'course_id': cls.course.id,
                                                'start_date': '2026-01-01', 'end_date': '2032-12-31'})
        cls.other_course = cls.env['op.course'].create({'name': 'Tcal Class 3', 'code': 'TCAL-3'})
        cls.faculty = cls._create_faculty(cls.teacher_user, first_name='Tcal')
        cls.timing = cls.env['op.timing'].create({'name': 'Tcal P1', 'hour': '9', 'minute': '00', 'am_pm': 'am',
                                                  'duration': 1.0})
        timetable = cls.env['bxi.timetable'].create({'course_id': cls.course.id, 'batch_id': cls.batch.id})
        cls.env['bxi.timetable.line'].create({'timetable_id': timetable.id, 'day': 'monday',
                                              'timing_id': cls.timing.id, 'subject_id': cls.maths.id,
                                              'teacher_id': cls.faculty.id})
        cls.student = cls._create_student('TCAL-1', first_name='Tcal', last_name='Pupil')
        cls._enroll(cls.student, cls.course, cls.batch)
        cls.today = datetime.now(TZ).date()

    def _get(self, url, login='tcal_teacher', password='TeacherPass1!'):
        return self.url_open(url, headers=self._headers(login, password))

    def _ok(self, resp):
        self.assertEqual(resp.status_code, 200, resp.text)
        return resp.json()['data']

    def _error(self, resp, status, code):
        self.assertEqual(resp.status_code, status, resp.text)
        self.assertEqual(resp.json()['error']['code'], code)

    def _period(self, day, hour, state=None):
        session = self.env['op.session'].create({
            'course_id': self.course.id, 'batch_id': self.batch.id, 'subject_id': self.maths.id,
            'faculty_id': self.faculty.id, 'start_datetime': _utc(day, hour), 'end_datetime': _utc(day, hour, 45),
            'timing_id': self.timing.id})
        if state:
            session.state = state
        return session

    def _holiday(self, day, name, courses=None):
        vals = {'name': name, 'date_from': _utc(day, 0), 'date_to': _utc(day, 23, 59)}
        if courses:
            vals['bxi_class_ids'] = [(6, 0, courses.ids)]
        return self.env['resource.calendar.leaves'].create(vals)

    def test_calendar_items_today_banner_and_work_areas(self):
        in_three = self.today + timedelta(days=3)
        holiday = self._holiday(in_three, 'Tcal Founders Day')
        self._holiday(in_three + timedelta(days=1), 'Tcal Class 3 Trip', self.other_course)
        exam_type = self.env['op.exam.type'].create({'name': 'Tcal Unit', 'code': 'TCAL-U'})
        session = self.env['op.exam.session'].create({
            'name': 'Tcal Unit Test', 'course_id': self.course.id, 'batch_id': self.batch.id, 'exam_code': 'TCALU',
            'start_date': self.today, 'end_date': self.today + timedelta(days=10), 'exam_type': exam_type.id,
            'state': 'schedule'})
        exam = self.env['op.exam'].create({
            'session_id': session.id, 'subject_id': self.maths.id, 'exam_code': 'TCAL-EX', 'name': 'Tcal Paper',
            'start_time': _utc(self.today + timedelta(days=5), 10), 'end_time': _utc(self.today + timedelta(days=5), 12),
            'total_marks': 50, 'min_marks': 20})
        hw_type = self.env['grading.assignment.type'].create({'name': 'Tcal HW', 'code': 'TCAL-HW'})
        assignment = self.env['op.assignment'].create({
            'name': 'Tcal Fractions', 'description': 'x', 'course_id': self.course.id, 'batch_id': self.batch.id,
            'subject_id': self.maths.id, 'assignment_type': hw_type.id, 'faculty_id': self.faculty.id,
            'issued_date': fields.Datetime.now() - timedelta(days=2), 'submission_date': _utc(in_three, 17),
            'marks': 10, 'allocation_ids': [(6, 0, self.student.ids)]})
        assignment.act_publish()
        self.env['op.assignment.sub.line'].create({
            'assignment_id': assignment.id, 'student_id': self.student.id, 'description': 'Done', 'state': 'submit'})
        for audience in ('all_teachers', 'all_students'):
            self.env['event.event'].create({
                'name': 'Tcal %s meet' % audience, 'date_begin': _utc(self.today, 15),
                'date_end': _utc(self.today, 16), 'target_audience': audience})
        announcement = self.env['bxi.announcement'].create({
            'title': 'Exam Schedule Update', 'body': 'Mid-terms moved.', 'priority': 'high',
            'target_audience': 'all_teachers', 'channel_email': False})
        announcement.action_publish()
        self._period(self.today - timedelta(days=1), 9)  # past, nobody marked

        data = self._ok(self._get('/api/v1/teacher/calendar?date_from=%s&date_to=%s' % (
            self.today, self.today + timedelta(days=10))))
        kinds = {(item['type'], item['id']) for item in data['items']}
        self.assertIn(('holiday', holiday.id), kinds)
        self.assertIn(('exam', exam.id), kinds)
        self.assertIn(('assignment', assignment.id), kinds)
        titles = [item['title'] for item in data['items']]
        self.assertIn('Tcal all_teachers meet', titles)
        self.assertNotIn('Tcal all_students meet', titles)
        self.assertNotIn('Tcal Class 3 Trip', titles)
        self.assertNotIn('period', {item['type'] for item in data['items']})
        self.assertEqual([item['title'] for item in data['today_items']], ['Tcal all_teachers meet'])
        self.assertEqual(data['banner']['title'], 'Exam Schedule Update')

        areas = {area['key']: area for area in data['work_areas']}
        self.assertEqual(areas['unmarked_periods']['count'], 1)
        self.assertEqual(areas['to_review']['count'], 1)
        self.assertEqual(areas['exam_soon']['text'], 'Tcal Maths exam for Tcal Class 9 Tcal 9 A in 5 days')
        self.assertEqual(areas['exam_soon']['exam_id'], exam.id)

        # Periods on request; a month view.
        self._period(self.today, 11)
        with_periods = self._ok(self._get('/api/v1/teacher/calendar?include_periods=1&date_from=%s&date_to=%s'
                                          % (self.today, self.today)))
        self.assertEqual([i['type'] for i in with_periods['items']].count('period'), 1)
        month = self._ok(self._get('/api/v1/teacher/calendar?month=%s' % self.today.strftime('%Y-%m')))
        self.assertEqual(month['month'], self.today.strftime('%Y-%m'))
        self._error(self._get('/api/v1/teacher/calendar?month=2026-13'), 400, 'invalid_month')
        self._error(self._get('/api/v1/teacher/calendar', 'tcal_coord', 'CoordPass1!'), 400, 'missing_teacher_id')
        coord = self._ok(self._get('/api/v1/teacher/calendar?teacher_id=%s' % self.faculty.id,
                                   'tcal_coord', 'CoordPass1!'))
        self.assertEqual(coord['teacher_id'], self.faculty.id)

    def test_timetable_holidays_cancelled_and_export(self):
        monday = self.today - timedelta(days=self.today.weekday())
        holiday_day = monday + timedelta(days=3)
        self._holiday(holiday_day, 'Tcal Holi')
        taught = self._period(monday + timedelta(days=1), 9)
        cancelled = self._period(monday + timedelta(days=2), 9, state='cancel')
        on_holiday = self._period(holiday_day, 9)

        data = self._ok(self._get('/api/v1/teacher/timetable?date_from=%s&date_to=%s'
                                  % (monday, monday + timedelta(days=5))))
        self.assertEqual([p['id'] for p in data['periods']], [taught.id, on_holiday.id])
        self.assertEqual([p['on_holiday'] for p in data['periods']], [False, True])
        self.assertEqual([p['id'] for p in data['cancelled_periods']], cancelled.ids)
        days = {d['date']: d for d in data['days']}
        self.assertEqual(len(days), 6)
        self.assertTrue(days[str(holiday_day)]['is_holiday'])
        self.assertEqual(days[str(holiday_day)]['holiday'], 'Tcal Holi')
        self.assertEqual(days[str(monday + timedelta(days=1))]['periods'], 1)
        self._error(self._get('/api/v1/teacher/timetable?date_from=%s&date_to=%s'
                              % (monday, monday - timedelta(days=1))), 400, 'invalid_date')

        ics = self._get('/api/v1/teacher/timetable/export?format=ics&date_from=%s&date_to=%s'
                        % (monday, monday + timedelta(days=6)))
        self.assertEqual(ics.status_code, 200, ics.text)
        self.assertTrue(ics.headers['Content-Type'].startswith('text/calendar'))
        body = ics.text
        self.assertIn('BEGIN:VCALENDAR', body)
        self.assertEqual(body.count('BEGIN:VEVENT'), 3)  # two periods and the holiday
        self.assertIn('UID:period-%s@orbix' % taught.id, body)
        self.assertNotIn('UID:period-%s@orbix' % cancelled.id, body)
        self.assertIn('SUMMARY:Holiday: Tcal Holi', body)

        with patch.object(type(self.env['ir.actions.report']), '_render_qweb_pdf',
                          return_value=(b'%PDF-1.4 tt', 'pdf')) as render:
            pdf = self._get('/api/v1/teacher/timetable/export?date_from=%s' % monday)
        self.assertEqual(pdf.status_code, 200, pdf.text)
        self.assertTrue(pdf.content.startswith(b'%PDF'))
        report = render.call_args.kwargs['data']['report']
        self.assertEqual(len(report['days']), 7)
        self.assertEqual(report['days'][3]['holiday'], 'Tcal Holi')
        self.assertEqual(len(report['days'][1]['periods']), 1)

        self._error(self._get('/api/v1/teacher/timetable/export?format=xls'), 400, 'invalid_format')
        self._error(self._get('/api/v1/teacher/timetable/export?date_from=2026-01-01&date_to=2026-06-01'), 400,
                    'invalid_date')

    def test_timetable_pdf_renders(self):
        """The real template renders (wkhtmltopdf may be missing: then the
        HTML still has to build)."""
        report = self.env['ir.actions.report']._get_report_from_name('bxi_teacher_workspace.report_teacher_timetable')
        self.assertTrue(report)
        html = self.env['ir.qweb']._render('bxi_teacher_workspace.report_teacher_timetable', {
            'docs': self.faculty, 'report': {
                'teacher': 'Tcal', 'date_from': '2026-12-07', 'date_to': '2026-12-08', 'generated_on': '2026-12-09',
                'days': [{'date': '2026-12-07', 'weekday': 'Monday', 'holiday': None, 'periods': [
                    {'time': '09:00 - 09:45', 'subject': 'Maths', 'section': '9 A', 'room': 'R1'}]},
                    {'date': '2026-12-08', 'weekday': 'Tuesday', 'holiday': 'Holi', 'periods': []}]}})
        self.assertIn('09:00 - 09:45', str(html))
        self.assertIn('Holiday: Holi', str(html))
