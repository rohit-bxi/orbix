# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
import base64
import io
import zipfile
from datetime import timedelta
from unittest.mock import patch

from PIL import Image
from psycopg2 import IntegrityError

from odoo import fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import tagged
from odoo.tools import mute_logger

from odoo.addons.bxi_api_support.controllers import file_links
from odoo.addons.bxi_api_support.tests.common import ApiSupportHttpCase
from odoo.addons.mail.tests.common import mail_new_test_user

from ..controllers import lectures

PASSWORD = 'LecPass1!'
YOUTUBE = 'https://www.youtube.com/watch?v=abcdefghijk'


class LecturesCase(ApiSupportHttpCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()

        def user(login, groups='base.group_portal'):
            return mail_new_test_user(cls.env, login=login, password=PASSWORD, groups=groups)

        cls.student_user = user('le_student')
        cls.parent_user = user('le_parent')
        cls.other_user = user('le_other')
        cls.teacher_user = user('le_teacher', 'base.group_user,openeducat_core.group_op_faculty')
        cls.office_user = user('le_office', 'base.group_user,openeducat_core.group_op_back_office_admin')
        cls.course, cls.section = cls._create_class('LE9')
        cls.other_course, cls.other_section = cls._create_class('LE8')
        cls.student = cls._create_student('LE-001', first_name='Riya', user=cls.student_user)
        cls._enroll(cls.student, cls.course, cls.section)
        cls.other = cls._create_student('LE-002', first_name='Other', user=cls.other_user)
        cls._enroll(cls.other, cls.other_course, cls.other_section)
        cls.parent = cls._create_parent(cls.parent_user, cls.student)
        cls.teacher = cls._create_faculty(cls.teacher_user, first_name='Class')
        cls.env['slide.channel'].search([('bxi_kind', '!=', 'course')]).is_published = False
        cls.now = fields.Datetime.now()
        cls.today = fields.Date.today()

    @classmethod
    def _channel(cls, kind='lecture', **vals):
        base = {'name': 'DSA', 'bxi_kind': kind, 'is_published': True, 'channel_type': 'training'}
        if kind == 'lecture':
            base['bxi_class_ids'] = [(6, 0, cls.course.ids)]
        return cls.env['slide.channel'].create(dict(base, **vals))

    @classmethod
    def _lesson(cls, channel, name='Arrays', minutes=10, **vals):
        return cls.env['slide.slide'].create(dict({
            'name': name, 'channel_id': channel.id, 'slide_category': 'video', 'is_published': True,
            'completion_time': minutes / 60, 'bxi_video_url': YOUTUBE,
            'sequence': len(channel.slide_ids) + 1}, **vals))

    def _material(self, channel, name='Slides', content=b'%PDF-1.4 x', **vals):
        base = {'name': name, 'channel_id': channel.id, 'kind': 'slides'}
        if content:
            base.update(file=base64.b64encode(content), file_name='s.pdf')
        return self.env['bxi.learning.material'].create(dict(base, **vals))

    def _get(self, url, login='le_student'):
        return self.url_open(url, headers=self._headers(login, PASSWORD))

    def _post(self, url, body=None, login='le_student'):
        return self.url_open(url, headers=self._headers(login, PASSWORD), json=body or {}, method='POST')

    def _data(self, resp, status=200):
        self.assertEqual(resp.status_code, status, resp.text[:500])
        return resp.json()['data']

    def _error(self, resp, status, code):
        self.assertEqual(resp.status_code, status, resp.text[:500])
        self.assertEqual(resp.json()['error']['code'], code)

    def _progress(self, lesson, student=None):
        return self.env['bxi.learning.progress'].search([
            ('slide_id', '=', lesson.id), ('student_id', '=', (student or self.student).id)])

    def _past(self, lesson, seconds):
        """Make the last report (or the opening) `seconds` ago."""
        self._progress(lesson).write({
            'opened_at': fields.Datetime.now() - timedelta(seconds=seconds),
            'last_report_at': fields.Datetime.now() - timedelta(seconds=seconds)})


@tagged('post_install', '-at_install')
class TestOrientation(LecturesCase):
    URL = '/api/v1/student/orientation'

    def test_none(self):
        data = self._data(self._get(self.URL))
        self.assertIsNone(data['program'])
        self.assertEqual((data['modules'], data['progress']['completion']), ([], 0))

    def test_program(self):
        program = self._channel('orientation', name='Welcome to ORBIX!', description_short='<p>Your program</p>')
        tour = self._lesson(program, 'Campus Tour', 15, bxi_icon='campus', description='<p>Take a tour</p>',
                            bxi_learning_objectives='- Buildings\n\nServices')
        rest = [self._lesson(program, 'M%s' % i) for i in range(3)]
        self._lesson(program, 'Draft', is_published=False)
        self._material(program, 'Campus Map PDF', kind='map')
        data = self._data(self._get(self.URL))
        self.assertEqual({k: data['program'][k] for k in ('id', 'title', 'subtitle', 'badge', 'schedule_pdf_url')},
                         {'id': program.id, 'title': 'Welcome to ORBIX!', 'subtitle': 'Your program',
                          'badge': 'Welcome to Onboard', 'schedule_pdf_url': None})
        self.assertEqual(data['progress'], {'completed': 0, 'total': 4, 'completion': 0, 'time_spent_minutes': 0,
                                            'time_spent_hours': 0})
        self.assertEqual([m['title'] for m in data['modules']], ['Campus Tour', 'M0', 'M1', 'M2'])
        self.assertEqual((data['modules'][0]['minutes'], data['modules'][0]['icon']), (15, 'campus'))
        self.assertEqual([(q['key'], q['label']) for q in data['quick_links']],
                         [('campus_map', 'Campus Map PDF'), ('faqs', 'FAQs'), ('contact', 'Contact Support')])
        self.assertTrue(data['quick_links'][0]['url'])
        self.assertEqual(data['resources'][0]['format'], 'PDF')

        url = '%s/modules/%s' % (self.URL, tour.id)
        detail = self._data(self._get(url))
        self.assertEqual(detail['learning_objectives'], ['Buildings', 'Services'])
        self.assertEqual((detail['description'], detail['views'], detail['status']['key']),
                         ('Take a tour', 1, 'not_started'))
        self.assertEqual(detail['video']['embed_url'], 'https://www.youtube.com/embed/abcdefghijk')
        self.assertEqual((detail['previous'], detail['next']['id']), (None, rest[0].id))
        self.assertEqual(self._data(self._get(url))['views'], 1, 'One view for a student.')

        done = self._data(self._post(url + '/complete'))
        self.assertEqual((done['status']['key'], done['percent']), ('completed', 100))
        self.assertEqual((done['course_progress']['completed'], done['course_progress']['completion']), (1, 25))
        first = self._progress(tour).completed_at
        self._data(self._post(url + '/complete'))
        self.assertEqual(self._progress(tour).completed_at, first)
        self.assertFalse(self._data(self._get(url))['can_complete'])

    def test_class_program_before_the_schools(self):
        school = self._channel('orientation', name='School', sequence=1)
        mine = self._channel('orientation', name='Mine', sequence=9, bxi_class_ids=[(6, 0, self.course.ids)])
        self.assertEqual(self._data(self._get(self.URL))['program']['id'], mine.id)
        self.assertEqual(self._data(self._get(self.URL, 'le_other'))['program']['id'], school.id)
        lesson = self._lesson(mine)
        self._error(self._get('%s/modules/%s' % (self.URL, lesson.id), 'le_other'), 404, 'not_found')
        self._error(self._post('%s/modules/%s/complete' % (self.URL, lesson.id), login='le_other'), 404, 'not_found')

    def test_other_school(self):
        company = self.env['res.company'].create({'name': 'LE other school'})
        self._channel('orientation', bxi_company_id=company.id)
        self.assertIsNone(self._data(self._get(self.URL))['program'])

    def test_watching(self):
        lesson = self._lesson(self._channel('orientation'), minutes=10)
        url = '%s/modules/%s/progress' % (self.URL, lesson.id)
        self._data(self._post(url, {'position_seconds': 590, 'watched_seconds': 590}))
        # Only the second or two the request took counts (at double speed).
        self.assertLessEqual(self._progress(lesson).watched_seconds, 4, 'No time has passed.')
        self._past(lesson, 60)
        data = self._data(self._post(url, {'position_seconds': 120, 'watched_seconds': 600}))
        self.assertIn(self._progress(lesson).watched_seconds, range(118, 125), 'Double speed at most.')
        self.assertEqual((data['status']['key'], data['position_seconds']), ('in_progress', 120))
        self._past(lesson, 100000)
        self._data(self._post(url, {'position_seconds': 100, 'watched_seconds': 86400}))
        progress = self._progress(lesson)
        self.assertLessEqual(progress.watched_seconds, 725, 'One report adds ten minutes at most.')
        self.assertTrue(progress.completed, 'Everything seen, and the end reached.')

    def test_jumping_to_the_end_is_not_watching(self):
        lesson = self._lesson(self._channel('orientation'), minutes=10)
        url = '%s/modules/%s/progress' % (self.URL, lesson.id)
        data = self._data(self._post(url, {'position_seconds': 9999, 'watched_seconds': 0}))
        self.assertEqual((data['percent'], data['position_seconds'], data['status']['key']), (0, 600, 'not_started'))
        self._past(lesson, 300)
        data = self._data(self._post(url, {'position_seconds': 600, 'watched_seconds': 300}))
        self.assertEqual((round(data['percent']), data['course_progress']['time_spent_minutes']), (50, 5))

    def test_no_duration(self):
        lesson = self._lesson(self._channel('orientation'), minutes=0)
        url = '%s/modules/%s' % (self.URL, lesson.id)
        self.assertEqual(self._data(self._post(url + '/progress', {'position_seconds': 5}))['percent'], 0)
        self.assertEqual(self._data(self._post(url + '/complete'))['percent'], 100)

    def test_bad_values(self):
        lesson = self._lesson(self._channel('orientation'))
        url = '%s/modules/%s/progress' % (self.URL, lesson.id)
        for bad in (None, 'x', -1, True, 10 ** 9, [1]):
            self._error(self._post(url, {'position_seconds': bad}), 400, 'invalid_position_seconds')
            if bad is not None:
                self._error(self._post(url, {'position_seconds': 1, 'watched_seconds': bad}), 400,
                            'invalid_watched_seconds')
        self._error(self._post(url, {}), 400, 'invalid_position_seconds')

    def test_parent_looks_only(self):
        lesson = self._lesson(self._channel('orientation'))
        url = '%s/modules/%s' % (self.URL, lesson.id)
        self.assertEqual(self._data(self._get(self.URL, 'le_parent'))['student']['id'], self.student.id)
        detail = self._data(self._get(url, 'le_parent'))
        self.assertEqual((detail['views'], detail['can_complete']), (0, False))
        for action, body in (('/complete', {}), ('/progress', {'position_seconds': 1})):
            self._error(self._post(url + action, body, 'le_parent'), 403, 'students_only')
        self.assertFalse(self._progress(lesson))

    def test_staff(self):
        self._channel('orientation')
        self._error(self._get(self.URL, 'le_office'), 400, 'missing_student_id')
        self._data(self._get('%s?student_id=%s' % (self.URL, self.student.id), 'le_office'))
        self._error(self._get('%s?student_id=%s' % (self.URL, self.student.id), 'le_other'), 403, 'forbidden')
        self.assertEqual(self.url_open(self.URL).status_code, 401)


@tagged('post_install', '-at_install')
class TestOrientationEvent(LecturesCase):
    URL = '/api/v1/student/orientation'

    def _event(self, **vals):
        program = self._channel('orientation', name='New Student Orientation', bxi_venue='Main Campus', **vals)
        Day = self.env['bxi.orientation.day']
        day1 = Day.create({'channel_id': program.id, 'date': '2026-08-15', 'name': 'Welcome & Introduction'})
        day2 = Day.create({'channel_id': program.id, 'date': '2026-08-16', 'name': 'Academics'})
        Session = self.env['bxi.orientation.session']
        lunch = Session.create({'day_id': day1.id, 'start_time': 12, 'duration': 1, 'name': 'Welcome Lunch',
                                'venue': 'Cafeteria', 'mandatory': False})
        check_in = Session.create({'day_id': day1.id, 'start_time': 9, 'duration': 1, 'name': 'Registration',
                                   'description': 'Collect your kit', 'venue': 'Main Auditorium'})
        Session.create({'day_id': day2.id, 'start_time': 10.5, 'duration': 1.5, 'name': 'Programs Overview'})
        Item = self.env['bxi.orientation.item']
        Item.create({'channel_id': program.id, 'kind': 'recommended', 'name': 'Water bottle'})
        Item.create({'channel_id': program.id, 'kind': 'required', 'name': 'Admission letter & ID proof'})
        return program, day1, day2, check_in, lunch

    def test_event(self):
        program, day1, day2, check_in, lunch = self._event(bxi_expected_students=104)
        self.env['bxi.orientation.contact'].create({'channel_id': program.id, 'name': 'Campus Security',
                                                    'phone': '+91 98765 43210', 'note': '24/7 Emergency Line'})
        data = self._data(self._get(self.URL))
        info = data['program']
        self.assertEqual((info['venue'], info['start_date'], info['end_date'], info['date_label']),
                         ('Main Campus', '2026-08-15', '2026-08-16', 'August 15-16, 2026'))
        self.assertEqual((info['new_students'], info['new_students_label']), (104, '100+ New Students'))
        self.assertEqual(info['schedule_pdf_url'], '%s/schedule/pdf?student_id=%s' % (self.URL, self.student.id))
        first, second = data['schedule']
        self.assertEqual((first['day'], first['title'], first['date_label']),
                         (1, 'Welcome & Introduction', 'Saturday, August 15, 2026'))
        self.assertEqual([s['title'] for s in first['sessions']], ['Registration', 'Welcome Lunch'], 'By time.')
        row = first['sessions'][0]
        self.assertEqual({k: row[k] for k in ('position', 'start_time', 'start_label', 'end_label', 'duration_minutes',
                                              'duration_label', 'venue', 'mandatory', 'requirement_label')},
                         {'position': 1, 'start_time': '09:00', 'start_label': '9:00 AM', 'end_label': '10:00 AM',
                          'duration_minutes': 60, 'duration_label': '1 hour', 'venue': 'Main Auditorium',
                          'mandatory': True, 'requirement_label': 'Mandatory'})
        self.assertEqual(first['sessions'][1]['requirement_label'], 'Optional')
        later = second['sessions'][0]
        self.assertEqual((later['start_label'], later['duration_label'], later['end_time']),
                         ('10:30 AM', '1.5 hours', '12:00'))
        # The school is on India time unless set otherwise: 9:00 IST is 03:30 UTC.
        tz = self.env.company.resource_calendar_id.tz
        if tz == 'Asia/Kolkata':
            self.assertEqual(row['starts_at'], '2026-08-15 03:30:00')
        self.assertEqual(data['what_to_bring'], {
            'required': [{'id': program.bxi_orientation_item_ids.filtered(lambda i: i.kind == 'required').id,
                          'name': 'Admission letter & ID proof'}],
            'recommended': [{'id': program.bxi_orientation_item_ids.filtered(lambda i: i.kind == 'recommended').id,
                             'name': 'Water bottle'}]})
        self.assertEqual([(c['name'], c['note'], c['email']) for c in data['contacts']],
                         [('Campus Security', '24/7 Emergency Line', None)])
        self.assertIn('academic_year', data['student'])

    def test_labels(self):
        from ..controllers.orientation import date_range_label, students_label
        from ..models.orientation_event import duration_label, hours_label
        day = fields.Date.to_date
        self.assertEqual(date_range_label(day('2026-08-30'), day('2026-09-01')), 'August 30 - September 1, 2026')
        self.assertEqual(date_range_label(day('2026-12-31'), day('2027-01-02')),
                         'December 31, 2026 - January 2, 2027')
        self.assertEqual(date_range_label(day('2026-08-15'), day('2026-08-15')), 'August 15, 2026')
        self.assertEqual((students_label(7), students_label(1), students_label(0)),
                         ('7 New Students', '1 New Student', None))
        self.assertEqual((duration_label(0.75), duration_label(2), duration_label(1.25)),
                         ('45 minutes', '2 hours', '1.25 hours'))
        self.assertEqual((hours_label(0), hours_label(12.5), hours_label(16.5)), ('12:00 AM', '12:30 PM', '4:30 PM'))

    def test_counted_students_and_contact_fallback(self):
        program = self._channel('orientation', bxi_class_ids=[(6, 0, self.course.ids)])
        self.env.company.write({'email': 'office@school.example', 'phone': '+91 11111 22222'})
        if 'bxi_support_email' in self.env.company._fields:
            self.env.company.write({'bxi_support_email': 'help@school.example', 'bxi_support_phone': False})
        data = self._data(self._get(self.URL))
        self.assertEqual((data['program']['new_students'], data['program']['new_students_label']),
                         (1, '1 New Student'), 'The one student of the class.')
        self.assertEqual(data['schedule'], [])
        contact = data['contacts'][0]
        self.assertEqual((contact['name'], contact['id']), ('Help & Support', None))
        self.assertIn(contact['email'], ('help@school.example', 'office@school.example'))
        self.assertEqual(contact['phone'], '+91 11111 22222')
        self.assertEqual(program.bxi_start_date, False)

    def test_pdf_and_calendar_file(self):
        self._error(self._get(self.URL + '/schedule/pdf'), 404, 'no_schedule')
        self._error(self._get(self.URL + '/schedule/ics'), 404, 'no_schedule')
        program, day1, day2, check_in, lunch = self._event(bxi_class_ids=[(6, 0, self.course.ids)])
        resp = self._get(self.URL + '/schedule/pdf')
        self.assertEqual(resp.status_code, 200, resp.text[:300])
        self.assertEqual(resp.headers['Content-Type'], 'application/pdf')
        self.assertIn('Orientation%20Schedule', resp.headers['Content-Disposition'])
        # Tests render the report as HTML instead of a PDF.
        self.assertIn(b'Registration', resp.content)
        resp = self._get('%s/schedule/ics?student_id=%s' % (self.URL, self.student.id), 'le_parent')
        self.assertEqual(resp.status_code, 200, resp.text[:300])
        text = resp.content.decode()
        self.assertEqual(text.count('BEGIN:VEVENT'), 3)
        self.assertIn('SUMMARY:Registration', text)
        self.assertIn('LOCATION:Main Auditorium', text)
        self.assertIn('LOCATION:Main Campus', text, "A session without a venue uses the program's.")
        self._error(self._get(self.URL + '/schedule/pdf', 'le_other'), 404, 'no_schedule')

    def test_smart_calendar(self):
        program, day1, day2, check_in, lunch = self._event(bxi_class_ids=[(6, 0, self.course.ids)])
        self.env['bxi.orientation.day'].create({'channel_id': program.id, 'date': '2026-08-17', 'name': 'Wrap-up'})
        data = self._data(self._get('/api/v1/calendar?date_from=2026-08-14&date_to=2026-08-17'))
        days = [i for i in data['items'] if i['type'] == 'orientation']
        self.assertEqual([(d['title'], d['all_day'], d['sessions']) for d in days], [
            ('Orientation Day 1: Welcome & Introduction', False, 2), ('Orientation Day 2: Academics', False, 1),
            ('Orientation Day 3: Wrap-up', True, 0)])
        self.assertEqual((days[0]['color'], days[0]['program_id'], days[0]['date']), ('indigo', program.id, '2026-08-15'))
        self.assertEqual(days[0]['end'][:10], '2026-08-15')
        other = self._data(self._get('/api/v1/calendar?date_from=2026-08-14&date_to=2026-08-17', 'le_other'))
        self.assertFalse([i for i in other['items'] if i['type'] == 'orientation'], 'Not their class.')

    def test_checks(self):
        program, day1, day2, check_in, lunch = self._event()
        Session = self.env['bxi.orientation.session']
        for bad in ({'start_time': 24}, {'duration': 0}, {'start_time': 23, 'duration': 2}):
            with self.assertRaises(ValidationError), self.cr.savepoint():
                Session.create(dict({'day_id': day1.id, 'start_time': 9, 'duration': 1, 'name': 'X'}, **bad))
        with self.assertRaises(ValidationError), self.cr.savepoint():
            self.env['bxi.orientation.contact'].create({'channel_id': program.id, 'name': 'Nobody'})
        with self.assertRaises(ValidationError), self.cr.savepoint():
            self.env['bxi.orientation.contact'].create({'channel_id': program.id, 'name': 'X', 'email': 'not-mail'})
        with mute_logger('odoo.sql_db'), self.assertRaises(IntegrityError), self.cr.savepoint():
            self.env['bxi.orientation.day'].create({'channel_id': program.id, 'date': '2026-08-15', 'name': 'Again'})
            self.env.flush_all()
        copy = program.copy()
        self.assertEqual(len(copy.bxi_orientation_day_ids.session_ids), 3, 'A copy keeps the schedule.')

    def test_students_cannot_edit(self):
        program = self._event()[0]
        with self.assertRaises(AccessError):
            self.env['bxi.orientation.item'].with_user(self.student_user).create(
                {'channel_id': program.id, 'name': 'X'})


@tagged('post_install', '-at_install')
class TestClassroomLectures(LecturesCase):
    URL = '/api/v1/student/lectures'

    def _url(self, lesson, action=''):
        return '%s/%s%s' % (self.URL, lesson.id, action)

    def test_courses(self):
        subject = self.env['op.subject'].create({'name': 'LE CS', 'code': 'LECS', 'type': 'theory'})
        dsa = self._channel(bxi_subject_id=subject.id, bxi_teacher_id=self.teacher.id)
        one, two = self._lesson(dsa, 'One'), self._lesson(dsa, 'Two')
        self._channel(name='Draft', is_published=False)
        self._channel('course', name='Plain eLearning')
        self._channel(name='Other class', bxi_class_ids=[(6, 0, self.other_course.ids)])
        self._data(self._post(self._url(one, '/complete')))
        rows = self._data(self._get(self.URL + '/courses'))['courses']
        self.assertEqual([r['id'] for r in rows], [dsa.id])
        self.assertEqual((rows[0]['progress']['completed'], rows[0]['progress']['completion'],
                          rows[0]['next_lecture']['id'], rows[0]['teacher']['id']), (1, 50, two.id, self.teacher.id))

    def test_sections(self):
        second = self.env['op.batch'].create({
            'name': 'LE9 B', 'code': 'LE9-B2', 'course_id': self.course.id,
            'start_date': '2026-04-01', 'end_date': '2027-03-31'})
        lesson = self._lesson(self._channel(bxi_section_ids=[(6, 0, second.ids)]))
        self.assertEqual(self._data(self._get(self.URL + '/courses'))['courses'], [])
        self._error(self._get(self._url(lesson)), 404, 'not_found')
        lesson.channel_id.bxi_section_ids = self.section
        self._data(self._get(self._url(lesson)))

    def test_course(self):
        dsa = self._channel()
        day = timedelta(days=1)
        self._lesson(dsa, 'Old', bxi_lecture_date=self.today - day)
        today = self._lesson(dsa, 'Today', bxi_lecture_date=self.today)
        self._material(dsa)
        url = '%s/courses/%s' % (self.URL, dsa.id)
        data = self._data(self._get(url))
        self.assertEqual([r['number'] for r in data['lectures']], [1, 2])
        self.assertEqual((len(data['materials']), data['can_download']), (1, True))
        picked = self._data(self._get('%s?date=%s' % (url, self.today)))
        self.assertEqual([(r['id'], r['number']) for r in picked['lectures']], [(today.id, 2)])
        self.assertEqual(picked['progress']['total'], 2)
        self.assertEqual(len(picked['lecture_dates']), 2)
        self._error(self._get(url + '?date=x'), 400, 'invalid_date')
        self._error(self._get(url, 'le_other'), 404, 'not_found')

    def test_live(self):
        dsa = self._channel()
        hour = timedelta(hours=1)
        lesson = self._lesson(dsa, bxi_video_url=False, bxi_live_url='https://meet.example.com/x',
                              bxi_live_start=self.now + hour, bxi_live_end=self.now + 2 * hour)
        detail = self._data(self._get(self._url(lesson)))
        self.assertEqual((detail['status']['key'], detail['live']['status'], detail['live']['join_url'],
                          detail['can_complete']), ('upcoming', 'upcoming', None, False))
        self._error(self._post(self._url(lesson, '/complete')), 400, 'not_started')
        self._error(self._post(self._url(lesson, '/progress'), {'position_seconds': 1}), 400, 'not_started')
        lesson.bxi_live_start = self.now + timedelta(minutes=10)
        self.assertTrue(self._data(self._get(self._url(lesson)))['live']['join_url'])
        lesson.bxi_live_start = self.now - hour
        detail = self._data(self._get(self._url(lesson)))
        self.assertEqual((detail['is_live'], detail['live']['status']), (True, 'live'))
        self.assertTrue(self._data(self._get(self.URL + '/courses'))['courses'][0]['is_live'])
        lesson.write({'bxi_live_start': self.now - 2 * hour, 'bxi_live_end': self.now - hour})
        detail = self._data(self._get(self._url(lesson)))
        self.assertEqual((detail['is_live'], detail['live']['status'], detail['live']['join_url']),
                         (False, 'ended', None))
        self.assertTrue(detail['can_complete'])

    def test_lecture_date_follows_the_schools_time_zone(self):
        self.env.company.resource_calendar_id.tz = 'Asia/Kolkata'
        lesson = self._lesson(self._channel(), bxi_live_url='https://x.example.com',
                              bxi_live_start='2026-12-10 20:00:00', bxi_live_end='2026-12-10 21:00:00')
        self.assertEqual(fields.Date.to_string(lesson.bxi_lecture_date), '2026-12-11')

    def test_syllabus(self):
        dsa = self._channel()
        url = '%s/courses/%s/syllabus' % (self.URL, dsa.id)
        self.env['bxi.curriculum'].search([('class_ids', 'in', self.course.ids)]).class_ids = [(3, self.course.id)]
        self._error(self._get(url), 404, 'no_syllabus')
        board = self.env['bxi.board'].create({'name': 'LE Board'})
        curriculum = self.env['bxi.curriculum'].create({
            'name': 'LE Curriculum', 'board_id': board.id, 'description': 'All', 'class_ids': [(6, 0, self.course.ids)]})
        self._error(self._get(url), 404, 'no_syllabus')
        curriculum.approval_status = 'approved'
        self.assertEqual(self._data(self._get(url))['curriculum']['id'], curriculum.id)
        self._material(dsa, 'Syllabus', kind='syllabus')
        data = self._data(self._get(url))
        self.assertEqual((data['type'], data['file']['name']), ('file', 'Syllabus'))

    def test_download(self):
        dsa = self._channel()
        url = '%s/courses/%s/download' % (self.URL, dsa.id)
        self._error(self._get(url), 404, 'no_files')
        lesson, draft = self._lesson(dsa), self._lesson(dsa, 'Draft', is_published=False)
        self._material(dsa, 'Same', b'one')
        self._material(dsa, 'Same', b'two', slide_id=lesson.id)
        self._material(dsa, '../../etc/x', b'three')
        self._material(dsa, 'Hidden', b'no', slide_id=draft.id)
        self._material(dsa, 'Link', None, link='https://example.com')
        resp = self._get(url)
        self.assertEqual((resp.status_code, resp.headers['Content-Type']), (200, 'application/zip'))
        with zipfile.ZipFile(io.BytesIO(resp.content)) as archive:
            names = archive.namelist()
            self.assertEqual(len(names), 3)
            self.assertIn('Same.pdf', names)
            self.assertIn('Same (2).pdf', names)
            self.assertFalse([n for n in names if '/' in n or n.startswith('.')])
            self.assertEqual(archive.read('Same.pdf'), b'one')
        with patch.object(lectures, 'MAX_ZIP_BYTES', 3):
            self._error(self._get(url), 413, 'too_large')
        self._error(self._get(url, 'le_other'), 404, 'not_found')

    def test_file_links(self):
        dsa = self._channel()
        lesson = self._lesson(dsa)
        pdf = self._material(dsa, slide_id=lesson.id)
        other = self._material(dsa, 'Other')
        row = self._data(self._get(self._url(lesson)))['files'][0]
        self.assertEqual((row['format'], row['size']), ('PDF', len(b'%PDF-1.4 x')))
        resp = self.url_open(row['view_url'])
        self.assertEqual((resp.status_code, resp.content[:5]), (200, b'%PDF-'))
        self.assertIn('attachment', self.url_open(row['download_url']).headers['Content-Disposition'])
        moved = row['view_url'].replace('/files/%s' % pdf.id, '/files/%s' % other.id)
        self._error(self.url_open(moved), 403, 'invalid_link')
        self._error(self.url_open(row['view_url'].replace('/files/%s' % pdf.id, '/files/999999999')), 403,
                    'invalid_link')
        with patch.object(file_links.time, 'time', return_value=file_links.time.time() + 2 * 3600):
            self._error(self.url_open(row['view_url']), 403, 'link_expired')
        lesson.is_published = False
        self._error(self.url_open(row['view_url']), 404, 'not_found')
        lesson.is_published = True
        dsa.bxi_class_ids = self.other_course
        self._error(self.url_open(row['view_url']), 404, 'not_found')

    def test_html_is_a_download(self):
        dsa = self._channel()
        self._material(dsa, 'Page', b'<html><script>alert(1)</script></html>', file_name='p.html')
        row = self._data(self._get('%s/courses/%s' % (self.URL, dsa.id)))['materials'][0]
        self.assertIn('attachment', self.url_open(row['view_url']).headers['Content-Disposition'])

    def test_image(self):
        dsa = self._channel()
        out = io.BytesIO()
        Image.new('RGB', (40, 30), 'blue').save(out, 'PNG')
        lesson = self._lesson(dsa, image_1920=base64.b64encode(out.getvalue()))
        url = self._data(self._get(self._url(lesson)))['image_url']
        resp = self.url_open(url)
        self.assertEqual((resp.status_code, resp.headers['Content-Type'].split('/')[0]), (200, 'image'))
        self._error(self.url_open(url + 'x'), 403, 'invalid_link')
        dsa.is_published = False
        self._error(self.url_open(url), 404, 'not_found')

    def test_notes_are_private(self):
        lesson = self._lesson(self._channel())
        url = self._url(lesson, '/my-notes')
        self.assertIsNone(self._data(self._get(url))['note'])
        self.assertEqual(self._data(self._post(url, {'note': ' Big O \x00'}))['note'], 'Big O')
        self._data(self._post(url, {'note': 'Second'}))
        self.assertEqual(self._data(self._get(url))['note'], 'Second')
        self.assertEqual(self.env['bxi.lecture.note'].search_count([('slide_id', '=', lesson.id)]), 1)
        for login in ('le_parent', 'le_office'):
            query = '?student_id=%s' % self.student.id
            self._error(self._get(url + query, login), 403, 'students_only')
            self._error(self._post(url, {'note': 'x', 'student_id': self.student.id}, login), 403, 'students_only')
        note = self.env['bxi.lecture.note'].search([('slide_id', '=', lesson.id)])
        for user in (self.office_user, self.teacher_user, self.env.ref('base.user_admin')):
            with self.assertRaises(AccessError):
                note.with_user(user).read(['note'])
        self._error(self._post(url, {'note': 5}), 400, 'invalid_note')
        self._error(self._post(url, {'note': 'x' * 20001}), 400, 'note_too_long')
        self.assertIsNone(self._data(self._post(url, {'note': ''}))['note'])
        self.assertFalse(note.exists())

    def test_question(self):
        lesson = self._lesson(self._channel(bxi_teacher_id=self.teacher.id))
        url = self._url(lesson, '/questions')
        data = self._data(self._post(url, {'question': 'Why Big O?'}), 201)
        self.assertEqual((data['teacher']['id'], data['lecture']['id'], data['state']),
                         (self.teacher.id, lesson.id, 'open'))
        self.assertEqual(self.env['bxi.student.doubt'].browse(data['id']).bxi_slide_id, lesson)
        self.assertEqual(len(self.env['bxi.notification'].search([
            ('user_id', '=', self.teacher_user.id), ('category', '=', 'doubt')])), 1)
        self.assertIn(data['id'], [d['id'] for d in self._data(self._get('/api/v1/doubts'))['doubts']])
        self._error(self._post(url, {'question': 'x'}, 'le_parent'), 403, 'students_only')
        for bad in (None, '', '  ', 5):
            self._error(self._post(url, {'question': bad}), 400, 'missing_question')
        self._error(self._post(url, {'question': 'x' * 4001}), 400, 'question_too_long')

    def test_share(self):
        lesson = self._lesson(self._channel())
        url = self._data(self._post(self._url(lesson, '/share')))['url']
        self.assertEqual(self.url_open(url).status_code, 401)
        self._error(self._get(url.replace(self.base_url(), ''), 'le_other'), 404, 'not_found')
        self._data(self._get(url.replace(self.base_url(), '')))
        self.env['ir.config_parameter'].set_param(lectures.SHARE_PARAM, 'https://portal.example.com/')
        self.assertEqual(self._data(self._post(self._url(lesson, '/share'), login='le_parent'))['url'],
                         'https://portal.example.com/lectures/%s' % lesson.id)

    def test_kinds_do_not_mix(self):
        module = self._lesson(self._channel('orientation'))
        lecture = self._lesson(self._channel())
        self._error(self._get(self._url(module)), 404, 'not_found')
        self._error(self._get('/api/v1/student/orientation/modules/%s' % lecture.id), 404, 'not_found')

    def test_video_links(self):
        dsa = self._channel()
        for link, provider, video_id in (
                ('https://youtu.be/abcdefghijk?t=3', 'youtube', 'abcdefghijk'),
                ('https://www.youtube.com/watch?list=x&v=abcdefghijk', 'youtube', 'abcdefghijk'),
                ('https://vimeo.com/123456', 'vimeo', '123456'), ('https://example.com/a.mp4', 'link', None)):
            lesson = self._lesson(dsa, bxi_video_url=link)
            video = self._data(self._get(self._url(lesson)))['video']
            self.assertEqual((video['provider'], video['video_id']), (provider, video_id), link)

    # -- staff ------------------------------------------------------------------------

    def test_never_open_on_the_website(self):
        dsa = self._channel(visibility='public', enroll='public')
        self.assertEqual((dsa.visibility, dsa.enroll), ('members', 'invite'))
        dsa.write({'visibility': 'public', 'enroll': 'public'})
        self.assertEqual((dsa.visibility, dsa.enroll), ('members', 'invite'))
        plain = self._channel('course', visibility='public', enroll='public')
        self.assertEqual(plain.visibility, 'public')
        plain.write({'bxi_kind': 'lecture', 'bxi_class_ids': [(6, 0, self.course.ids)]})
        self.assertEqual(plain.visibility, 'members')
        (dsa | self._channel('course')).write({'visibility': 'connected'})
        self.assertEqual(dsa.visibility, 'members')
        lesson = self._lesson(dsa, is_preview=True)
        self.assertFalse(lesson.with_user(self.student_user).search([('id', '=', lesson.id)]))
        self._error(self._get('/api/v1/elearning/lessons/%s' % lesson.id), 404, 'not_found')

    def test_checks(self):
        with self.assertRaises(ValidationError):
            self._channel(bxi_class_ids=False)
        with self.assertRaises(ValidationError):
            self._channel(bxi_section_ids=[(6, 0, self.other_section.ids)])
        dsa = self._channel()
        for vals in ({'bxi_live_url': 'javascript:alert(1)', 'bxi_live_start': self.now,
                      'bxi_live_end': self.now + timedelta(hours=1)},
                     {'bxi_live_url': 'https://x.example.com'},
                     {'bxi_live_start': self.now, 'bxi_live_end': self.now},
                     {'bxi_video_url': 'javascript:alert(1)'}):
            with self.assertRaises(ValidationError):
                self._lesson(dsa, **vals)
        with self.assertRaises(ValidationError):
            self._material(dsa, content=None)
        with self.assertRaises(ValidationError):
            self._material(dsa, content=None, link='javascript:alert(1)')
        with self.assertRaises(ValidationError):
            self._material(dsa, link='https://example.com')
        lesson = self._lesson(dsa)
        with self.assertRaises(ValidationError):
            self._material(self._channel(name='Else'), slide_id=lesson.id)

    def test_officer_sees_own_courses(self):
        officer = mail_new_test_user(self.env, login='le_officer', password=PASSWORD,
                                     groups='base.group_user,website_slides.group_website_slides_officer')
        mine, other = self._channel(user_id=officer.id), self._channel(name='Other')
        own, theirs = self._material(mine), self._material(other)
        visible = self.env['bxi.learning.material'].with_user(officer).search([('id', 'in', (own | theirs).ids)])
        self.assertEqual(visible, own)
        lesson = self._lesson(mine)
        self._data(self._get(self._url(lesson)))
        progress = self._progress(lesson).with_user(officer)
        self.assertEqual(progress.percent, 0)
        with self.assertRaises(AccessError):
            progress.write({'completed': True})

    def test_students_have_no_model_access(self):
        for model in ('bxi.learning.material', 'bxi.learning.progress', 'bxi.lecture.note'):
            with self.assertRaises(AccessError):
                self.env[model].with_user(self.student_user).search([])


@tagged('post_install', '-at_install')
class TestTeacherLectures(LecturesCase):
    URL = '/api/v1/teacher/lectures'

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.section.class_teacher_id = cls.teacher
        cls.officer_user = mail_new_test_user(cls.env, login='le_officer', password=PASSWORD,
                                              groups='base.group_user,website_slides.group_website_slides_officer')

    def _course(self, login='le_teacher', **body):
        return self._data(self._post(self.URL + '/courses', dict({
            'title': 'DSA Lectures', 'class_ids': [self.course.id]}, **body), login), 201)

    def test_courses_and_lectures(self):
        mail_new_test_user(self.env, login='le_staff', password=PASSWORD, groups='base.group_user')
        for login in ('le_student', 'le_parent', 'le_staff'):
            self._error(self._get(self.URL + '/courses', login), 403, 'forbidden')
        listing = self._data(self._get(self.URL + '/courses', 'le_teacher'))
        self.assertEqual((listing['courses'], [c['id'] for c in listing['can_add_for_classes']]),
                         ([], self.course.ids))
        self._error(self._post(self.URL + '/courses', {'title': 'X', 'class_ids': [self.other_course.id]},
                               'le_teacher'), 403, 'not_your_class')
        self._error(self._post(self.URL + '/courses', {'title': 'X', 'class_ids': []}, 'le_teacher'), 400,
                    'invalid_class_ids')
        course = self._course(subtitle='Arrays to graphs')
        self.assertEqual((course['teacher']['id'], course['students'], course['published']),
                         (self.teacher.id, 1, True))
        channel = self.env['slide.channel'].browse(course['id'])
        self.assertEqual((channel.bxi_kind, channel.visibility, channel.publish_template_id.id),
                         ('lecture', 'members', False))
        self._error(self._get('%s/courses/%s' % (self.URL, course['id']), 'le_officer'), 404, 'not_found')

        # A draft lecture: the student does not see it yet.
        url = '%s/courses/%s/lectures' % (self.URL, course['id'])
        self._error(self._post(url, {'title': 'Arrays', 'video_url': 'ftp://x'}, 'le_teacher'), 400,
                    'validation_error')
        self._error(self._post(url, {'title': 'Arrays', 'minutes': 900}, 'le_teacher'), 400, 'invalid_minutes')
        start = fields.Datetime.now().replace(microsecond=0) + timedelta(days=1)
        self._error(self._post(url, {'title': 'Live', 'live_url': 'https://meet.example.com/x'}, 'le_teacher'), 400,
                    'validation_error')
        lecture = self._data(self._post(url, {
            'title': 'Arrays', 'video_url': YOUTUBE, 'minutes': 20, 'description': 'Basics',
            'learning_objectives': ['Index an array', ' '], 'icon': 'academic',
            'live_url': 'https://meet.example.com/x', 'live_start': fields.Datetime.to_string(start),
            'live_end': fields.Datetime.to_string(start + timedelta(hours=1))}, 'le_teacher'), 201)
        self.assertEqual((lecture['published'], lecture['minutes'], lecture['learning_objectives']),
                         (False, 20, ['Index an array']))
        self.assertEqual(lecture['live']['status'], 'upcoming')
        student_view = self._data(self._get('/api/v1/student/lectures/courses/%s' % course['id']))
        self.assertEqual(student_view['lectures'], [])

        # Publishing tells the class.
        url = '%s/%s' % (self.URL, lecture['id'])
        self.assertTrue(self._data(self._post(url + '/publish', {'published': True}, 'le_teacher'))['published'])
        told = self.env['bxi.notification'].search([('user_id', '=', self.student_user.id),
                                                    ('category', '=', 'lecture')])
        self.assertEqual(len(told), 1)
        self.assertNotIn(self.other_user, self.env['bxi.notification'].search([('category', '=', 'lecture')]).user_id)
        self.assertEqual(len(self._data(self._get('/api/v1/student/lectures/courses/%s' % course['id']))['lectures']),
                         1)
        edited = self._data(self._post(url + '/update', {'title': 'Arrays 101', 'minutes': 25}, 'le_teacher'))
        self.assertEqual((edited['title'], edited['minutes']), ('Arrays 101', 25))
        self._error(self._post(url + '/update', {}, 'le_teacher'), 400, 'nothing_to_update')
        self._error(self._post(url + '/update', {'title': 'x'}, 'le_officer'), 404, 'not_found')

        # Files, then who watched.
        material = self._data(self._post(self.URL + '/courses/%s/materials' % course['id'], {
            'name': 'Slides', 'kind': 'slides', 'lecture_id': lecture['id'],
            'attachments': [{'name': 'arrays.pdf', 'data': base64.b64encode(b'%PDF-1.4 x').decode()}]},
            'le_teacher'), 201)
        self.assertEqual((material['type'], material['lecture']['id']), ('file', lecture['id']))
        resp = self._get(material['url'], 'le_teacher')
        self.assertEqual((resp.status_code, resp.content), (200, b'%PDF-1.4 x'))
        link = self._data(self._post(self.URL + '/courses/%s/materials' % course['id'], {
            'link': 'https://example.com/reading'}, 'le_teacher'), 201)
        self.assertEqual(link['type'], 'link')
        self._error(self._post(self.URL + '/courses/%s/materials' % course['id'], {}, 'le_teacher'), 400,
                    'invalid_material')
        self.assertTrue(self._data(self._post('%s/materials/%s/delete' % (self.URL, link['id']), {},
                                              'le_teacher'))['deleted'])
        self._get('/api/v1/student/lectures/%s' % lecture['id'])
        progress = self._data(self._get(url + '/progress', 'le_teacher'))
        self.assertEqual((progress['summary']['students'], progress['students'][0]['student']['id']),
                         (1, self.student.id))
        self._error(self._post(url + '/delete', {}, 'le_teacher'), 400, 'has_views')
        self.assertFalse(self._data(self._post(url + '/publish', {'published': False}, 'le_teacher'))['published'])

        draft = self._data(self._post('%s/courses/%s/lectures' % (self.URL, course['id']), {'title': 'Graphs'},
                                      'le_teacher'), 201)
        self.assertTrue(self._data(self._post('%s/%s/delete' % (self.URL, draft['id']), {}, 'le_teacher'))['deleted'])
        detail = self._data(self._get('%s/courses/%s' % (self.URL, course['id']), 'le_teacher'))
        self.assertEqual([row['id'] for row in detail['lectures_list']], [lecture['id']])
        updated = self._data(self._post('%s/courses/%s/update' % (self.URL, course['id']), {'title': 'DSA'},
                                        'le_teacher'))
        self.assertEqual(updated['title'], 'DSA')
        self._error(self._post('%s/courses/%s/update' % (self.URL, course['id']), {'teacher_id': self.teacher.id},
                               'le_teacher'), 403, 'forbidden')

    def test_officer_manages_own_courses(self):
        course = self._course('le_officer', teacher_id=self.teacher.id, class_ids=[self.other_course.id])
        self.assertEqual(course['responsible']['id'], self.officer_user.id)
        listing = self._data(self._get(self.URL + '/courses', 'le_officer'))
        self.assertEqual([c['id'] for c in listing['courses']], [course['id']])
        # The course's teacher looks after it too, publishing included,
        # though the officer is its responsible.
        listing = self._data(self._get(self.URL + '/courses', 'le_teacher'))
        self.assertEqual([c['id'] for c in listing['courses']], [course['id']])
        lecture = self._data(self._post('%s/courses/%s/lectures' % (self.URL, course['id']),
                                        {'title': 'Sorting', 'video_url': YOUTUBE}, 'le_teacher'), 201)
        published = self._data(self._post('%s/%s/publish' % (self.URL, lecture['id']), {'published': True},
                                          'le_teacher'))
        self.assertTrue(published['published'])
        hidden = self._data(self._post('%s/courses/%s/update' % (self.URL, course['id']), {'published': False},
                                       'le_teacher'))
        self.assertFalse(hidden['published'])
        # Another teacher's course stays out of reach.
        other = self.env['slide.channel'].browse(course['id'])
        other.bxi_teacher_id = False
        self.assertFalse(other.with_user(self.teacher_user).can_publish)


@tagged('post_install', '-at_install')
class TestOrientationAdmin(LecturesCase):
    URL = '/api/v1/admin/orientation-programs'

    def _schedule(self, day):
        return {
            'days': [{'date': str(day), 'title': 'Welcome', 'sessions': [
                {'start_time': '09:00', 'end_time': '10:30', 'title': 'Assembly', 'venue': 'Hall'},
                {'start_time': '11:00', 'duration_minutes': 45, 'title': 'Campus tour', 'mandatory': False}]},
                {'date': str(day + timedelta(days=1)), 'title': 'Academics', 'sessions': []}],
            'what_to_bring': {'required': ['ID card'], 'recommended': ['Water bottle']},
            'contacts': [{'name': 'Office', 'phone': '+91 90000 00000', 'note': 'Weekdays'}],
        }

    def test_program_lifecycle(self):
        for login in ('le_teacher', 'le_student'):
            self._error(self._get(self.URL, login), 403, 'forbidden')
        day = self.today + timedelta(days=10)
        program = self._data(self._post(self.URL, dict({
            'title': 'Welcome Week', 'venue': 'Main Campus', 'class_ids': [self.course.id],
            'expected_students': 40}, **self._schedule(day)), 'le_office'), 201)
        self.assertFalse(program['published'])
        self.assertEqual((program['start_date'], program['days'], program['students'], program['expected_students']),
                         (str(day), 2, 1, 40))
        self.assertEqual([len(d['sessions']) for d in program['schedule']], [2, 0])
        session = program['schedule'][0]['sessions'][1]
        self.assertEqual((session['start_time'], session['duration_minutes'], session['mandatory']),
                         ('11:00', 45, False))
        self.assertEqual(program['what_to_bring']['recommended'][0]['name'], 'Water bottle')
        self.assertEqual(program['contacts'][0]['name'], 'Office')
        self.assertEqual(self._data(self._get('/api/v1/student/orientation'))['program'], None, 'Not published.')

        url = '%s/%s' % (self.URL, program['id'])
        published = self._data(self._post(url + '/publish', {'published': True}, 'le_office'))
        self.assertTrue(published['published'])
        student = self._data(self._get('/api/v1/student/orientation'))
        self.assertEqual((student['program']['id'], student['program']['venue']), (program['id'], 'Main Campus'))
        self.assertEqual(len(student['schedule']), 2)

        # Saving one part keeps the others.
        saved = self._data(self._post(url + '/schedule', {'contacts': [{'name': 'Nurse', 'email': 'n@school.test'}]},
                                      'le_office'))
        self.assertEqual(([c['name'] for c in saved['contacts']], saved['days']), (['Nurse'], 2))
        for body, code in (
                ({'days': [{'date': str(day), 'title': 'A'}, {'date': str(day), 'title': 'B'}]}, 'duplicate_date'),
                ({'days': [{'date': 'soon', 'title': 'A'}]}, 'invalid_date'),
                ({'days': [{'date': str(day), 'title': 'A', 'sessions': [{'title': 'x', 'start_time': '9am',
                                                                          'duration_minutes': 30}]}]},
                 'invalid_start_time'),
                ({'days': [{'date': str(day), 'title': 'A', 'sessions': [{'title': 'x', 'start_time': '09:00'}]}]},
                 'invalid_duration'),
                ({'days': [{'date': str(day), 'title': 'A', 'sessions': [
                    {'title': 'x', 'start_time': '23:00', 'end_time': '22:00'}]}]}, 'validation_error'),
                ({'contacts': [{'name': 'Nobody'}]}, 'validation_error'),
                ({'what_to_bring': ['ID']}, 'invalid_what_to_bring'),
                ({}, 'nothing_to_update')):
            self._error(self._post(url + '/schedule', body, 'le_office'), 400, code)
        self.assertEqual(self._data(self._get(url, 'le_office'))['days'], 2, 'A refused save changes nothing.')
        updated = self._data(self._post(url + '/update', {'title': 'Welcome Week 2026', 'class_ids': []},
                                        'le_office'))
        self.assertEqual((updated['title'], updated['whole_school']), ('Welcome Week 2026', True))
        self._error(self._post(url + '/update', {'expected_students': -1}, 'le_office'), 400,
                    'invalid_expected_students')
        self._error(self._get('%s/999999' % self.URL, 'le_office'), 404, 'not_found')
        listing = self._data(self._get(self.URL + '?published=1', 'le_office'))
        self.assertIn(program['id'], [p['id'] for p in listing['programs']])
