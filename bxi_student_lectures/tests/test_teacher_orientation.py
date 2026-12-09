# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""The teacher's Orientation Schedule: programs by class and year, one
program with the students' progress, the PDF, files, Notify Students &
Parents, and orientation days on the teacher's calendar."""
from unittest.mock import patch

from odoo.tests import tagged

from .test_student_lectures import LecturesCase

URL = '/api/v1/teacher/orientation'


@tagged('post_install', '-at_install')
class TestTeacherOrientation(LecturesCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.section.class_teacher_id = cls.teacher
        cls.program = cls._channel('orientation', name='New Academic Year', bxi_venue='Main Hall',
                                   bxi_badge_text='New Academic Year',
                                   bxi_class_ids=[(6, 0, cls.course.ids)])
        Day = cls.env['bxi.orientation.day']
        Session = cls.env['bxi.orientation.session']
        cls.day1 = Day.create({'channel_id': cls.program.id, 'date': '2026-06-10', 'name': 'School Introduction'})
        Session.create({'day_id': cls.day1.id, 'start_time': 9, 'duration': 0.5, 'name': 'Welcome'})
        day2 = Day.create({'channel_id': cls.program.id, 'date': '2026-06-11', 'name': 'Academic Orientation'})
        Session.create({'day_id': day2.id, 'start_time': 9, 'duration': 0.5, 'name': 'Curriculum Overview'})
        cls.tour = cls._lesson(cls.program, 'Campus Tour', 15)
        cls.rules = cls._lesson(cls.program, 'Rules', 5)
        cls.school_wide = cls._channel('orientation', name='School Wide Welcome')
        cls.other_class = cls._channel('orientation', name='Class 8 Only', bxi_class_ids=[(6, 0, cls.other_course.ids)])

    def _teacher(self, url):
        return self._get(url, login='le_teacher')

    def test_programs_and_filters(self):
        data = self._data(self._teacher(URL))
        titles = [p['title'] for p in data['programs']]
        self.assertIn('New Academic Year', titles)
        self.assertIn('School Wide Welcome', titles)
        self.assertNotIn('Class 8 Only', titles)
        self.assertEqual([c['id'] for c in data['classes']], self.course.ids)
        mine = next(p for p in data['programs'] if p['id'] == self.program.id)
        self.assertEqual((mine['duration_days'], mine['duration_label']), (2, '2 Days'))
        self.assertEqual((mine['start_date'], mine['end_date']), ('2026-06-10', '2026-06-11'))
        self.assertEqual(mine['orientation_type'], 'New Academic Year')
        self.assertEqual([d['title'] for d in mine['schedule']], ['School Introduction', 'Academic Orientation'])

        filtered = self._data(self._teacher('%s?class_id=%s' % (URL, self.course.id)))
        self.assertIn(self.program.id, [p['id'] for p in filtered['programs']])
        self._error(self._teacher('%s?class_id=%s' % (URL, self.other_course.id)), 403, 'forbidden')
        year = self.env['op.academic.year'].create({'name': 'Tor 2025-26', 'start_date': '2025-04-01',
                                                    'end_date': '2026-03-31'})
        in_year = self._data(self._teacher('%s?academic_year_id=%s' % (URL, year.id)))
        ids = [p['id'] for p in in_year['programs']]
        self.assertNotIn(self.program.id, ids, 'June 2026 is outside 2025-26.')
        self.assertIn(self.school_wide.id, ids, 'A program without days is not tied to a year.')
        self._error(self._get(URL), 403, 'not_a_teacher')

    def test_program_students_and_files(self):
        url = '%s/%s' % (URL, self.program.id)
        self._data(self._post('/api/v1/student/orientation/modules/%s/complete' % self.tour.id))
        material = self._material(self.program, 'Campus Map', kind='map')
        data = self._data(self._teacher(url))
        self.assertEqual([s['student']['id'] for s in data['students']], self.student.ids)
        row = data['students'][0]
        self.assertEqual(row['progress'], {'completed': 1, 'total': 2, 'percent': 50})
        self.assertEqual(row['status'], 'in_progress')
        self.assertEqual(data['student_counts'], {'completed': 0, 'in_progress': 1, 'not_started': 0, 'total': 1})
        self.assertEqual([m['title'] for m in data['modules']], ['Campus Tour', 'Rules'])
        self.assertEqual(data['resources'][0]['url'], '%s/files/%s' % (url, material.id))
        resp = self._teacher(data['resources'][0]['url'])
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.content.startswith(b'%PDF'))

        self.assertEqual(self._data(self._teacher(url + '?status=completed'))['students'], [])
        self.assertEqual(self._data(self._teacher(url + '?q=riya'))['students'][0]['student']['id'],
                         self.student.id)
        self._error(self._teacher(url + '?status=late'), 400, 'invalid_status')
        self._error(self._teacher(url + '?section_id=%s' % self.other_section.id), 403, 'forbidden')
        self._error(self._teacher('%s/%s' % (URL, self.other_class.id)), 404, 'not_found')

        # The office sees every program and its whole audience.
        office = self._data(self._get('%s/%s' % (URL, self.other_class.id), login='le_office'))
        self.assertEqual([s['student']['id'] for s in office['students']], self.other.ids)

    def test_schedule_pdf(self):
        with patch.object(type(self.env['ir.actions.report']), '_render_qweb_pdf',
                          return_value=(b'%PDF-1.4 o', 'pdf')) as render:
            resp = self._teacher('%s/%s/schedule/pdf' % (URL, self.program.id))
        self.assertEqual(resp.status_code, 200, resp.text[:300])
        report = render.call_args.kwargs['data']['report']
        self.assertEqual(report['program']['badge'], 'New Academic Year')
        self.assertEqual(len(report['schedule']), 2)
        self._error(self._teacher('%s/%s/schedule/pdf' % (URL, self.school_wide.id)), 404, 'no_schedule')

    def test_notify_once_a_day(self):
        url = '%s/%s/notify' % (URL, self.program.id)
        self._error(self._post(url, {'audience': 'teachers'}, login='le_teacher'), 400, 'invalid_audience')
        data = self._data(self._post(url, {'audience': 'both'}, login='le_teacher'))
        self.assertEqual((data['students_notified'], data['parents_notified']), (1, 1))
        notices = self.env['bxi.notification'].search([('res_model', '=', 'slide.channel'),
                                                       ('res_id', '=', self.program.id)])
        self.assertEqual(set(notices.user_id.ids), {self.student_user.id, self.parent_user.id})
        self.assertIn('2026', notices[0].body)
        self._error(self._post(url, {'audience': 'students'}, login='le_teacher'), 429, 'already_notified')
        log = self.env['bxi.orientation.notice'].search([('channel_id', '=', self.program.id)])
        self.assertEqual((len(log), log.audience), (1, 'both'))

    def test_orientation_days_on_teacher_calendar(self):
        data = self._data(self._teacher('/api/v1/teacher/calendar?date_from=2026-06-01&date_to=2026-06-30'))
        days = [item for item in data['items'] if item['type'] == 'orientation']
        self.assertEqual([d['id'] for d in days], [self.day1.id, self.day1.id + 1])
        self.assertTrue(days[0]['title'].startswith('Orientation Day 1: School Introduction'))
