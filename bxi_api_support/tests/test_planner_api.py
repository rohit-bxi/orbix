# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""The Academic Planner and Academic Calendar Integration screens:
/api/v1/planner/*, /api/v1/academic/chapters, lesson plans marked taught,
chapter links on tests and exams, the calendar's impact fields and locks,
and the administrator's home tiles."""
import base64
import io
from datetime import date, timedelta

from odoo import fields
from odoo.tests import tagged

from odoo.addons.mail.tests.common import mail_new_test_user

from .common import ApiSupportHttpCase


@tagged('post_install', '-at_install')
class TestPlannerApi(ApiSupportHttpCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.company.resource_calendar_id.tz = 'Asia/Kolkata'
        cls.env.company.bxi_auto_adjust_lessons = True
        cls.teacher_user = mail_new_test_user(cls.env, login='pln_teacher', password='TeacherPass1!',
                                              groups='base.group_user,openeducat_core.group_op_faculty')
        mail_new_test_user(cls.env, login='pln_other', password='OtherPass1!',
                           groups='base.group_user,openeducat_core.group_op_faculty')
        mail_new_test_user(cls.env, login='pln_coord', password='CoordPass1!',
                           groups='base.group_user,bxi_academic_management.group_academic_coordinator,'
                                  'openeducat_exam.group_op_exam_user,'
                                  'bxi_school_event_management.group_school_event_coordinator')
        parent_user = mail_new_test_user(cls.env, login='pln_parent', password='ParentPass1!',
                                         groups='base.group_portal')
        cls.maths = cls.env['op.subject'].create({'name': 'Pln Maths', 'code': 'PLN-API-M'})
        cls.science = cls.env['op.subject'].create({'name': 'Pln Science', 'code': 'PLN-API-S'})
        cls.course = cls.env['op.course'].create({'name': 'Pln Class 10', 'code': 'PLN-API-10',
                                                  'subject_ids': [(6, 0, (cls.maths | cls.science).ids)]})
        Batch = cls.env['op.batch']
        cls.batch_a = Batch.create({'name': 'Pln 10 A', 'code': 'PLN-API-10A', 'course_id': cls.course.id,
                                    'start_date': '2026-01-01', 'end_date': '2032-12-31'})
        cls.batch_b = Batch.create({'name': 'Pln 10 B', 'code': 'PLN-API-10B', 'course_id': cls.course.id,
                                    'start_date': '2026-01-01', 'end_date': '2032-12-31'})
        cls.faculty = cls._create_faculty(cls.teacher_user, first_name='Pln')
        cls.other_faculty = cls._create_faculty(cls.env['res.users'].search([('login', '=', 'pln_other')]),
                                                first_name='Plnother')
        timetable = cls.env['bxi.timetable'].create({'course_id': cls.course.id, 'batch_id': cls.batch_a.id})
        timings = [cls.env['op.timing'].create({'name': 'Pln P%s' % n, 'hour': str(8 + n), 'minute': '00',
                                                'am_pm': 'am', 'duration': 1.0}) for n in range(2)]
        for day in ('monday', 'tuesday', 'wednesday'):
            cls.env['bxi.timetable.line'].create({'timetable_id': timetable.id, 'day': day, 'timing_id': timings[0].id,
                                                  'subject_id': cls.maths.id, 'teacher_id': cls.faculty.id})
        cls.env['bxi.timetable.line'].create({'timetable_id': timetable.id, 'day': 'monday',
                                              'timing_id': timings[1].id, 'subject_id': cls.science.id,
                                              'teacher_id': cls.other_faculty.id})
        # A year around today, and a term each side of it.
        today = fields.Date.context_today(cls.env.user)
        cls.today = today
        cls.year = cls.env['op.academic.year'].create({
            'name': 'Pln AY', 'start_date': today - timedelta(days=200), 'end_date': today + timedelta(days=165)})
        Term = cls.env['op.academic.term']
        cls.term_now = Term.create({'name': 'Pln Term Now', 'academic_year_id': cls.year.id,
                                    'term_start_date': today - timedelta(days=60),
                                    'term_end_date': today + timedelta(days=60)})
        cls.term_next = Term.create({'name': 'Pln Term Next', 'academic_year_id': cls.year.id,
                                     'term_start_date': today + timedelta(days=61),
                                     'term_end_date': today + timedelta(days=165)})
        Chapter = cls.env['bxi.syllabus.chapter']
        cls.ch_done = Chapter.create({'name': 'Real Numbers', 'code': 'Ch 1', 'sequence': 1, 'class_id': cls.course.id,
                                      'subject_id': cls.maths.id, 'academic_year_id': cls.year.id,
                                      'planned_start': today - timedelta(days=50),
                                      'planned_end': today - timedelta(days=40)})
        cls.ch_late = Chapter.create({'name': 'Polynomials', 'code': 'Ch 2', 'sequence': 2, 'class_id': cls.course.id,
                                      'subject_id': cls.maths.id, 'academic_year_id': cls.year.id,
                                      'planned_start': today - timedelta(days=30),
                                      'planned_end': today - timedelta(days=10)})
        cls.ch_next = Chapter.create({'name': 'Linear Equations', 'code': 'Ch 3', 'sequence': 3,
                                      'class_id': cls.course.id, 'subject_id': cls.maths.id,
                                      'academic_year_id': cls.year.id,
                                      'planned_start': today + timedelta(days=20),
                                      'planned_end': today + timedelta(days=40)})
        cls.ch_done.progress_ids.filtered(lambda r: r.batch_id == cls.batch_a)._bxi_set_state(
            'done', on=today - timedelta(days=40))
        cls.student = cls._create_student('PLN-001', first_name='Pln', last_name='Pupil')
        cls._enroll(cls.student, cls.course, cls.batch_a)
        cls._create_parent(parent_user, cls.student)

    def _get(self, url, login='pln_teacher', password='TeacherPass1!'):
        return self.url_open(url, headers=self._headers(login, password))

    def _post(self, url, body, login='pln_teacher', password='TeacherPass1!'):
        return self.url_open(url, headers=self._headers(login, password), json=body, method='POST')

    def _coord_get(self, url):
        return self._get(url, 'pln_coord', 'CoordPass1!')

    def _coord_post(self, url, body):
        return self._post(url, body, 'pln_coord', 'CoordPass1!')

    def _ok(self, resp, status=200):
        self.assertEqual(resp.status_code, status, resp.text)
        return resp.json()['data']

    def _error(self, resp, status, code):
        self.assertEqual(resp.status_code, status, resp.text)
        self.assertEqual(resp.json()['error']['code'], code)

    def _timeline(self, login='pln_teacher', password='TeacherPass1!', section=None):
        return self._ok(self._get('/api/v1/planner/timeline?section_id=%s&subject_id=%s&academic_year_id=%s' % (
            (section or self.batch_a).id, self.maths.id, self.year.id), login, password))

    # -- reads -------------------------------------------------------------------------

    def test_overview_for_a_teacher(self):
        data = self._ok(self._get('/api/v1/planner/overview?status=active'))
        self.assertEqual(data['filters']['term']['id'], self.term_now.id)
        self.assertEqual(data['filters']['academic_year']['id'], self.year.id)
        self.assertEqual({t['status'] for t in data['filters']['terms']}, {'active', 'upcoming'})
        self.assertEqual(data['lesson_plans']['weekly_load'], 3)
        progress = data['progress']
        self.assertEqual(progress['chapters']['total'], 3, 'Section A Maths only: the teacher\'s own pair.')
        self.assertEqual(progress['chapters']['done'], 1)
        self.assertEqual(progress['delayed'], 1)
        self.assertEqual(progress['delayed_chapters'][0]['chapter']['id'], self.ch_late.id)
        self.assertIn('1 chapter delayed in Pln Maths', progress['alerts'])
        self.assertAlmostEqual(progress['syllabus_completion'], 33.3)
        workload = data['workload']
        self.assertEqual(workload['total'], 3)
        self.assertEqual((workload['by_day']['monday'], workload['by_day']['thursday']), (1, 0))
        self.assertEqual(workload['status'], 'balanced')
        self.assertEqual(data['classes'][0]['section']['id'], self.batch_a.id)
        self.assertEqual([s['subject']['id'] for s in data['classes'][0]['subjects']], [self.maths.id])
        self.assertIn('auto_adjust_lessons', data['calendar'])

    def test_upcoming_term_narrows_the_chapters(self):
        data = self._ok(self._get('/api/v1/planner/progress?status=upcoming'))
        self.assertEqual(data['filters']['term']['id'], self.term_next.id)
        self.assertEqual(data['chapters']['total'], 0)

    def test_who_may_open_the_planner(self):
        self._error(self._get('/api/v1/planner/overview', 'pln_parent', 'ParentPass1!'), 403, 'forbidden')
        self._error(self._get('/api/v1/planner/overview?teacher_id=%s' % self.other_faculty.id), 403, 'forbidden')
        data = self._ok(self._coord_get('/api/v1/planner/overview?teacher_id=%s' % self.faculty.id))
        self.assertEqual(data['filters']['teacher']['id'], self.faculty.id)
        everyone = self._ok(self._coord_get('/api/v1/planner/progress?academic_year_id=%s' % self.year.id))
        self.assertEqual(everyone['chapters']['total'], 6, 'Both sections for a coordinator.')
        self._error(self._get('/api/v1/planner/overview?status=someday'), 400, 'invalid_status')

    def test_timeline_and_marking_progress(self):
        data = self._timeline()
        self.assertEqual([c['chapter']['code'] for c in data['chapters']], ['Ch 1', 'Ch 2', 'Ch 3'])
        first, late, upcoming = data['chapters']
        self.assertEqual((first['status'], first['action']), ('done', 'view'))
        self.assertEqual((late['status'], late['action']), ('delayed', 'review'))
        self.assertEqual((upcoming['status'], upcoming['action']), ('pending', 'edit'))
        self.assertIn('mark_done', upcoming['actions'])
        self.assertTrue(late['days_late'] >= 10)
        # Another teacher's section is not this teacher's.
        self._error(self._get('/api/v1/planner/timeline?section_id=%s&subject_id=%s' % (
            self.batch_b.id, self.maths.id)), 403, 'forbidden')
        self._error(self._get('/api/v1/planner/timeline?subject_id=%s' % self.maths.id), 400, 'missing_section_id')
        url = '/api/v1/planner/chapters/%s/progress' % self.ch_late.id
        row = self._ok(self._post(url, {'section_id': self.batch_a.id, 'state': 'done'}))
        self.assertEqual((row['status'], row['completed_on']), ('done', str(self.today)))
        self.assertEqual(row['teacher']['id'], self.faculty.id)
        self._error(self._post(url, {'section_id': self.batch_b.id, 'state': 'done'}), 403, 'forbidden')
        self._error(self._post(url, {'section_id': self.batch_a.id, 'state': 'finished'}), 400, 'invalid_state')
        self._error(self._post(url, {'section_id': self.batch_a.id, 'state': 'done',
                                     'completed_on': str(self.today + timedelta(days=3))}), 400,
                    'invalid_completed_on')
        # A coordinator may mark any section.
        self._ok(self._coord_post(url, {'section_id': self.batch_b.id, 'state': 'in_progress'}))
        self.assertEqual(self._timeline()['progress'], 66.7)

    def test_workload_and_classes(self):
        data = self._ok(self._get('/api/v1/planner/workload'))
        self.assertEqual(data['teacher']['id'], self.faculty.id)
        self.assertEqual(len(data['this_week']), 6)
        self.faculty.max_weekly_periods = 2
        data = self._ok(self._get('/api/v1/planner/workload'))
        self.assertEqual(data['status'], 'overloaded')
        self.assertIn('over_limit', [c['type'] for c in data['conflicts']])
        self.faculty.available_tuesday = False
        data = self._ok(self._get('/api/v1/planner/workload'))
        self.assertIn('unavailable_day', [c['type'] for c in data['conflicts']])
        everyone = self._ok(self._coord_get('/api/v1/planner/workload?limit=200'))
        self.assertIn(self.faculty.id, [t['teacher']['id'] for t in everyone['teachers']])
        classes = self._ok(self._coord_get('/api/v1/planner/classes?academic_year_id=%s' % self.year.id))
        self.assertEqual({c['section']['id'] for c in classes['classes']} >= {self.batch_a.id, self.batch_b.id}, True)

    # -- chapters ------------------------------------------------------------------------

    def test_chapter_crud(self):
        body = {'name': 'Statistics', 'code': 'Ch 4', 'class_id': self.course.id, 'subject_id': self.maths.id,
                'academic_year_id': self.year.id, 'planned_start': (self.today + timedelta(days=45)).strftime('%d/%m/%Y'),
                'planned_end': str(self.today + timedelta(days=60)), 'planned_periods': 12}
        self._error(self._post('/api/v1/academic/chapters', body), 403, 'forbidden')
        data = self._ok(self._coord_post('/api/v1/academic/chapters', body), 201)
        self.assertEqual((data['title'], data['planned_periods'], data['sections']), ('Ch 4: Statistics', 12, 2))
        self.assertEqual(len(data['progress']), 2)
        chapter_id = data['id']
        listed = self._ok(self._get('/api/v1/academic/chapters?class_id=%s&subject_id=%s' % (
            self.course.id, self.maths.id)))
        self.assertIn(chapter_id, [c['id'] for c in listed['chapters']])
        self._error(self._coord_post('/api/v1/academic/chapters', dict(body, name='statistics')), 400,
                    'validation_error')
        self._error(self._coord_post('/api/v1/academic/chapters', {'name': 'No class'}), 400, 'missing_class_id')
        self._error(self._coord_post('/api/v1/academic/chapters', dict(body, name='Backwards',
                                                                         planned_end=str(self.today))),
                    400, 'invalid_dates')
        data = self._ok(self._coord_post('/api/v1/academic/chapters/%s/update' % chapter_id,
                                         {'planned_periods': 14, 'code': 'Ch 5'}))
        self.assertEqual((data['planned_periods'], data['code']), (14, 'Ch 5'))
        order = [self.ch_next.id, chapter_id, self.ch_late.id, self.ch_done.id]
        data = self._ok(self._coord_post('/api/v1/academic/chapters/reorder', {'chapter_ids': order}))
        self.assertEqual([c['id'] for c in data['chapters']], order)
        self._error(self._coord_post('/api/v1/academic/chapters/%s/delete' % self.ch_done.id, {}), 409,
                    'chapter_in_use')
        self.assertEqual(self._ok(self._coord_post('/api/v1/academic/chapters/%s/delete' % chapter_id, {})),
                         {'id': chapter_id, 'deleted': True})

    def test_chapter_import_is_all_or_nothing(self):
        start = str(self.today + timedelta(days=70))
        rows = [{'code': 'Ch 9', 'name': 'Probability', 'class': 'Pln Class 10', 'subject': 'PLN-API-M',
                 'academic_year': 'Pln AY', 'planned_start': start, 'planned_end': start, 'planned_periods': 6.0},
                {'code': 'Ch 10', 'name': 'Nothing', 'class': 'No Such Class', 'subject': 'Pln Maths'}]
        resp = self._coord_post('/api/v1/academic/chapters/import', {'rows': rows})
        self._error(resp, 400, 'invalid_rows')
        self.assertEqual(resp.json()['error']['rows'][0]['row'], 2)
        self.assertFalse(self.env['bxi.syllabus.chapter'].search([('name', '=', 'Probability')]))
        data = self._ok(self._coord_post('/api/v1/academic/chapters/import', {'rows': rows[:1]}), 201)
        self.assertEqual(data['imported'], 1)
        # An .xlsx with the template's headers.
        import openpyxl
        book = openpyxl.Workbook()
        sheet = book.active
        sheet.append(['Code', 'Chapter', 'Class', 'Subject', 'Academic Year', 'Planned Start', 'Planned End',
                      'Planned Periods'])
        sheet.append(['Ch 11', 'Surface Areas', 'Pln Class 10', 'Pln Maths', 'Pln AY', None, None, 8])
        buffer = io.BytesIO()
        book.save(buffer)
        data = self._ok(self._coord_post('/api/v1/academic/chapters/import', {
            'file': base64.b64encode(buffer.getvalue()).decode(), 'filename': 'chapters.xlsx'}), 201)
        self.assertEqual(data['chapters'][0]['title'], 'Ch 11: Surface Areas')
        self._error(self._coord_post('/api/v1/academic/chapters/import', {
            'file': base64.b64encode(b'not a workbook').decode(), 'filename': 'x.xlsx'}), 400, 'invalid_file')

    # -- lessons and tests ------------------------------------------------------------------

    def test_lesson_plan_with_a_chapter_marked_taught(self):
        start = self.today - timedelta(days=3)
        body = {'subject_id': self.maths.id, 'class_id': self.course.id, 'duration': '1 day', 'topic': 'Ch 3 intro',
                'learning_objectives': 'x', 'activities': 'x', 'resources': 'x', 'assessment_method': 'x',
                'start_date': str(start), 'end_date': str(start), 'plan_date': str(start),
                'recall_questions': ['q'], 'class_work': ['w'], 'teaching_aids': ['a'], 'home_work': ['h'],
                'chapter_id': self.ch_next.id, 'section_id': self.batch_a.id}
        self._error(self._post('/api/v1/lesson-plans', dict(body, section_id=self.env['op.batch'].create({
            'name': 'Pln Other', 'code': 'PLN-API-X', 'course_id': self.env['op.course'].create({
                'name': 'Pln Other Class', 'code': 'PLN-API-X'}).id,
            'start_date': '2026-01-01', 'end_date': '2032-12-31'}).id)), 400, 'section_not_in_class')
        self._error(self._post('/api/v1/lesson-plans', dict(body, subject_id=self.science.id)), 400,
                    'chapter_mismatch')
        plan = self._ok(self._post('/api/v1/lesson-plans', body), 201)
        self.assertEqual((plan['chapter']['id'], plan['section_id'], plan['taught']), (self.ch_next.id, self.batch_a.id,
                                                                                        False))
        plan = self._ok(self._post('/api/v1/lesson-plans/%s/mark-taught' % plan['id'], {}))
        self.assertEqual((plan['taught'], plan['taught_on']), (True, str(self.today)))
        row = self.ch_next.progress_ids.filtered(lambda r: r.batch_id == self.batch_a)
        self.assertEqual(row.state, 'in_progress')
        self._error(self._post('/api/v1/lesson-plans/%s/mark-taught' % plan['id'], {},
                               'pln_other', 'OtherPass1!'), 403, 'forbidden')
        listed = self._ok(self._get('/api/v1/lesson-plans?chapter_id=%s&taught=1' % self.ch_next.id))
        self.assertEqual([p['id'] for p in listed['plans']], [plan['id']])
        timeline = self._timeline()
        self.assertEqual(timeline['lesson_plans'], {'planned': 1, 'completed': 1})
        self.assertEqual(timeline['chapters'][2]['lesson_plans'], {'planned': 1, 'taught': 1})

    def test_tests_linked_to_chapters(self):
        exam = self._ok(self._post('/api/v1/assessments/exams', {
            'name': 'Pln Polynomials Quiz', 'class_id': self.course.id, 'subject_id': self.maths.id,
            'chapter_ids': [self.ch_late.id]}), 201)
        self.assertEqual(exam['chapter_ids'], [self.ch_late.id])
        self._error(self._post('/api/v1/assessments/exams', {
            'name': 'Wrong', 'class_id': self.course.id, 'subject_id': self.science.id,
            'chapter_ids': [self.ch_late.id]}), 400, 'chapter_mismatch')
        test = self.env['bxi.exam'].browse(exam['id'])
        self.env['bxi.assessment.session'].create({
            'exam_id': test.id, 'class_id': self.course.id, 'teacher_id': self.faculty.id,
            'exam_date': self.today + timedelta(days=5), 'student_ids': [(6, 0, self.student.ids)]})
        data = self._ok(self._get('/api/v1/planner/assessments'))
        self.assertEqual(data['class_tests'], 1)
        item = data['items'][0]
        self.assertEqual((item['kind'], item['readiness'], item['on_track']), ('class_test', 0.0, False))
        self.assertEqual(data['at_risk'], 1)
        self.assertTrue(data['alerts'])
        self._post('/api/v1/planner/chapters/%s/progress' % self.ch_late.id, {'section_id': self.batch_a.id,
                                                                               'state': 'done'})
        item = self._ok(self._get('/api/v1/planner/assessments'))['items'][0]
        self.assertEqual((item['readiness'], item['on_track']), (100.0, True))

    def test_exam_with_syllabus_and_teaching(self):
        start = self.today + timedelta(days=25)
        body = {'name': 'Pln Unit Test', 'start_date': str(start), 'end_date': str(start + timedelta(days=1)),
                'section_ids': [self.batch_a.id], 'subject_ids': [self.maths.id],
                'chapter_ids': [self.ch_next.id], 'teaching_allowed': False}
        exam = self._ok(self._coord_post('/api/v1/academic/exams', body), 201)
        self.assertEqual(([c['id'] for c in exam['syllabus_covered']], exam['teaching_allowed'], exam['locked']),
                         ([self.ch_next.id], False, False))
        row = self.ch_next.progress_ids.filtered(lambda r: r.batch_id == self.batch_a)
        self.assertTrue(row.auto_rescheduled, 'The exam took school days inside Ch 3.')
        self._error(self._coord_post('/api/v1/academic/exams', dict(body, name='Other', subject_ids=[self.science.id],
                                                                     chapter_ids=[self.ch_next.id])),
                    400, 'chapter_mismatch')
        self._ok(self._coord_post('/api/v1/planner/calendar/exam/%s/lock' % exam['id'], {}))
        self._error(self._coord_post('/api/v1/academic/exams/%s/update' % exam['id'], {'teaching_allowed': True}),
                    409, 'locked')
        self._error(self._coord_post('/api/v1/academic/exams/%s/delete' % exam['id'], {}), 409, 'locked')
        self._ok(self._coord_post('/api/v1/planner/calendar/exam/%s/unlock' % exam['id'], {}))
        exam = self._ok(self._coord_post('/api/v1/academic/exams/%s/update' % exam['id'], {'teaching_allowed': True}))
        self.assertTrue(exam['teaching_allowed'])
        self.assertFalse(row.auto_rescheduled)

    # -- the calendar ---------------------------------------------------------------------

    def test_holiday_impact_lock_and_cards(self):
        day = self.ch_next.planned_start + timedelta(days=2)
        if day.weekday() == 6:
            day += timedelta(days=1)
        body = {'name': 'Pln Founders Day', 'start_date': str(day), 'end_date': str(day),
                'class_ids': [self.course.id], 'academic_impact': 'paused', 'lesson_adjustment': 'auto',
                'notify': False}
        self._error(self._coord_post('/api/v1/calendar/holidays', dict(body, academic_impact='maybe')), 400,
                    'invalid_academic_impact')
        holiday = self._ok(self._coord_post('/api/v1/calendar/holidays', body), 201)
        self.assertEqual((holiday['academic_impact_label'], holiday['lesson_adjustment_label'],
                          holiday['applicable_to_label']), ('Lessons Paused', 'Auto-rescheduled', 'Pln Class 10'))
        chapters = self._timeline()['chapters']
        self.assertTrue(chapters[2]['auto_rescheduled'])
        self.assertIn('Pln Founders Day', chapters[2]['adjust_note'])
        cards = self._ok(self._get('/api/v1/planner/calendar?kind=holiday&date_from=%s&date_to=%s' % (day, day)))
        self.assertEqual([c['id'] for c in cards['items']], [holiday['id']])
        self.assertFalse(cards['can_lock'])
        self._error(self._post('/api/v1/planner/calendar/holiday/%s/lock' % holiday['id'], {}), 403, 'forbidden')
        self._ok(self._coord_post('/api/v1/planner/calendar/holiday/%s/lock' % holiday['id'], {}))
        self._error(self._coord_post('/api/v1/calendar/holidays/%s/update' % holiday['id'], {'name': 'X'}), 409,
                    'locked')
        self._error(self._coord_post('/api/v1/calendar/holidays/%s/delete' % holiday['id'], {}), 409, 'locked')
        card = self._ok(self._get('/api/v1/planner/calendar?kind=holiday&date_from=%s&date_to=%s' % (day, day)))[
            'items'][0]
        self.assertEqual((card['locked'], card['status']), (True, 'locked'))
        self._ok(self._coord_post('/api/v1/planner/calendar/holiday/%s/unlock' % holiday['id'], {}))
        self._ok(self._coord_post('/api/v1/calendar/holidays/%s/update' % holiday['id'],
                                  {'academic_impact': 'none'}))
        self.assertFalse(self._timeline()['chapters'][2]['auto_rescheduled'])

    def test_ptm_and_event_cards(self):
        day = self.today + timedelta(days=30)
        ptm = self._ok(self._coord_post('/api/v1/academic/ptm-meetings', {
            'name': 'Pln PTM', 'date': str(day), 'time': '10:00 AM', 'venue': 'Hall',
            'section_ids': [self.batch_a.id], 'teaching_during': 'allowed'}), 201)
        self.assertEqual((ptm['teaching_during'], ptm['status'], ptm['locked']), ('allowed', 'confirmed', False))
        self._error(self._coord_post('/api/v1/academic/ptm-meetings/%s/update' % ptm['id'],
                                     {'teaching_during': 'sometimes'}), 400, 'invalid_teaching_during')
        event = self._ok(self._coord_post('/api/v1/admin/events', {
            'name': 'Pln Sports Day', 'date_begin': '%s 03:30:00' % day, 'date_end': '%s 10:30:00' % day,
            'target_audience': 'specific_class', 'course_ids': [self.course.id], 'lesson_impact': 'adjusted'}), 201)
        self.assertEqual((event['lesson_impact'], event['lesson_impact_label']), ('adjusted', 'Adjusted Automatically'))
        self._ok(self._coord_post('/api/v1/planner/calendar/event/%s/lock' % event['id'], {}))
        self._error(self._coord_post('/api/v1/admin/events/%s/update' % event['id'], {'name': 'X'}), 409, 'locked')
        self._error(self._coord_post('/api/v1/admin/events/%s/cancel' % event['id'], {}), 409, 'locked')
        self._ok(self._coord_post('/api/v1/planner/calendar/ptm/%s/lock' % ptm['id'], {}))
        self._error(self._coord_post('/api/v1/academic/ptm-meetings/%s/archive' % ptm['id'], {}), 409, 'locked')
        cards = self._ok(self._get('/api/v1/planner/calendar?date_from=%s&date_to=%s' % (day, day)))['items']
        kinds = {c['kind']: c for c in cards}
        self.assertEqual(set(kinds), {'ptm', 'event'})
        self.assertEqual((kinds['event']['status'], kinds['ptm']['locked']), ('locked', True))
        self._error(self._get('/api/v1/planner/calendar?kind=party'), 400, 'invalid_kind')

    def test_settings_and_reschedule(self):
        self._error(self._post('/api/v1/planner/settings', {'auto_adjust_lessons': False}), 403, 'forbidden')
        self.assertEqual(self._ok(self._get('/api/v1/planner/settings')),
                         {'auto_adjust_lessons': True, 'can_change': False})
        self._ok(self._coord_post('/api/v1/planner/settings', {'auto_adjust_lessons': False}))
        self.assertFalse(self.env.company.bxi_auto_adjust_lessons)
        day = self.ch_next.planned_start + timedelta(days=1)
        if day.weekday() == 6:
            day += timedelta(days=1)
        self._ok(self._coord_post('/api/v1/calendar/holidays', {'name': 'Pln Rain Day', 'start_date': str(day),
                                                               'end_date': str(day), 'notify': False}), 201)
        self.assertFalse(self._timeline()['chapters'][2]['auto_rescheduled'], 'Auto Adjust is off.')
        self._error(self._post('/api/v1/planner/reschedule', {}), 400, 'missing_section_id')
        body = {'section_id': self.batch_a.id, 'subject_id': self.maths.id, 'preview': True}
        preview = self._ok(self._post('/api/v1/planner/reschedule', body))
        self.assertEqual(preview['preview'], True)
        self.assertIn(self.ch_next.id, [c['chapter']['id'] for c in preview['changes']])
        self.assertFalse(self._timeline()['chapters'][2]['auto_rescheduled'])
        self._error(self._post('/api/v1/planner/reschedule', dict(body, section_id=self.batch_b.id)), 403,
                    'forbidden')
        done = self._ok(self._post('/api/v1/planner/reschedule', dict(body, preview=False)))
        self.assertEqual(done['count'], preview['count'])
        self.assertTrue(self._timeline()['chapters'][2]['auto_rescheduled'])
        on = self._ok(self._coord_post('/api/v1/planner/settings', {'auto_adjust_lessons': True}))
        self.assertTrue(on['auto_adjust_lessons'])

    def test_admin_home(self):
        data = self._ok(self._coord_get('/api/v1/admin/home'))
        tiles = {t['key']: t for t in data['tiles']}
        self.assertEqual(list(tiles), ['academic_planner', 'enrolment_admission', 'finance_fees',
                                       'teacher_recruitment_training', 'compliance_accreditation'])
        self.assertTrue(tiles['academic_planner']['allowed'])
        self.assertGreaterEqual(tiles['academic_planner']['count'], 1)
        self.assertFalse(tiles['compliance_accreditation']['available'])
        self._error(self._get('/api/v1/admin/home', 'pln_parent', 'ParentPass1!'), 403, 'forbidden')

    def test_class_holiday_only_on_that_class_calendar(self):
        other_course = self.env['op.course'].create({'name': 'Pln Class 11', 'code': 'PLN-API-11'})
        day = self.today + timedelta(days=12)
        self._ok(self._coord_post('/api/v1/calendar/holidays', {
            'name': 'Pln Class 11 Trip', 'start_date': str(day), 'end_date': str(day),
            'class_ids': [other_course.id], 'notify': False}), 201)
        items = self._ok(self._get('/api/v1/calendar?date_from=%s&date_to=%s' % (day, day),
                                   'pln_parent', 'ParentPass1!'))
        self.assertNotIn('Pln Class 11 Trip', [i['title'] for i in items['items'] if i['type'] == 'holiday'])
        trip = self.env['resource.calendar.leaves'].search([('name', '=', 'Pln Class 11 Trip')])
        self.assertEqual(trip.bxi_class_ids, other_course)
