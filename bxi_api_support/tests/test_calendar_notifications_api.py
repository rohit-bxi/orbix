# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""The student Smart Calendar and Notifications screens: school-clock
times and month grid, events for the student's own class, lab sessions,
the cards' label / button / urgency, holiday notifications, achievement
badges and the app-version check."""
from datetime import datetime, timedelta

from odoo import fields
from odoo.exceptions import ValidationError
from odoo.tests import tagged

from odoo.addons.mail.tests.common import mail_new_test_user

from .common import ApiSupportHttpCase


@tagged('post_install', '-at_install')
class TestCalendarNotificationsApi(ApiSupportHttpCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.company.resource_calendar_id.tz = 'Asia/Kolkata'
        cls.student_user = mail_new_test_user(cls.env, login='cn_student', password='StudentPass1!',
                                              groups='base.group_portal')
        cls.other_user = mail_new_test_user(cls.env, login='cn_other', password='OtherPass1!',
                                            groups='base.group_portal')
        cls.parent_user = mail_new_test_user(cls.env, login='cn_parent', password='ParentPass1!',
                                             groups='base.group_portal')
        cls.teacher_user = mail_new_test_user(cls.env, login='cn_teacher', password='TeacherPass1!',
                                              groups='base.group_user,openeducat_core.group_op_faculty')
        mail_new_test_user(cls.env, login='cn_coord', password='CoordPass1!',
                           groups='base.group_user,bxi_academic_management.group_academic_coordinator')
        cls.course, cls.sec_a = cls._create_class('CN8')
        cls.course_b, cls.sec_b = cls._create_class('CN9')
        cls.maths = cls.env['op.subject'].create({'name': 'CN Mathematics', 'code': 'CN-MATH'})
        cls.science = cls.env['op.subject'].create({'name': 'CN Science', 'code': 'CN-SCI'})
        cls.student = cls._create_student('CN-001', first_name='Alex', last_name='Johnson', user=cls.student_user)
        cls._enroll(cls.student, cls.course, cls.sec_a)
        cls.other = cls._create_student('CN-002', first_name='Other', last_name='Kid', user=cls.other_user)
        cls._enroll(cls.other, cls.course_b, cls.sec_b)
        # A parent of children in two classes.
        cls._create_parent(cls.parent_user, cls.student | cls.other)
        cls.teacher = cls._create_faculty(cls.teacher_user, first_name='Sarah', last_name='Lee')
        cls.hw_type = cls.env['grading.assignment.type'].search([('bxi_is_project', '=', False)], limit=1) or \
            cls.env['grading.assignment.type'].create({'name': 'CN Homework', 'code': 'CNHW'})

    def _get(self, url, login='cn_student', password='StudentPass1!'):
        return self.url_open(url, headers=self._headers(login, password))

    def _post(self, url, body, login='cn_student', password='StudentPass1!'):
        return self.url_open(url, headers=self._headers(login, password), json=body, method='POST')

    def _data(self, resp):
        self.assertLess(resp.status_code, 300, resp.text)
        return resp.json()['data']

    def _error(self, resp, status, code):
        self.assertEqual(resp.status_code, status, resp.text)
        self.assertEqual(resp.json()['error']['code'], code)

    def _homework(self, name, due, subject=None, students=None, marks=25):
        assignment = self.env['op.assignment'].create({
            'name': name, 'course_id': self.course.id, 'batch_id': self.sec_a.id,
            'subject_id': (subject or self.maths).id, 'faculty_id': self.teacher.id,
            'assignment_type': self.hw_type.id, 'issued_date': fields.Datetime.now() - timedelta(days=3),
            'submission_date': due, 'description': 'Do it', 'marks': marks,
            'allocation_ids': [(6, 0, (students or self.student).ids)]})
        assignment.act_publish()
        return assignment

    def _hand_in(self, assignment, student=None, state='submit', marks=0.0):
        return self.env['op.assignment.sub.line'].create({
            'assignment_id': assignment.id, 'student_id': (student or self.student).id,
            'description': 'done', 'state': state, 'marks': marks})

    def _notifications(self, user, category):
        return self.env['bxi.notification'].search([('user_id', '=', user.id), ('category', '=', category)])

    # -- Smart Calendar -------------------------------------------------------------

    def test_month_grid_uses_the_school_clock(self):
        # 15 Mar 2027 06:30 UTC = 12:00 in Kolkata; 31 Mar 20:00 UTC = 1 Apr
        # 01:30 and 27 Feb 20:00 UTC = 28 Feb 01:30 - both inside the grid's
        # outer weeks only on the school's clock.
        noon = self._homework('CN Essay', datetime(2027, 3, 15, 6, 30))
        late = self._homework('CN Late Night', datetime(2027, 3, 31, 20, 0))
        early = self._homework('CN Early', datetime(2027, 2, 27, 20, 0))
        data = self._data(self._get('/api/v1/calendar?month=2027-03'))
        self.assertEqual((data['date_from'], data['date_to']), ('2027-02-28', '2027-04-03'))
        self.assertEqual((data['first_day'], data['last_day'], data['timezone']),
                         ('2027-03-01', '2027-03-31', 'Asia/Kolkata'))
        items = {i['id']: i for i in data['items'] if i['type'] == 'assignment'}
        self.assertEqual(set(items), {noon.id, late.id, early.id})
        self.assertEqual(items[noon.id]['start'], '2027-03-15 06:30:00')
        self.assertEqual(items[noon.id]['start_local'], '2027-03-15 12:00:00')
        self.assertEqual((items[late.id]['date'], items[early.id]['date']), ('2027-04-01', '2027-02-28'))
        self.assertEqual((items[noon.id]['color'], items[noon.id]['all_day'], items[noon.id]['subject']),
                         ('purple', False, 'CN Mathematics'))

        # Today's Events: one school day.
        one_day = self._data(self._get('/api/v1/calendar?date_from=2027-03-15&date_to=2027-03-15'))['items']
        self.assertEqual([i['id'] for i in one_day if i['type'] == 'assignment'], noon.ids)

        self._error(self._get('/api/v1/calendar?month=2027-13'), 400, 'invalid_month')
        self._error(self._get('/api/v1/calendar?month=March'), 400, 'invalid_month')
        self._error(self._get('/api/v1/calendar?date_from=2027-03-15&date_to=2027-03-01'), 400, 'invalid_date')

    def test_holiday_is_all_day(self):
        holiday = self.env['resource.calendar.leaves'].with_context(bxi_no_notify=True).create({
            'name': 'CN Spring Break', 'resource_id': False, 'calendar_id': False,
            'company_id': self.env.company.id,
            # 22 Mar 00:00 to 23:59:59 in Kolkata.
            'date_from': datetime(2027, 3, 21, 18, 30), 'date_to': datetime(2027, 3, 22, 18, 29, 59)})
        items = self._data(self._get('/api/v1/calendar?month=2027-03'))['items']
        row = next(i for i in items if i['type'] == 'holiday' and i['id'] == holiday.id)
        self.assertEqual((row['all_day'], row['date'], row['end_date'], row['color']),
                         (True, '2027-03-22', '2027-03-22', 'yellow'))

    def test_events_follow_the_student_not_the_caller(self):
        start = datetime(2027, 3, 10, 4, 30)

        def event(name, audience, courses=None):
            return self.env['event.event'].create({
                'name': name, 'date_begin': start, 'date_end': start + timedelta(hours=3),
                'target_audience': audience, 'course_ids': [(6, 0, (courses or self.env['op.course']).ids)]})

        own = event('CN Science Hackathon', 'specific_class', self.course)
        other_class = event('CN Other Class Trip', 'specific_class', self.course_b)
        students = event('CN Sports Day', 'all_students')
        teachers = event('CN Staff Meeting', 'all_teachers')
        parents = event('CN Parents Evening', 'all_parents')

        def events(login, password, student=None):
            url = '/api/v1/calendar?month=2027-03' + ('&student_id=%s' % student.id if student else '')
            return {i['id'] for i in self._data(self._get(url, login, password))['items'] if i['type'] == 'event'}

        created = set((own | other_class | students | teachers | parents).ids)

        def events(login, password, student=None, _events=events):
            return _events(login, password, student) & created  # leave the database's own events out

        mine = (own | students).ids
        self.assertEqual(events('cn_student', 'StudentPass1!'), set(mine))
        self.assertEqual(events('cn_coord', 'CoordPass1!', self.student), set(mine),
                         'A coordinator sees the student\'s events, not the whole school\'s.')
        self.assertEqual(events('cn_parent', 'ParentPass1!', self.student), set(mine + parents.ids),
                         'The other child\'s class trip stays off this child\'s calendar.')
        self.assertEqual(events('cn_parent', 'ParentPass1!', self.other),
                         set((other_class | students | parents).ids))
        self.assertNotIn(teachers.id, events('cn_coord', 'CoordPass1!', self.student))

    def test_lab_sessions_on_the_calendar(self):
        room = self.env['lab.room'].create({'name': 'CN Lab', 'code': 'CN-LAB'})
        day = fields.Date.to_date('2027-03-07')
        Lab = self.env['lab.session']
        confirmed = Lab.create({'room_id': room.id, 'course_id': self.course.id, 'batch_id': self.sec_a.id,
                                'faculty_id': self.teacher.id, 'subject_id': self.science.id, 'date': day,
                                'start_time': 10.0, 'end_time': 11.5, 'state': 'confirmed'})
        Lab.create({'room_id': room.id, 'course_id': self.course.id, 'batch_id': self.sec_a.id,
                    'faculty_id': self.teacher.id, 'date': day, 'start_time': 12.0, 'end_time': 13.0})  # draft
        Lab.create({'room_id': room.id, 'course_id': self.course_b.id, 'batch_id': self.sec_b.id,
                    'faculty_id': self.teacher.id, 'date': day, 'start_time': 14.0, 'end_time': 15.0,
                    'state': 'confirmed'})
        labs = [i for i in self._data(self._get('/api/v1/calendar?month=2027-03'))['items'] if i['type'] == 'lab']
        self.assertEqual([i['id'] for i in labs], confirmed.ids)
        self.assertEqual((labs[0]['title'], labs[0]['start_local'], labs[0]['end_local'], labs[0]['color']),
                         ('CN Science lab', '2027-03-07 10:00:00', '2027-03-07 11:30:00', 'green'))
        self.assertEqual((labs[0]['start'], labs[0]['room']), ('2027-03-07 04:30:00', 'CN Lab'))

    # -- Notifications ----------------------------------------------------------------

    def test_cards_carry_label_action_and_urgency(self):
        Notification = self.env['bxi.notification']
        homework = self._homework('CN Motion and Forces', fields.Datetime.now() + timedelta(hours=20))
        Notification._notify(self.student_user, 'Due tomorrow: CN Motion and Forces', 'Hand it in',
                             category='homework_reminder', record=homework, push=False)
        Notification._notify(self.student_user, 'Spring Break', 'Closed', category='announcement', push=False)
        Notification._notify(self.student_user, 'App Update Available', 'v2.1.0', category='app_update',
                             push=False)
        cards = {n['category']: n for n in self._data(self._get('/api/v1/notifications?limit=50'))['notifications']}
        reminder = cards['homework_reminder']
        self.assertEqual((reminder['urgent'], reminder['label'], reminder['tab']), (True, 'Urgent', 'assignments'))
        self.assertEqual(reminder['action'], {'label': 'View Assignment', 'screen': 'assignment',
                                              'res_model': 'op.assignment', 'res_id': homework.id})
        self.assertEqual((cards['announcement']['label'], cards['announcement']['action']['label']),
                         ('Announcement', 'Read More'))
        self.assertEqual((cards['homework']['label'], cards['homework']['urgent']), ('Assignment', False))
        update = cards['app_update']
        self.assertEqual((update['tab'], update['label'], update['action']['label']), ('system', 'System', 'Update Now'))
        self.assertEqual(self._data(self._get('/api/v1/notifications/counts'))['quick_actions']['urgent'], 1)

        # Handed in: no longer urgent, for the student and in the counts.
        self._hand_in(homework)
        reminder = next(n for n in self._data(self._get('/api/v1/notifications?tab=assignments'))['notifications']
                        if n['category'] == 'homework_reminder')
        self.assertEqual((reminder['urgent'], reminder['label']), (False, 'Assignment'))
        self.assertEqual(self._data(self._get('/api/v1/notifications/counts'))['quick_actions']['urgent'], 0)

    def test_new_holiday_notifies_families_and_teachers(self):
        start = fields.Date.today() + timedelta(days=30)
        created = self._data(self._post('/api/v1/calendar/holidays', {
            'name': 'CN Spring Break', 'start_date': str(start), 'end_date': str(start + timedelta(days=6)),
            'description': 'Classes resume after the break.'}, 'cn_coord', 'CoordPass1!'))
        for user in (self.student_user, self.parent_user, self.teacher_user):
            notification = self._notifications(user, 'holiday')
            self.assertEqual(len(notification), 1, user.login)
        self.assertEqual(notification.res_id, created['id'])
        card = next(n for n in self._data(self._get('/api/v1/notifications?tab=announcements'))['notifications']
                    if n['category'] == 'holiday')
        self.assertEqual(card['title'], 'School holiday: CN Spring Break')
        self.assertIn('School will be closed from %s' % start.strftime('%d %b %Y'), card['body'])
        self.assertIn('Classes resume after the break.', card['body'])
        self.assertEqual((card['label'], card['action']['label'], card['action']['screen']),
                         ('Announcement', 'Read More', 'calendar'))

        quiet = start + timedelta(days=40)
        self._data(self._post('/api/v1/calendar/holidays', {
            'name': 'CN Quiet Day', 'start_date': str(quiet), 'end_date': str(quiet), 'notify': False},
            'cn_coord', 'CoordPass1!'))
        self.assertEqual(len(self._notifications(self.student_user, 'holiday')), 1)
        self._error(self._post('/api/v1/calendar/holidays', {
            'name': 'CN Bad', 'start_date': str(quiet), 'end_date': str(quiet), 'notify': 'no'},
            'cn_coord', 'CoordPass1!'), 400, 'invalid_notify')

        # A holiday already over says nothing.
        self.env['resource.calendar.leaves'].create({
            'name': 'CN Last Year', 'resource_id': False, 'calendar_id': False, 'company_id': self.env.company.id,
            'date_from': datetime(2025, 1, 1), 'date_to': datetime(2025, 1, 1, 23, 0)})
        self.assertEqual(len(self._notifications(self.student_user, 'holiday')), 1)

    # -- Badges -------------------------------------------------------------------------

    def test_badges_are_earned_once_and_notified(self):
        self.env['bxi.badge'].search([]).active = False  # only this test's badges
        Badge = self.env['bxi.badge']
        first_step = Badge.create({'name': 'CN First Step', 'rule': 'homework_on_time', 'threshold': 1,
                                   'description': 'Handed in your first homework on time.', 'icon': 'flag'})
        master = Badge.create({'name': 'CN Master', 'rule': 'assignments_scored', 'threshold': 2,
                               'min_percentage': 90, 'per_subject': True, 'icon': 'trophy',
                               'description': 'Scored 90% or more in 2 assignments of one subject.'})
        hero = Badge.create({'name': 'CN Hero', 'rule': 'homework_on_time', 'threshold': 4})

        data = self._data(self._get('/api/v1/student/badges'))
        self.assertEqual(data['earned'], [])
        self.assertEqual({b['badge_id'] for b in data['locked']}, set((first_step | master | hero).ids))

        due = fields.Datetime.now() + timedelta(days=2)
        for name in ('CN Algebra 1', 'CN Algebra 2'):
            self._hand_in(self._homework(name, due), state='accept', marks=23)  # 92%
        late = self._homework('CN Late One', fields.Datetime.now() - timedelta(days=1))
        self._hand_in(late, state='accept', marks=10)  # handed in after the due date, 40%

        data = self._data(self._get('/api/v1/student/badges'))
        earned = {b['badge_id']: b for b in data['earned']}
        self.assertEqual(set(earned), {first_step.id, master.id})
        self.assertEqual(earned[master.id]['title'], 'CN Master: CN Mathematics')
        self.assertEqual(earned[master.id]['subject']['id'], self.maths.id)
        locked = {b['badge_id']: b for b in data['locked']}
        self.assertEqual(locked[hero.id]['progress'], {'current': 2, 'target': 4, 'percent': 50})
        self.assertNotIn(first_step.id, locked)
        self.assertEqual(data['counts']['earned'], 2)

        # Notified once (student and parent), not again on the next visit.
        self.assertEqual(len(self._notifications(self.student_user, 'achievement')), 2)
        self.assertEqual(len(self._notifications(self.parent_user, 'achievement')), 2)
        self._data(self._get('/api/v1/student/badges'))
        self.env['bxi.badge']._cron_bxi_award_badges()
        self.assertEqual(len(self._notifications(self.student_user, 'achievement')), 2)
        card = next(n for n in self._data(self._get('/api/v1/notifications?tab=achievements'))['notifications']
                    if n['res_id'] == earned[master.id]['id'])
        self.assertEqual((card['title'], card['label'], card['action']['label'], card['action']['screen']),
                         ('Achievement unlocked!', 'Achievement', 'View Badge', 'badge'))
        self.assertIn('CN Master: CN Mathematics', card['body'])

        # "View Badge": the student and the parent, nobody else.
        award_id = earned[master.id]['id']
        detail = self._data(self._get('/api/v1/student/badges/%s' % award_id))
        self.assertEqual((detail['title'], detail['earned']), ('CN Master: CN Mathematics', True))
        self._data(self._get('/api/v1/student/badges/%s' % award_id, 'cn_parent', 'ParentPass1!'))
        self._error(self._get('/api/v1/student/badges/%s' % award_id, 'cn_other', 'OtherPass1!'), 404, 'not_found')
        self._error(self._get('/api/v1/student/badges/999999'), 404, 'not_found')

    def test_badge_cron_and_rules(self):
        self.env['bxi.badge'].search([]).active = False
        bookworm = self.env['bxi.badge'].create({'name': 'CN Bookworm', 'rule': 'reading_streak', 'threshold': 3})
        today = fields.Date.today()
        for back in range(4):
            self.env['bxi.reading.day'].create({'student_id': self.other.id, 'day': today - timedelta(days=back)})
        self.env['bxi.badge']._cron_bxi_award_badges()
        award = self.env['bxi.badge.award'].search([('student_id', '=', self.other.id)])
        self.assertEqual((award.badge_id, award.value, award.name), (bookworm, 4.0, 'CN Bookworm'))
        self.assertFalse(self.env['bxi.badge.award'].search([('student_id', '=', self.student.id)]))
        self.assertEqual(len(self._notifications(self.other_user, 'achievement')), 1)

        with self.assertRaises(ValidationError):
            self.env['bxi.badge'].create({'name': 'CN Bad Average', 'rule': 'exam_average'})
        with self.assertRaises(ValidationError):
            self.env['bxi.badge'].create({'name': 'CN Bad Streak', 'rule': 'reading_streak', 'threshold': 5,
                                          'per_subject': True})

    # -- App version ----------------------------------------------------------------------

    def test_app_version_check_and_update_notification(self):
        def check(query):
            return self._data(self.url_open('/api/v1/app/version?' + query))

        self.assertFalse(check('platform=android&version=2.0.0')['update_available'])
        self._error(self.url_open('/api/v1/app/version?platform=windows'), 400, 'invalid_platform')

        Device = self.env['bxi.api.device']
        Device._register_device(self.student_user, 'cn-token-old', platform='android', app_version='2.0.0')
        Device._register_device(self.parent_user, 'cn-token-new', platform='android', app_version='2.1.0')
        Device._register_device(self.teacher_user, 'cn-token-ios', platform='ios', app_version='1.0.0')
        self.env['res.config.settings'].create({
            'bxi_app_latest_android': '2.1.0', 'bxi_app_minimum_android': '2.0.5',
            'bxi_app_store_url_android': 'https://play.example/orbix'}).execute()

        data = check('platform=android&version=2.0.0')
        self.assertEqual((data['latest'], data['update_available'], data['force_update'], data['store_url']),
                         ('2.1.0', True, True, 'https://play.example/orbix'))
        self.assertEqual((check('platform=android&version=2.1.0')['update_available'],
                          check('platform=android&version=2.0.9')['force_update']), (False, False))

        self.assertEqual(len(self._notifications(self.student_user, 'app_update')), 1)
        self.assertFalse(self._notifications(self.parent_user, 'app_update'), 'Already on 2.1.0.')
        self.assertFalse(self._notifications(self.teacher_user, 'app_update'), 'Only the Android version moved.')
        self.assertIn('v2.1.0', self._notifications(self.student_user, 'app_update').body)
        # Saving the settings again with the same version sends nothing new.
        self.env['res.config.settings'].create({'bxi_app_latest_android': '2.1.0'}).execute()
        self.assertEqual(len(self._notifications(self.student_user, 'app_update')), 1)

        # The office's "Send App Notification".
        wizard = self.env['bxi.app.notification.wizard'].create({
            'title': 'Maintenance tonight', 'body': 'The app is offline 1-2 AM.', 'audience': 'all'})
        wizard.action_send()
        for user in (self.student_user, self.parent_user, self.teacher_user):
            self.assertEqual(len(self._notifications(user, 'system')), 1, user.login)
        system = next(n for n in self._data(self._get('/api/v1/notifications?tab=system'))['notifications']
                      if n['category'] == 'system')
        self.assertEqual((system['label'], system['action']['label']), ('System', 'Read More'))
