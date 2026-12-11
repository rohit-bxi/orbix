# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""The teacher app's screens: dashboard, My Classes, notifications,
submissions review and reminders, Instant Report, Exam Management,
Performance, the AI assistant and Assignment Generator (AI mocked), Auto
Notes, visual content and the Smart Book Curriculum cards."""
import base64
import io
import json
import zipfile
from datetime import timedelta
from unittest.mock import patch

from odoo import fields
from odoo.exceptions import UserError
from odoo.tests import tagged

from odoo.addons.bxi_assessment_hub.models.ai_client import BxiAiTimeoutError
from odoo.addons.mail.tests.common import mail_new_test_user

from .common import ApiSupportHttpCase


def _png():
    """A real 2x2 picture (uploads are checked to be readable)."""
    from PIL import Image
    buffer = io.BytesIO()
    Image.new('RGB', (2, 2), 'red').save(buffer, 'PNG')
    return base64.b64encode(buffer.getvalue()).decode()


PNG = _png()


def fake_ai(replies):
    """A bxi.ai.client._request stand-in answering `replies` in turn (a
    reply that is an Exception is raised)."""
    calls = []

    def request_(self_, messages, max_tokens=2000):
        calls.append(messages)
        reply = replies[min(len(calls), len(replies)) - 1]
        if isinstance(reply, Exception):
            raise reply
        return reply if isinstance(reply, str) else json.dumps(reply), {}
    return request_, calls


@tagged('post_install', '-at_install')
class TestTeacherScreensApi(ApiSupportHttpCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.company.resource_calendar_id.tz = 'Asia/Kolkata'
        cls.teacher_user = mail_new_test_user(cls.env, login='tsc_teacher', password='TeacherPass1!',
                                              groups='base.group_user,openeducat_core.group_op_faculty', tz='Asia/Kolkata')
        cls.other_user = mail_new_test_user(cls.env, login='tsc_other', password='OtherPass1!',
                                            groups='base.group_user,openeducat_core.group_op_faculty')
        mail_new_test_user(cls.env, login='tsc_coord', password='CoordPass1!',
                           groups='base.group_user,bxi_academic_management.group_academic_coordinator')
        cls.parent_user = mail_new_test_user(cls.env, login='tsc_parent', password='ParentPass1!',
                                             groups='base.group_portal')
        cls.maths = cls.env['op.subject'].create({'name': 'Tsc Maths', 'code': 'TSC-M'})
        cls.course = cls.env['op.course'].create({'name': 'Tsc Class 7', 'code': 'TSC-7',
                                                  'subject_ids': [(6, 0, cls.maths.ids)]})
        cls.batch = cls.env['op.batch'].create({'name': 'Tsc 7 A', 'code': 'TSC-7A', 'course_id': cls.course.id,
                                                'start_date': '2026-01-01', 'end_date': '2032-12-31'})
        cls.batch_b = cls.env['op.batch'].create({'name': 'Tsc 7 B', 'code': 'TSC-7B', 'course_id': cls.course.id,
                                                  'start_date': '2026-01-01', 'end_date': '2032-12-31'})
        cls.faculty = cls._create_faculty(cls.teacher_user, first_name='Tsc')
        cls.faculty.emp_id = cls.env['hr.employee'].create({'name': 'Tsc Teacher', 'user_id': cls.teacher_user.id})
        cls.other_faculty = cls._create_faculty(cls.other_user, first_name='Tscother')
        cls.timing = cls.env['op.timing'].create({'name': 'Tsc P1', 'hour': '9', 'minute': '00', 'am_pm': 'am',
                                                  'duration': 1.0})
        timetable = cls.env['bxi.timetable'].create({'course_id': cls.course.id, 'batch_id': cls.batch.id})
        cls.env['bxi.timetable.line'].create({'timetable_id': timetable.id, 'day': 'monday',
                                              'timing_id': cls.timing.id, 'subject_id': cls.maths.id,
                                              'teacher_id': cls.faculty.id})
        cls.students = cls.env['op.student']
        for n in range(3):
            student = cls._create_student('TSC-%d' % n, first_name='Tsc%d' % n, last_name='Pupil')
            cls._enroll(student, cls.course, cls.batch)
            cls.students |= student
        cls.student_b = cls._create_student('TSC-B', first_name='Tscb', last_name='Pupil')
        cls._enroll(cls.student_b, cls.course, cls.batch_b)
        cls._create_parent(cls.parent_user, cls.students[0])
        cls.today = fields.Date.context_today(cls.env.user)
        cls.year = cls.env['op.academic.year'].create({'name': 'Tsc AY', 'start_date': cls.today - timedelta(days=100),
                                                       'end_date': cls.today + timedelta(days=200)})
        cls.term = cls.env['op.academic.term'].create({'name': 'Tsc Term', 'academic_year_id': cls.year.id,
                                                       'term_start_date': cls.today - timedelta(days=100),
                                                       'term_end_date': cls.today + timedelta(days=200)})
        cls.chapter = cls.env['bxi.syllabus.chapter'].create({
            'name': 'Integers', 'code': 'Ch 1', 'sequence': 1, 'class_id': cls.course.id,
            'subject_id': cls.maths.id, 'academic_year_id': cls.year.id,
            'planned_start': cls.today - timedelta(days=20), 'planned_end': cls.today + timedelta(days=20)})
        cls.hw_type = cls.env['grading.assignment.type'].create({'name': 'Tsc Homework', 'code': 'TSC-HW'})
        cls.env['ir.config_parameter'].sudo().set_param('bxi_assessment_hub.anthropic_api_key', 'test-key')

    # -- helpers ---------------------------------------------------------------------

    def _get(self, url, login='tsc_teacher', password='TeacherPass1!'):
        return self.url_open(url, headers=self._headers(login, password))

    def _post(self, url, body=None, login='tsc_teacher', password='TeacherPass1!'):
        return self.url_open(url, headers=self._headers(login, password), json=body or {}, method='POST')

    def _ok(self, resp, status=200):
        self.assertEqual(resp.status_code, status, resp.text)
        return resp.json()['data']

    def _error(self, resp, status, code):
        self.assertEqual(resp.status_code, status, resp.text)
        self.assertEqual(resp.json()['error']['code'], code)

    def _ai(self, replies):
        request_, calls = fake_ai(replies)
        patcher = patch.object(type(self.env['bxi.ai.client']), '_request', request_)
        patcher.start()
        self.addCleanup(patcher.stop)
        return calls

    def _period(self, start, state=None):
        session = self.env['op.session'].create({
            'course_id': self.course.id, 'batch_id': self.batch.id, 'subject_id': self.maths.id,
            'faculty_id': self.faculty.id, 'start_datetime': start, 'end_datetime': start + timedelta(minutes=45),
            'timing_id': self.timing.id})
        if state:
            session.state = state
        return session

    def _homework(self, due, project=False, marks=20):
        hw_type = self.hw_type
        if project:
            hw_type = self.env['grading.assignment.type'].search([('bxi_is_project', '=', True)], limit=1)
        assignment = self.env['op.assignment'].create({
            'name': 'Tsc %s' % ('Project' if project else 'HW'), 'description': 'Do it', 'course_id': self.course.id,
            'batch_id': self.batch.id, 'subject_id': self.maths.id, 'assignment_type': hw_type.id,
            'faculty_id': self.faculty.id, 'issued_date': fields.Datetime.now() - timedelta(days=5),
            'submission_date': due, 'marks': marks, 'allocation_ids': [(6, 0, self.students.ids)]})
        assignment.act_publish()
        return assignment

    def _hand_in(self, assignment, student, when=None):
        line = self.env['op.assignment.sub.line'].create({
            'assignment_id': assignment.id, 'student_id': student.id,
            'submission_date': when or fields.Datetime.now() - timedelta(days=2)})
        line.act_submit()
        return line

    # -- dashboard, classes, notifications ----------------------------------------------

    def test_dashboard(self):
        now = fields.Datetime.now().replace(second=0, microsecond=0)
        live = self._period(now - timedelta(minutes=10))
        later = self._period(now + timedelta(hours=2))
        self.env['bxi.lesson.plan'].create({
            'teacher_id': self.faculty.id, 'subject_id': self.maths.id, 'class_id': self.course.id,
            'batch_id': self.batch.id, 'quarter_id': self.term.id, 'topic': 'Adding integers', 'objective': 'o',
            'activities': 'a', 'resources': 'r', 'assessment_method': 'm', 'start_date': self.today,
            'end_date': self.today, 'plan_date': self.today, 'chapter_id': self.chapter.id})
        self.env['calendar.event'].create({'name': 'Staff Meeting', 'start': now + timedelta(hours=1),
                                           'stop': now + timedelta(minutes=90),
                                           'partner_ids': [(6, 0, self.teacher_user.partner_id.ids)]})
        self.url_open('/api/v1/attendance/sessions/%d/bulk-mark' % live.id,
                      headers=self._headers('tsc_teacher', 'TeacherPass1!'),
                      json={'marks': [{'student_id': s.id, 'status': 'present' if i else 'absent'}
                                      for i, s in enumerate(self.students)]})
        hw = self._homework(fields.Datetime.now() + timedelta(days=2))
        self._hand_in(hw, self.students[1])
        data = self._ok(self._get('/api/v1/teacher/dashboard'))
        cards = data['cards']
        self.assertEqual(cards['classes_today'], 2)
        self.assertEqual(cards['total_students'], 3)
        self.assertEqual(cards['pending_evaluations'], 1)
        self.assertAlmostEqual(cards['avg_attendance'], 66.7)
        classes = [i for i in data['schedule'] if i['kind'] == 'class']
        self.assertEqual([c['id'] for c in classes], [live.id, later.id])
        self.assertEqual(classes[0]['status'], 'in_progress')
        self.assertEqual(classes[1]['status'], 'upcoming')
        self.assertEqual(classes[0]['topic'], 'Adding integers')
        self.assertTrue(classes[0]['attendance_complete'])
        meetings = [i for i in data['schedule'] if i['kind'] == 'meeting']
        self.assertEqual(meetings[0]['title'], 'Staff Meeting')
        actions = {a['key']: a for a in data['quick_actions']}
        self.assertEqual(actions['review_submissions']['badge'], 1)
        self.assertEqual(actions['take_attendance']['badge'], 1)
        other_day = self._ok(self._get('/api/v1/teacher/dashboard?date=%s' % (self.today + timedelta(days=1))))
        self.assertFalse([i for i in other_day['schedule'] if i['kind'] == 'class'])
        self._error(self._get('/api/v1/teacher/dashboard', 'tsc_coord', 'CoordPass1!'), 400, 'missing_teacher_id')
        self.assertEqual(self._ok(self._get('/api/v1/teacher/dashboard?teacher_id=%d' % self.faculty.id,
                                            'tsc_coord', 'CoordPass1!'))['teacher']['id'], self.faculty.id)
        self._error(self._get('/api/v1/teacher/dashboard?teacher_id=%d' % self.faculty.id, 'tsc_other',
                              'OtherPass1!'), 403, 'forbidden')

    def test_my_classes(self):
        now = fields.Datetime.now().replace(second=0, microsecond=0)
        self._period(now + timedelta(minutes=30))
        hw = self._homework(fields.Datetime.now() - timedelta(days=1))
        line = self._hand_in(hw, self.students[0])
        line.write({'marks': 18})
        line.act_accept()
        self._hand_in(hw, self.students[1])
        data = self._ok(self._get('/api/v1/teacher/my-classes'))
        self.assertEqual(len(data['classes']), 1)
        card = data['classes'][0]
        self.assertEqual((card['section']['id'], card['subject']['id']), (self.batch.id, self.maths.id))
        self.assertEqual(card['status'], 'starts_soon')
        self.assertEqual(card['average_pct'], 90.0)
        self.assertEqual(card['average_grade'], 'A+')
        detail = self._ok(self._get('/api/v1/teacher/my-classes/%d?subject_id=%d' % (self.batch.id, self.maths.id)))
        recent = detail['recent_assignments'][0]
        self.assertEqual((recent['submitted'], recent['total'], recent['status']), (2, 3, 'pending_review'))
        students = self._ok(self._get('/api/v1/teacher/my-classes/%d/students?sort=average' % self.batch.id))
        self.assertEqual(students['students'][0]['student']['id'], self.students[0].id)
        self.assertEqual(students['students'][0]['grade'], 'A+')
        found = self._ok(self._get('/api/v1/teacher/my-classes/%d/students?q=tsc1' % self.batch.id))
        self.assertEqual([s['id'] for s in found['students']], [self.students[1].id])
        self._error(self._get('/api/v1/teacher/my-classes/%d' % self.batch_b.id), 403, 'forbidden')

    def test_submissions_review_and_remind(self):
        hw = self._homework(fields.Datetime.now() + timedelta(days=1))
        on_time = self._hand_in(hw, self.students[0])
        late_hw = self._homework(fields.Datetime.now() - timedelta(days=3), project=True)
        late = self._hand_in(late_hw, self.students[1], when=fields.Datetime.now() - timedelta(days=1))
        data = self._ok(self._get('/api/v1/teacher/submissions?section_id=%d' % self.batch.id))
        self.assertEqual(data['summary']['total'], 6)
        self.assertEqual((data['summary']['on_time'], data['summary']['late'], data['summary']['pending']), (1, 1, 4))
        projects = self._ok(self._get('/api/v1/teacher/submissions?kind=project&status=late'))
        self.assertEqual([r['submission_id'] for r in projects['submissions']], [late.id])
        notices = self.env['bxi.notification'].search([('user_id', '=', self.teacher_user.id),
                                                       ('category', '=', 'submission')])
        self.assertEqual(len(notices), 2)
        tabs = self._ok(self._get('/api/v1/notifications?tab=assignments'))['notifications']
        self.assertEqual(tabs[0]['action']['screen'], 'submission_review')

        draft = self._ok(self._post('/api/v1/teacher/submissions/%d/review' % on_time.id,
                                    {'marks': 15, 'comments': 'Good start', 'final': False}))
        # 15 of 20 = 75%: the letter follows the school's grade configuration, if any.
        self.assertEqual((draft['review_state'], draft['marks'], draft['grade']),
                         ('draft', 15.0, self.env['bxi.grade.scale']._bxi_letter(75.0)))
        self.assertEqual(on_time.state, 'submit')
        self._error(self._post('/api/v1/teacher/submissions/%d/review' % on_time.id, {'grade': 'Z'}), 400,
                    'invalid_grade')
        final = self._ok(self._post('/api/v1/teacher/submissions/%d/review' % on_time.id, {'marks': 19}))
        self.assertEqual((final['review_state'], final['marks'], final['grade'], final['comments']),
                         ('reviewed', 19.0, 'A+', 'Good start'))
        counts = self._ok(self._get('/api/v1/notifications/counts'))['quick_actions']
        self.assertEqual((counts['submissions_to_review'], counts['reviewed_today']), (1, 1))

        reminded = self._ok(self._post('/api/v1/assignments/%d/remind' % hw.id))
        self.assertEqual({r['id'] for r in reminded['reminded']}, set((self.students - self.students[0]).ids))
        again = self._ok(self._post('/api/v1/assignments/%d/remind' % hw.id))
        self.assertFalse(again['reminded'])
        self.assertEqual(len(again['already_reminded_today']), 2)
        self._error(self._post('/api/v1/assignments/%d/remind' % hw.id, login='tsc_other', password='OtherPass1!'),
                    403, 'forbidden')

    def test_reports_exams_and_performance(self):
        hw = self._homework(fields.Datetime.now() - timedelta(days=1))
        for student, marks in zip(self.students, (18, 10, 6)):
            line = self._hand_in(hw, student)
            line.write({'marks': marks})
            line.act_accept()
        exam_type = self.env['op.exam.type'].create({'name': 'Tsc Unit', 'code': 'TSC-U'})
        now = fields.Datetime.now()
        session = self.env['op.exam.session'].create({
            'name': 'Tsc UT', 'exam_code': 'TSC-UT', 'course_id': self.course.id, 'batch_id': self.batch.id,
            'exam_type': exam_type.id, 'start_date': self.today - timedelta(days=5),
            'end_date': self.today + timedelta(days=5)})
        paper = self.env['op.exam'].create({
            'name': 'Tsc Maths UT', 'exam_code': 'TSC-UT-M', 'session_id': session.id, 'subject_id': self.maths.id,
            'start_time': now - timedelta(days=1, hours=3), 'end_time': now - timedelta(days=1, hours=1),
            'total_marks': 50, 'min_marks': 17, 'responsible_id': [(6, 0, self.faculty.ids)]})
        paper.attendees_line.unlink()
        # Before any marks, the whole section is listed as not evaluated.
        detail = self._ok(self._get('/api/v1/teacher/exam-management/exams/%d' % paper.id))
        self.assertEqual(len(detail['students']), 3)
        self.assertFalse(any(s['evaluated'] for s in detail['students']))
        self.assertEqual(detail['evaluation']['pending'], 3)
        self.env['op.exam.attendees'].create([{'exam_id': paper.id, 'student_id': s.id, 'course_id': self.course.id,
                                               'batch_id': self.batch.id, 'marks': m, 'status': 'present'}
                                              for s, m in zip(self.students, (45, 30, 10))])
        paper.state = 'held'
        self._error(self._get('/api/v1/teacher/exam-management?status=bogus'), 400, 'invalid_status')
        listing = self._ok(self._get('/api/v1/teacher/exam-management'))
        self.assertEqual(listing['overview']['to_evaluate'], 1)
        self.assertEqual(listing['exams'][0]['id'], paper.id)
        paper.state = 'result_updated'
        detail = self._ok(self._get('/api/v1/teacher/exam-management/exams/%d' % paper.id))
        summary = detail['result_summary']
        self.assertEqual((summary['highest'], summary['lowest'], summary['passed'], summary['failed']), (45, 10, 2, 1))
        self.assertAlmostEqual(summary['average_pct'], 56.7)

        report = self._ok(self._get('/api/v1/teacher/reports/instant?section_id=%d&subject_id=%d'
                                    % (self.batch.id, self.maths.id)))
        self.assertEqual(report['assignments']['submitted'], 3)
        self.assertEqual(report['exams']['exams'], 1)
        self.assertEqual(report['exams']['highest_pct'], 90.0)
        self.assertEqual(report['overall']['top'][0]['student']['id'], self.students[0].id)
        self.assertEqual(report['overall']['needs_attention'][0]['student']['id'], self.students[2].id)
        pdf = self._get('/api/v1/teacher/reports/instant/pdf?section_id=%d' % self.batch.id)
        # Tests render reports as HTML (no wkhtmltopdf): check the file name and its text.
        self.assertEqual(pdf.status_code, 200, pdf.text[:300])
        self.assertIn('.pdf', pdf.headers['Content-Disposition'])
        self.assertIn(b'Instant Report', pdf.content)
        wise = self._ok(self._get('/api/v1/teacher/reports/instant/assignment-wise?section_id=%d' % self.batch.id))
        self.assertEqual(wise['assignments'][0]['average_pct'], 56.7)
        subjects = self._ok(self._get('/api/v1/teacher/reports/instant/subject-analysis?section_id=%d'
                                      % self.batch.id))
        self.assertEqual(subjects['subjects'][0]['subject']['id'], self.maths.id)
        self._ok(self._get('/api/v1/teacher/reports/instant/attendance-monthly?section_id=%d' % self.batch.id))
        self._error(self._get('/api/v1/teacher/reports/instant?section_id=%d' % self.batch_b.id), 403, 'forbidden')

        perf = self._ok(self._get('/api/v1/teacher/performance?section_id=%d&subject_id=%d'
                                  % (self.batch.id, self.maths.id)))
        self.assertEqual(perf['performers']['top']['count'], 1)
        self.assertEqual(perf['performers']['low']['count'], 1)
        self.assertTrue(any(s['type'] == 'remedial' for s in perf['suggestions']))
        rows = self._ok(self._get('/api/v1/teacher/performance/students?section_id=%d&band=low' % self.batch.id))
        self.assertEqual([r['student']['id'] for r in rows['students']], [self.students[2].id])

    def test_report_screens_figures(self):
        """Instant Report, Exam Management and the Performance / Data Driven
        dashboards: the figures the screens show."""
        hw = self._homework(fields.Datetime.now() - timedelta(days=1))
        for student, marks in zip(self.students, (18, 10, 6)):
            line = self._hand_in(hw, student)
            line.write({'marks': marks})
            line.act_accept()
        live = self._period(fields.Datetime.now().replace(second=0, microsecond=0) - timedelta(hours=1))
        self.url_open('/api/v1/attendance/sessions/%d/bulk-mark' % live.id,
                      headers=self._headers('tsc_teacher', 'TeacherPass1!'),
                      json={'marks': [{'student_id': s.id, 'status': 'absent' if i == 2 else 'present'}
                                      for i, s in enumerate(self.students)]})
        exam_type = self.env['op.exam.type'].create({'name': 'Tsc Unit', 'code': 'TSC-U'})
        now = fields.Datetime.now()
        session = self.env['op.exam.session'].create({
            'name': 'Tsc UT', 'exam_code': 'TSC-UT', 'course_id': self.course.id, 'batch_id': self.batch.id,
            'exam_type': exam_type.id, 'start_date': self.today - timedelta(days=10),
            'end_date': self.today + timedelta(days=5)})
        papers = []
        for n, (days, marks) in enumerate(((6, (20, 15, 10)), (1, (45, 30, 10)))):
            paper = self.env['op.exam'].create({
                'name': 'Tsc Maths UT %d' % n, 'exam_code': 'TSC-UT-M%d' % n, 'session_id': session.id,
                'subject_id': self.maths.id, 'start_time': now - timedelta(days=days, hours=3),
                'end_time': now - timedelta(days=days, hours=1), 'total_marks': 50, 'min_marks': 17,
                'responsible_id': [(6, 0, self.faculty.ids)]})
            paper.attendees_line.unlink()
            self.env['op.exam.attendees'].create([{'exam_id': paper.id, 'student_id': s.id,
                                                   'course_id': self.course.id, 'batch_id': self.batch.id,
                                                   'marks': m, 'status': 'present'}
                                                  for s, m in zip(self.students, marks)])
            paper.state = 'result_updated'
            papers.append(paper)
        chapter_2 = self.env['bxi.syllabus.chapter'].create({
            'name': 'Fractions', 'code': 'Ch 2', 'sequence': 2, 'class_id': self.course.id,
            'subject_id': self.maths.id, 'academic_year_id': self.year.id})
        Progress = self.env['bxi.syllabus.progress']
        for chapter, vals in ((self.chapter, {'state': 'done', 'end_date': self.today - timedelta(days=3)}),
                              (chapter_2, {'state': 'in_progress', 'end_date': self.today - timedelta(days=1)})):
            row = Progress.search([('chapter_id', '=', chapter.id), ('batch_id', '=', self.batch.id)]) or \
                Progress.create({'chapter_id': chapter.id, 'batch_id': self.batch.id})
            row.write(vals)
        Progress.search([('batch_id', '=', self.batch.id),
                         ('chapter_id', 'not in', (self.chapter | chapter_2).ids)]).unlink()
        query = '?section_id=%d&subject_id=%d' % (self.batch.id, self.maths.id)

        classes = self._ok(self._get('/api/v1/teacher/classes'))['classes']
        self.assertEqual(classes[0]['label'], 'Tsc Class 7 Tsc 7 A')
        # Coordinators fill the same dropdowns for a teacher with ?teacher_id.
        theirs = self._ok(self._get('/api/v1/teacher/classes?teacher_id=%d' % self.faculty.id, 'tsc_coord',
                                    'CoordPass1!'))['classes']
        self.assertEqual([(c['section']['id'], [s['id'] for s in c['subjects']]) for c in theirs],
                         [(self.batch.id, [self.maths.id])])
        self._error(self._get('/api/v1/teacher/classes', 'tsc_coord', 'CoordPass1!'), 403, 'not_a_teacher')
        self._error(self._get('/api/v1/teacher/classes?teacher_id=%d' % self.other_faculty.id), 403, 'forbidden')
        # The roster, timetable and today's periods take ?teacher_id the same way.
        coord = ('tsc_coord', 'CoordPass1!')
        roster = self._ok(self._get('/api/v1/teacher/classes/%d/students?teacher_id=%d'
                                    % (self.batch.id, self.faculty.id), *coord))
        self.assertEqual(roster['section']['id'], self.batch.id)
        self.assertEqual(len(roster['students']), 3)
        self._error(self._get('/api/v1/teacher/classes/%d/students' % self.batch.id, *coord), 403, 'not_a_teacher')
        self._error(self._get('/api/v1/teacher/classes/%d/students?teacher_id=%d'
                              % (self.batch.id, self.other_faculty.id), *coord), 403, 'forbidden')
        self.assertIn('periods', self._ok(self._get('/api/v1/teacher/timetable?teacher_id=%d' % self.faculty.id,
                                                    *coord)))
        self.assertIn('periods', self._ok(self._get('/api/v1/teacher/today?teacher_id=%d' % self.faculty.id,
                                                    *coord)))
        self._error(self._get('/api/v1/teacher/today', *coord), 403, 'not_a_teacher')
        self._error(self._get('/api/v1/teacher/timetable?teacher_id=%d' % self.other_faculty.id), 403, 'forbidden')
        self._error(self._get('/api/v1/teacher/today?teacher_id=abc', *coord), 400, 'invalid_teacher_id')

        report = self._ok(self._get('/api/v1/teacher/reports/instant' + query))
        self.assertEqual(report['section_label'], 'Tsc Class 7 Tsc 7 A')
        self.assertEqual((report['summary']['students'], report['summary']['reports_generated_label']),
                         (3, 'Real-Time'))
        attendance = report['attendance']
        self.assertEqual((attendance['highest_pct'], attendance['lowest_pct']), (100.0, 0.0))
        self.assertAlmostEqual(attendance['average_pct'], 66.7)
        self.assertEqual(report['exams']['conducted'], 2)
        self.assertEqual(report['exams']['improvement_trend']['key'], 'improving')
        self.assertEqual(sum(report['overall']['bands'].values()), 3)
        self.assertIn('evaluated', report['projects'])
        as_on = self._ok(self._get('/api/v1/teacher/reports/instant' + query + '&date=%s'
                                   % self.today.strftime('%d/%m/%Y')))
        self.assertEqual(as_on['date_to'], str(self.today))
        self._error(self._get('/api/v1/teacher/reports/instant' + query + '&date=31/31/2026'), 400, 'invalid_date')

        listing = self._ok(self._get('/api/v1/teacher/exam-management' + query))
        self.assertEqual((listing['overview']['completed'], listing['overview']['pending_evaluation']), (2, 0))
        self.assertEqual({(e['status_label'], e['mode']) for e in listing['exams']}, {('Completed', 'written')})
        detail = self._ok(self._get('/api/v1/teacher/exam-management/exams/%d' % papers[1].id))
        self.assertEqual((detail['exam']['duration_minutes'], detail['exam']['mode_label']), (120, 'Written'))
        self.assertEqual(detail['trend']['performance']['key'], 'improving')
        self.assertEqual({s['evaluation_label'] for s in detail['students']}, {'Evaluated'})

        perf = self._ok(self._get('/api/v1/teacher/performance' + query))
        analysis = perf['assessment_analysis']
        self.assertEqual(analysis['conducted'], 2)
        self.assertEqual((analysis['highest']['score'], analysis['highest']['out_of']), (45, 50))
        self.assertEqual((analysis['lowest']['score'], analysis['lowest']['out_of']), (10, 50))
        self.assertEqual((perf['attendance_insights']['regular'], perf['attendance_insights']['irregular']), (2, 1))
        syllabus = perf['syllabus']
        self.assertEqual((syllabus['planned'], syllabus['completed'], syllabus['pending']), (2, 1, 1))
        self.assertEqual([c['name'] for c in syllabus['delayed']], ['Fractions'])
        self.assertEqual(syllabus['alert'], 'Delayed Topics Alert: Fractions')
        insights = perf['insights']
        self.assertEqual(insights['top_performers'] + insights['average_performers'] + insights['low_performers'], 3)
        self.assertIn('1 chapter(s) behind schedule', perf['observations'])

    # -- AI assistant ---------------------------------------------------------------------

    def test_ai_chat_and_library(self):
        calls = self._ai(['Here is a plan:\n# Fractions\n- Warm-up quiz', {
            'topic': 'Fractions', 'objective': 'Add fractions', 'activities': 'Pair work', 'resources': 'Board',
            'assessment_method': 'Exit ticket', 'recall_questions': ['What is a numerator?'],
            'class_work': ['Worksheet 1'], 'home_work': ['Ex 2.1'], 'teaching_aids': ['Fraction strips']}])
        chat = self._ok(self._post('/api/v1/teacher/ai/conversations', {
            'kind': 'lesson_plan', 'class_id': self.course.id, 'subject_id': self.maths.id,
            'message': 'Plan a lesson on adding fractions with unlike denominators for my class',
            'attachments': [{'name': 'board.png', 'data': PNG, 'mimetype': 'image/png'}]}), 201)
        self.assertEqual(chat['title'][:20], 'Plan a lesson on add')
        self.assertEqual([m['role'] for m in chat['messages']], ['user', 'assistant'])
        self.assertEqual(chat['messages'][0]['files'][0]['name'], 'board.png')
        user_turn = calls[0][-1]['content']
        self.assertEqual(user_turn[1]['type'], 'image_url', 'The photo goes to the AI as an image.')
        answer_id = chat['messages'][1]['id']
        saved = self._ok(self._post('/api/v1/teacher/ai/messages/%d/save' % answer_id, {'as': 'lesson_plan'}), 201)
        plan = self.env['bxi.lesson.plan'].browse(saved['record']['id'])
        self.assertEqual((plan.topic, plan.state, plan.teacher_id), ('Fractions', 'pending', self.faculty))
        self.assertEqual(len(plan.line_ids), 4)
        note = self._ok(self._post('/api/v1/teacher/ai/messages/%d/save' % answer_id, {'as': 'note'}), 201)
        self.assertIn('<h2>Fractions</h2>', self.env['bxi.study.note'].browse(note['record']['id']).content)
        library = self._ok(self._get('/api/v1/teacher/ai/library'))
        self.assertEqual({i['kind'] for i in library['items']}, {'lesson_plan', 'note'})

        project = self._ok(self._post('/api/v1/teacher/ai/projects', {'name': 'Term 2'}), 201)
        self._ok(self._post('/api/v1/teacher/ai/conversations/%d/move' % chat['id'], {'project_id': project['id']}))
        self._ok(self._post('/api/v1/teacher/ai/conversations/%d/rename' % chat['id'], {'title': 'Fractions plan'}))
        found = self._ok(self._get('/api/v1/teacher/ai/conversations?q=numerator'))
        self.assertFalse(found['conversations'])
        found = self._ok(self._get('/api/v1/teacher/ai/conversations?q=Warm-up&project_id=%d' % project['id']))
        self.assertEqual(found['conversations'][0]['title'], 'Fractions plan')
        self._ok(self._post('/api/v1/teacher/ai/conversations/%d/archive' % chat['id']))
        self.assertFalse(self._ok(self._get('/api/v1/teacher/ai/conversations'))['conversations'])
        self.assertTrue(self._ok(self._get('/api/v1/teacher/ai/conversations?archived=1'))['conversations'])
        self._error(self._get('/api/v1/teacher/ai/conversations/%d' % chat['id'], 'tsc_other', 'OtherPass1!'),
                    404, 'not_found')
        self._ok(self._post('/api/v1/teacher/ai/conversations/%d/delete' % chat['id']))
        self.assertTrue(plan.exists(), 'Deleting the chat keeps what was saved from it.')

    def test_ai_failure_keeps_nothing(self):
        self._ai([UserError('AI is not configured.')])
        chat = self._ok(self._post('/api/v1/teacher/ai/conversations', {}), 201)
        self._error(self._post('/api/v1/teacher/ai/conversations/%d/messages' % chat['id'], {'message': 'Hi'}),
                    502, 'ai_error')
        self.assertFalse(self.env['bxi.ai.message'].search([('conversation_id', '=', chat['id'])]))
        self._error(self._post('/api/v1/teacher/assignment-generator', {
            'class_id': self.course.id, 'subject_id': self.maths.id, 'topic': 'Integers',
            'question_counts': {'mcq': 1}}), 502, 'ai_error')
        self.assertFalse(self.env['bxi.exam'].search([('bxi_generator', '=', True)]))

    def test_ai_save_checks_before_asking_the_ai(self):
        calls = self._ai(['Warm-up: 3 quick questions on integers.'])
        chat = self._ok(self._post('/api/v1/teacher/ai/conversations', {
            'class_id': self.course.id, 'subject_id': self.maths.id, 'message': 'Warm-up ideas'}), 201)
        answer_id = chat['messages'][1]['id']
        other_course = self.env['op.course'].create({'name': 'Tsc Class 9', 'code': 'TSC-9'})
        self._error(self._post('/api/v1/teacher/ai/messages/%d/save' % answer_id, {
            'as': 'note', 'class_id': other_course.id, 'subject_id': self.maths.id}), 403, 'not_your_subject')
        self._error(self._post('/api/v1/teacher/ai/messages/%d/save' % answer_id, {
            'as': 'lesson_plan', 'class_id': self.course.id, 'subject_id': self.maths.id,
            'start_date': '2099-01-05', 'end_date': '2099-01-06'}), 400, 'no_quarter')
        self.assertEqual(len(calls), 1, 'No AI call is made for a request that is refused.')
        self.assertFalse(self.env['bxi.ai.library.item'].search([('message_id', '=', answer_id)]))

    def test_ai_timeout_and_damaged_picture(self):
        self._ai([BxiAiTimeoutError('The AI service took too long to respond. Please try again.')])
        chat = self._ok(self._post('/api/v1/teacher/ai/conversations', {}), 201)
        self._error(self._post('/api/v1/teacher/ai/conversations/%d/messages' % chat['id'], {'message': 'Hi'}),
                    504, 'ai_timeout')
        self._error(self._post('/api/v1/teacher/assignment-generator', {
            'class_id': self.course.id, 'subject_id': self.maths.id, 'topic': 'Integers',
            'question_counts': {'mcq': 1, 'short_answer': 1}}), 504, 'ai_timeout')
        self.assertFalse(self.env['bxi.exam'].search([('bxi_generator', '=', True)]))
        # A damaged picture (a chunk running past the end of the file, which
        # makes Odoo fail while saving it) is refused before anything is saved.
        cut = base64.b64encode(bytes.fromhex(
            '89504e470d0a1a0a0000000d4948445200000001000000010806000000'
            '1f15c4890000000d49444154789c6360f8cfc0f01f0005000201e2213ad70000000049454e44ae426082')).decode()
        self._error(self._post('/api/v1/teacher/ai/conversations/%d/messages' % chat['id'], {
            'message': 'Look', 'attachments': [{'name': 'cut.png', 'data': cut, 'mimetype': 'image/png'}]}),
            400, 'invalid_image')
        self.assertFalse(self.env['bxi.ai.message'].search([('conversation_id', '=', chat['id'])]))
        self._error(self._post('/api/v1/teacher/visual-content', {
            'title': 'Cut', 'class_id': self.course.id, 'subject_id': self.maths.id, 'content_type': 'diagram',
            'attachments': [{'name': 'cut.png', 'data': cut, 'mimetype': 'image/png'}]}), 400, 'invalid_image')

    # -- Assignment Generator -----------------------------------------------------------------

    def _generated(self, **extra):
        self._ai([[
            {'question_type': 'mcq', 'question_text': 'Which is negative?', 'options': [
                {'option_text': '-3', 'is_correct': True}, {'option_text': '3', 'is_correct': False}]},
            {'question_type': 'short_answer', 'question_text': 'Define an integer.',
             'sample_answer_keywords': 'whole number'},
            {'question_type': 'case_based', 'passage': 'A lift goes down 3 floors...',
             'question_text': 'Where is it now?', 'sample_answer_keywords': '-3'},
        ], 'The material covers integers.', {'reply': 'Made it harder.', 'questions': [
            {'question_type': 'true_false', 'question_text': '-5 < -2', 'answer': True},
            {'question_type': 'long_answer', 'question_text': 'Explain the number line.',
             'sample_answer_keywords': 'order'}]}])
        body = dict({'class_id': self.course.id, 'subject_id': self.maths.id, 'topic': 'Integers',
                     'chapter_id': self.chapter.id, 'question_counts': {'mcq': 1, 'short_answer': 1, 'case_based': 1},
                     'total_marks': 20, 'difficulty': 'hard', 'section_ids': [self.batch.id],
                     'due_date': fields.Datetime.to_string(fields.Datetime.now() + timedelta(days=3)),
                     'attachments': [{'name': 'notes.txt', 'data': base64.b64encode(b'Integers: ...').decode(),
                                      'mimetype': 'text/plain'}]}, **extra)
        return self._ok(self._post('/api/v1/teacher/assignment-generator', body), 201)

    def test_assignment_generator(self):
        draft = self._generated()
        self.assertEqual(draft['summary']['question_count'], 3)
        self.assertEqual(draft['summary']['total_marks'], 20)
        self.assertEqual(draft['summary']['reference_summary'], 'The material covers integers.')
        self.assertEqual(draft['questions'][2]['passage'], 'A lift goes down 3 floors...')
        exam = self.env['bxi.exam'].browse(draft['id'])
        first, second = exam.question_ids[:2]
        dup = self._ok(self._post('/api/v1/assessments/questions/%d/duplicate' % first.id), 201)
        self.assertEqual(exam.question_ids.sorted('sequence')[1].id, dup['id'])
        rest = (exam.question_ids - first - second).filtered(lambda q: q.id != dup['id'])
        order = [second.id, dup['id'], first.id] + rest.ids
        self._error(self._post('/api/v1/teacher/assignment-generator/%d/reorder' % exam.id,
                               {'question_ids': order[:-1]}), 400, 'invalid_question_ids')
        moved = self._ok(self._post('/api/v1/teacher/assignment-generator/%d/reorder' % exam.id,
                                    {'question_ids': order}))
        self.assertEqual([q['id'] for q in moved['questions']], order)
        self._ok(self._post('/api/v1/teacher/assignment-generator/%d/update' % exam.id, {'total_marks': 30}))
        self.assertEqual(exam.total_marks, 30)
        refined = self._ok(self._post('/api/v1/teacher/assignment-generator/%d/refine' % exam.id,
                                      {'instruction': 'Make it harder'}))
        self.assertEqual(refined['reply'], 'Made it harder.')
        self.assertEqual([q['question_type'] for q in refined['questions']], ['true_false', 'long_answer'])
        self.assertEqual(refined['summary']['total_marks'], 30)
        self.assertEqual([m['role'] for m in refined['chat']], ['user', 'assistant'])
        template = self._ok(self._post('/api/v1/teacher/assignment-generator/%d/save-template' % exam.id,
                                       {'name': 'Integers drill'}), 201)
        self.assertEqual(self._ok(self._get('/api/v1/teacher/assignment-templates'))['templates'][0]['id'],
                         template['id'])
        published = self._ok(self._post('/api/v1/teacher/assignment-generator/%d/publish' % exam.id))
        self.assertEqual(published['published_as'], 'homework')
        homework = exam.bxi_assignment_ids
        self.assertEqual((homework.batch_id, homework.marks, homework.state), (self.batch, 30, 'publish'))
        paper = self.env['ir.attachment'].search([('res_model', '=', 'op.assignment'), ('res_id', '=', homework.id)])
        self.assertEqual(len(paper), 1)
        self.assertTrue(paper.name.endswith('.pdf'))
        self.assertIn(b'Total Marks: <strong>30</strong>', paper.raw)
        self._error(self._post('/api/v1/teacher/assignment-generator/%d/refine' % exam.id, {'instruction': 'x'}),
                    400, 'already_published')
        new = self._ok(self._post('/api/v1/teacher/assignment-templates/%d/use' % template['id'],
                                  {'section_ids': [self.batch.id]}), 201)
        self.assertEqual(len(new['questions']), 2)

    def test_practice_test_publishes_an_online_test(self):
        draft = self._generated(assignment_type='practice_test', question_counts={'mcq': 1})
        exam = self.env['bxi.exam'].browse(draft['id'])
        exam.question_ids[1:].unlink()
        self._ok(self._post('/api/v1/teacher/assignment-generator/%d/publish' % exam.id))
        self.assertEqual(exam.state, 'published')
        session = self.env['bxi.assessment.session'].search([('exam_id', '=', exam.id)])
        self.assertEqual(session.student_ids, self.students)
        self._error(self._post('/api/v1/teacher/assignment-generator', {
            'class_id': self.course.id, 'subject_id': self.maths.id, 'topic': 'x',
            'question_counts': {'essay': 1}}), 400, 'invalid_question_counts')

    # -- notes, visual content, curriculum ---------------------------------------------------

    def test_auto_notes(self):
        self._ai([{'title': 'Integers', 'summary': 'Whole numbers and negatives.',
                   'key_points': ['Zero is neither', 'Number line'],
                   'content_html': '<h2>Integers</h2><p>Body</p>'},
                  {'title': 'Integers 2', 'summary': 'Again.', 'key_points': ['One'], 'content_html': '<p>New</p>'}])
        period = self._period(fields.Datetime.now() - timedelta(hours=3))
        note = self._ok(self._post('/api/v1/teacher/notes/generate', {
            'class_id': self.course.id, 'subject_id': self.maths.id, 'topic': 'Integers', 'format_style': 'bullet',
            'session_id': period.id, 'syllabus_chapter_id': self.chapter.id, 'visible_to_students': False}), 201)
        self.assertEqual((note['state'], note['source'], note['approved']), ('draft', 'ai', False))
        self.assertEqual(note['lecture']['id'], period.id)
        self.assertEqual(note['key_points'], ['Zero is neither', 'Number line'])
        again = self._ok(self._post('/api/v1/notes/%d/regenerate' % note['id'], {'format_style': 'qa'}))
        self.assertEqual((again['summary'], again['title']), ('Again.', 'Integers'))
        approved = self._ok(self._post('/api/v1/notes/%d/approve' % note['id']))
        self.assertTrue(approved['approved'])
        edited = self._ok(self._post('/api/v1/notes/%d/update' % note['id'], {'summary': 'Changed'}))
        self.assertFalse(edited['approved'], 'Editing the text needs a new approval.')
        published = self._ok(self._post('/api/v1/notes/%d/publish' % note['id']))
        self.assertTrue(published['approved'])
        student_notes = self._ok(self._get('/api/v1/notes?student_id=%d' % self.students[0].id, 'tsc_parent',
                                           'ParentPass1!'))
        self.assertFalse(student_notes['recent'] + student_notes['today'], 'Hidden from students.')
        self._ok(self._post('/api/v1/notes/%d/update' % note['id'], {'visible_to_students': True}))
        student_notes = self._ok(self._get('/api/v1/notes?student_id=%d' % self.students[0].id, 'tsc_parent',
                                           'ParentPass1!'))
        self.assertEqual(len(student_notes['recent'] + student_notes['today']), 1)
        docx = self._get('/api/v1/notes/%d/download?format=docx' % note['id'])
        self.assertEqual(docx.status_code, 200)
        self.assertIn(b'Changed', zipfile.ZipFile(io.BytesIO(docx.content)).read('word/document.xml'))
        other = self._period(fields.Datetime.now() - timedelta(hours=1))
        other.faculty_id = self.other_faculty
        self._error(self._post('/api/v1/notes/%d/update' % note['id'], {'session_id': other.id}), 400,
                    'invalid_session_id')

    def test_visual_content(self):
        created = self._ok(self._post('/api/v1/teacher/visual-content', {
            'title': 'Number line', 'class_id': self.course.id, 'subject_id': self.maths.id,
            'section_ids': [self.batch.id], 'chapter_id': self.chapter.id, 'content_type': 'diagram',
            'attachments': [{'name': 'line.png', 'data': PNG, 'mimetype': 'image/png'}],
            'labels': [{'text': 'Zero', 'x': 50, 'y': 50}, {'text': 'Negatives', 'x': 20, 'y': 50}],
            'interactions': {'zoom': True, 'show_labels': False, 'step_through': True}, 'mode': 'interactive'}), 201)
        self.assertEqual(created['source']['kind'], 'file')
        self.assertEqual(len(created['labels']), 2)
        self.assertFalse(created['interactions']['show_labels'])
        content_id = created['id']
        self.assertFalse(self._ok(self._get('/api/v1/student/visual-content?student_id=%d' % self.students[0].id,
                                            'tsc_parent', 'ParentPass1!'))['visual_content'])
        self._ok(self._post('/api/v1/teacher/visual-content/%d/publish' % content_id))
        seen = self._ok(self._get('/api/v1/student/visual-content?student_id=%d' % self.students[0].id,
                                  'tsc_parent', 'ParentPass1!'))
        self.assertEqual(seen['visual_content'][0]['id'], content_id)
        file_resp = self._get('/api/v1/visual-content/%d/file' % content_id, 'tsc_parent', 'ParentPass1!')
        self.assertEqual(file_resp.status_code, 200)
        self._error(self._post('/api/v1/teacher/visual-content/%d/update' % content_id, {'title': 'x'},
                               'tsc_other', 'OtherPass1!'), 403, 'forbidden')
        self._error(self._post('/api/v1/teacher/visual-content/%d/update' % content_id,
                               {'labels': [{'text': 'Bad', 'x': 150, 'y': 0}]}), 400, 'validation_error')
        updated = self._ok(self._post('/api/v1/teacher/visual-content/%d/update' % content_id,
                                      {'url': 'https://example.com/sim', 'remove_file': True}))
        self.assertEqual(updated['source'], {'kind': 'url', 'url': 'https://example.com/sim', 'file': None})

    def test_curriculum_cards(self):
        board = self.env['bxi.board'].create({'name': 'Tsc CBSE'})
        curriculum = self.env['bxi.curriculum'].create({'name': 'Tsc CBSE 2026', 'board_id': board.id,
                                                        'description': 'x', 'class_ids': [(6, 0, self.course.ids)]})
        empty = self._ok(self._get('/api/v1/teacher/curriculum'))
        self.assertEqual(len(empty['cards']), 1)
        self.assertFalse(empty['cards'][0]['has_details'])
        self.assertEqual(empty['cards'][0]['topics'][0]['name'], 'Integers')
        self._error(self._post('/api/v1/academic/curriculum-subjects', {'curriculum_id': curriculum.id}), 403,
                    'forbidden')
        card = self._ok(self._post('/api/v1/academic/curriculum-subjects', {
            'curriculum_id': curriculum.id, 'class_id': self.course.id, 'subject_id': self.maths.id,
            'academic_year_id': self.year.id, 'code': '041', 'exam_duration': 180, 'total_marks': 80,
            'exam_date': '2027-03-10'}, 'tsc_coord', 'CoordPass1!'), 201)
        cards = self._ok(self._get('/api/v1/teacher/curriculum'))['cards']
        self.assertEqual(len(cards), 1)
        self.assertEqual((cards[0]['code'], cards[0]['total_time_label'], cards[0]['total_marks']),
                         ('041', '3 Hours', 80))
        xlsx = self._get('/api/v1/teacher/curriculum/export?format=xlsx')
        self.assertEqual(xlsx.status_code, 200)
        self.assertTrue(xlsx.content.startswith(b'PK'))
        pdf = self._get('/api/v1/teacher/curriculum/export')
        self.assertEqual(pdf.status_code, 200, pdf.text[:300])
        self.assertIn('.pdf', pdf.headers['Content-Disposition'])
        self.assertIn(b'041', pdf.content)
        self._error(self._post('/api/v1/academic/curriculum-subjects/%d/update' % card['id'],
                               {'theory_marks': 90}, 'tsc_coord', 'CoordPass1!'), 400, 'validation_error')
        self._ok(self._post('/api/v1/academic/curriculum-subjects/%d/delete' % card['id'], {}, 'tsc_coord',
                            'CoordPass1!'))

    def test_assessment_hub(self):
        hub = self._ok(self._get('/api/v1/teacher/assessment-hub'))
        self.assertEqual([t['key'] for t in hub['tiles']], [
            'assignment_generator', 'submissions', 'instant_report', 'exam_management', 'performance'])

    # -- 2026-12-08 screen gaps ------------------------------------------------------------

    def test_my_classes_badges_room_search_and_student_filters(self):
        upcoming = self.env['op.batch'].create({
            'name': 'Tsc 7 C', 'code': 'TSC-7C', 'course_id': self.course.id,
            'start_date': self.today + timedelta(days=30), 'end_date': '2032-12-31'})
        timetable = self.env['bxi.timetable'].create({'course_id': self.course.id, 'batch_id': upcoming.id})
        self.env['bxi.timetable.line'].create({'timetable_id': timetable.id, 'day': 'tuesday',
                                              'timing_id': self.timing.id, 'subject_id': self.maths.id,
                                              'teacher_id': self.faculty.id})
        room = self.env['op.classroom'].create({'name': 'Room 301', 'code': 'TSC-301', 'capacity': 40})
        self._period(fields.Datetime.now() - timedelta(days=2)).classroom_id = room
        hw = self._homework(fields.Datetime.now() + timedelta(days=1))
        hw.write({'name': 'Quadratic Equations Practice', 'bxi_chapter': 'Chapter 4 - Exercise 4.2'})
        self.students[0].email = 'tsc0@school.test'
        line = self._hand_in(hw, self.students[0])
        line.write({'marks': 19})
        line.act_accept()

        data = self._ok(self._get('/api/v1/teacher/my-classes'))
        cards = {c['section']['id']: c for c in data['classes']}
        self.assertEqual((cards[self.batch.id]['section_status'], cards[upcoming.id]['section_status']),
                         ('active', 'upcoming'))
        self.assertEqual(cards[upcoming.id]['section_status_label'], 'Upcoming')
        self.assertEqual(cards[upcoming.id]['start_date'], str(upcoming.start_date))
        self.assertEqual(cards[self.batch.id]['room'], {'id': room.id, 'name': 'Room 301'})
        self.assertEqual((cards[self.batch.id]['average_pct'], cards[self.batch.id]['average_score']), (95.0, 9.5))
        # Past its end date but still with students: still active.
        self.batch.end_date = self.today - timedelta(days=10)
        cards = {c['section']['id']: c for c in self._ok(self._get('/api/v1/teacher/my-classes'))['classes']}
        self.assertEqual(cards[self.batch.id]['section_status'], 'active')
        self.batch.end_date = '2032-12-31'
        only = self._ok(self._get('/api/v1/teacher/my-classes?section_status=upcoming'))['classes']
        self.assertEqual([c['section']['id'] for c in only], [upcoming.id])
        self._error(self._get('/api/v1/teacher/my-classes?section_status=soon'), 400, 'invalid_section_status')
        found = self._ok(self._get('/api/v1/teacher/my-classes?q=quadratic'))['classes']
        self.assertEqual([c['section']['id'] for c in found], [self.batch.id])
        self.assertEqual(found[0]['matching_assignments'][0]['id'], hw.id)

        detail = self._ok(self._get('/api/v1/teacher/my-classes/%d?subject_id=%d' % (self.batch.id, self.maths.id)))
        self.assertEqual(detail['recent_assignments'][0]['chapter'], 'Chapter 4 - Exercise 4.2')
        view_all = detail['all_assignments']
        listed = self._ok(self._get('%s?batch_id=%d&subject_id=%d' % (
            view_all['path'], view_all['query']['batch_id'], view_all['query']['subject_id'])))
        self.assertEqual([a['id'] for a in listed['assignments']], [hw.id])
        self.assertEqual(listed['assignments'][0]['chapter_label'], 'Chapter 4 - Exercise 4.2')
        # The exercise apart from the chapter: "Chapter 4 · Exercise 4.2".
        hw.write({'bxi_chapter': 'Chapter 4', 'bxi_exercise': 'Exercise 4.2'})
        detail = self._ok(self._get('/api/v1/teacher/my-classes/%d?subject_id=%d' % (self.batch.id, self.maths.id)))
        recent = detail['recent_assignments'][0]
        self.assertEqual((recent['exercise'], recent['chapter_label']), ('Exercise 4.2', 'Chapter 4 · Exercise 4.2'))
        resp = self._post('/api/v1/assignments/%d/update' % hw.id, {'exercise': 'Exercise 4.3'})
        self.assertEqual(resp.status_code, 200, resp.text)
        self.assertEqual(hw.bxi_exercise, 'Exercise 4.3')
        self.assertEqual(self._ok(self._get('/api/v1/assignments?section_id=%d' % upcoming.id))['assignments'], [])

        url = '/api/v1/teacher/my-classes/%d/students' % self.batch.id
        rows = self._ok(self._get(url))['students']
        first = next(r for r in rows if r['id'] == self.students[0].id)
        self.assertEqual((first['email'], first['average_score']), ('tsc0@school.test', 9.5))
        self.assertEqual(first['profile_path'], '/api/v1/students/%d/profile' % self.students[0].id)
        top = self._ok(self._get(url + '?filter=top_performers'))
        self.assertEqual([r['id'] for r in top['students']], [self.students[0].id])
        self.assertEqual(top['filter'], 'top_performers')
        self.assertEqual([r['id'] for r in self._ok(self._get(url + '?q=tsc0@school'))['students']],
                         [self.students[0].id])
        self._error(self._get(url + '?filter=best'), 400, 'invalid_filter')

    def test_generator_form_options_question_types_and_form_template(self):
        options = self._ok(self._get('/api/v1/teacher/assignment-generator/options'))
        self.assertEqual([c['id'] for c in options['classes']], [self.course.id])
        subject = options['classes'][0]['subjects'][0]
        self.assertEqual((subject['id'], subject['chapters'][0]['id']), (self.maths.id, self.chapter.id))
        self.assertEqual(options['classes'][0]['sections'], [{'id': self.batch.id, 'name': 'Tsc 7 A'}])
        self.assertEqual({t['key']: t['default_count'] for t in options['question_types']}['true_false'], 5)
        self._error(self._get('/api/v1/teacher/assignment-generator/options', 'tsc_parent', 'ParentPass1!'),
                    403, 'forbidden')

        form = {'class_id': self.course.id, 'subject_id': self.maths.id, 'title': 'Quadratic Equations Practice',
                'topic': 'Algebra - Quadratic Equations', 'learning_objectives': 'Solve by factorising',
                'difficulty': 'Easy', 'total_marks': 100, 'duration': 60,
                'question_types': ['mcq', 'short_answer', 'true_false'],
                'question_counts': {'mcq': 5, 'short_answer': 3, 'long_answer': 2}}
        template = self._ok(self._post('/api/v1/teacher/assignment-templates', form), 201)
        self.assertEqual(template['question_counts'], {'mcq': 5, 'short_answer': 3, 'true_false': 5},
                         'An unticked type is left out; a ticked one without a count gets its default.')
        self.assertEqual((template['is_template'], template['needs_generation'], template['difficulty']),
                         (True, True, 'easy'))
        self.assertEqual(template['learning_objectives'], 'Solve by factorising')
        self.assertEqual(self._ok(self._get('/api/v1/teacher/assignment-templates'))['templates'][0]['id'],
                         template['id'])
        self._error(self._post('/api/v1/teacher/assignment-templates', dict(form, question_types=[])), 400,
                    'invalid_question_types')
        self._error(self._post('/api/v1/teacher/assignment-templates', dict(form, question_types=['essay'])), 400,
                    'invalid_question_types')
        self._error(self._post('/api/v1/teacher/assignment-templates', form, 'tsc_other', 'OtherPass1!'), 403,
                    'not_your_subject')

        draft = self._ok(self._post('/api/v1/teacher/assignment-templates/%d/use' % template['id'],
                                    {'section_ids': [self.batch.id]}), 201)
        self.assertTrue(draft['needs_generation'])
        calls = self._ai([[{'question_type': 'mcq', 'question_text': 'Roots of x^2-1?', 'options': [
            {'option_text': '1 and -1', 'is_correct': True}, {'option_text': '0', 'is_correct': False}]}]])
        made = self._ok(self._post('/api/v1/teacher/assignment-generator/%d/regenerate' % draft['id'],
                                   {'question_types': ['mcq'], 'question_counts': {'mcq': 1}}))
        self.assertEqual((made['needs_generation'], len(made['questions'])), (False, 1))
        self.assertIn('Solve by factorising', calls[0][-1]['content'])

    def test_ai_home_and_new_chat_kinds(self):
        home = self._ok(self._get('/api/v1/teacher/ai/home'))
        self.assertEqual([c['key'] for c in home['cards']],
                         ['lesson_plans', 'assignment_ideas', 'teaching_strategies', 'generate_questions'])
        self.assertEqual(home['cards'][2]['start_chat']['body'], {'kind': 'strategies'})
        self._error(self._get('/api/v1/teacher/ai/home', 'tsc_parent', 'ParentPass1!'), 403, 'forbidden')
        calls = self._ai(['Try think-pair-share.', '1. 2 + 2 = ? (1 mark) Answer: 4'])
        for kind, words in (('strategies', 'teaching strategies'), ('questions', 'answer key')):
            chat = self._ok(self._post('/api/v1/teacher/ai/conversations',
                                       {'kind': kind, 'message': 'Help me with fractions'}), 201)
            self.assertEqual(chat['kind'], kind)
        self.assertIn('teaching strategies', calls[0][0]['content'])
        self.assertIn('answer key', calls[1][0]['content'])
        listed = self._ok(self._get('/api/v1/teacher/ai/conversations?kind=strategies'))['conversations']
        self.assertEqual(len(listed), 1)

    def test_teacher_notification_quick_actions(self):
        self._homework(fields.Datetime.now() + timedelta(days=1))
        closed = self._homework(fields.Datetime.now() - timedelta(days=2))
        line = self._hand_in(closed, self.students[0], fields.Datetime.now() - timedelta(days=3))
        line.write({'marks': 10})
        line.act_accept()
        waiting = self._homework(fields.Datetime.now() - timedelta(days=3))
        self._hand_in(waiting, self.students[1], fields.Datetime.now() - timedelta(days=4))
        quick = self._ok(self._get('/api/v1/notifications/counts'))['quick_actions']
        self.assertEqual((quick['assignments_due_soon'], quick['completed_tasks']), (1, 1))
        self.assertEqual(quick['submissions_to_review'], 1)

    def test_curriculum_dropdowns_keep_every_choice(self):
        science = self.env['op.subject'].create({'name': 'Tsc Science', 'code': 'TSC-S'})
        timetable = self.env['bxi.timetable'].search([('batch_id', '=', self.batch.id)])
        self.env['bxi.timetable.line'].create({'timetable_id': timetable.id, 'day': 'wednesday',
                                              'timing_id': self.timing.id, 'subject_id': science.id,
                                              'teacher_id': self.faculty.id})
        board = self.env['bxi.board'].create({'name': 'Tsc Board 2'})
        curriculum = self.env['bxi.curriculum'].create({'name': 'Tsc Cur 2', 'board_id': board.id,
                                                        'description': 'x', 'class_ids': [(6, 0, self.course.ids)]})
        self.env['bxi.curriculum.subject'].create({
            'curriculum_id': curriculum.id, 'class_id': self.course.id, 'subject_id': self.maths.id,
            'academic_year_id': self.year.id, 'code': '041', 'exam_duration': 180, 'total_marks': 80,
            'exam_date': '2027-03-10'})
        data = self._ok(self._get('/api/v1/teacher/curriculum?subject_id=%d&class_id=%d' % (
            self.maths.id, self.course.id)))
        self.assertEqual([c['subject']['id'] for c in data['cards']], [self.maths.id])
        self.assertEqual(data['cards'][0]['exam_weekday'], 'Wednesday')
        self.assertEqual({s['id'] for s in data['filters']['subjects']}, {self.maths.id, science.id},
                         'Picking a subject keeps the other subjects in the dropdown.')
        self.assertEqual([c['id'] for c in data['filters']['classes']], [self.course.id])
        office = self._ok(self._get('/api/v1/teacher/curriculum?class_id=%d' % self.course.id,
                                    'tsc_coord', 'CoordPass1!'))
        self.assertIn(self.course.id, [c['id'] for c in office['filters']['classes']])
        self.assertIn(self.maths.id, [s['id'] for s in office['filters']['subjects']])

    def test_planner_teacher_picker(self):
        office = self._ok(self._get('/api/v1/planner/overview', 'tsc_coord', 'CoordPass1!'))
        self.assertIn(self.faculty.id, [t['id'] for t in office['filters']['teachers']])
        mine = self._ok(self._get('/api/v1/planner/overview'))
        self.assertEqual(mine['filters']['teachers'], [])

    def test_notes_generator_screen(self):
        from datetime import datetime, time
        ten = self._period(datetime.combine(self.today, time(4, 30)))    # 10:00 IST
        noon = self._period(datetime.combine(self.today, time(6, 30)))   # 12:00 IST
        earlier = self._period(datetime.combine(self.today - timedelta(days=2), time(4, 30)))
        self.env['bxi.lesson.plan'].create({
            'teacher_id': self.faculty.id, 'subject_id': self.maths.id, 'class_id': self.course.id,
            'batch_id': self.batch.id, 'quarter_id': self.term.id, 'topic': 'Atomic Models', 'objective': 'o',
            'activities': 'a', 'resources': 'r', 'assessment_method': 'm', 'start_date': earlier.session_date,
            'end_date': earlier.session_date, 'plan_date': earlier.session_date})
        options = self._ok(self._get('/api/v1/teacher/notes/options'))
        self.assertEqual([c['id'] for c in options['classes']], [self.batch.id])
        self.assertEqual([s['key'] for s in options['styles']], ['simple', 'exam_ready', 'bullet', 'concept_examples'])
        self.assertEqual([f['key'] for f in options['download_formats']], ['pdf', 'online', 'both'])
        day = self._ok(self._get('/api/v1/teacher/notes/options?section_id=%d&subject_id=%d' % (
            self.batch.id, self.maths.id)))
        self.assertEqual([p['id'] for p in day['periods']], [ten.id, noon.id])
        self.assertEqual(day['periods'][0]['label'], '10:00 am - 10:45 am')
        labels = {lec['id']: lec['label'] for lec in day['lectures']}
        self.assertEqual((labels[ten.id], labels[earlier.id]), ("Today's Lecture", 'Lecture - Atomic Models'))
        self.assertEqual(day['defaults']['attached_to'], ten.id)
        self.assertEqual(day['chapters'][0]['id'], self.chapter.id)
        self._error(self._get('/api/v1/teacher/notes/options?section_id=%d&subject_id=%d' % (
            self.batch_b.id, self.maths.id)), 403, 'forbidden')

        reply = {'title': 'Structure of the Atom', 'summary': 'Atoms.', 'content_html': '<p>Atoms</p>',
                 'key_points': ['Definition of atom', "Rutherford's experiment explained"]}
        calls = self._ai([reply, reply])
        form = {'section_id': self.batch.id, 'subject_id': self.maths.id,
                'date_taught': self.today.strftime('%d/%m/%Y'), 'time': '12:00 pm - 12:45 pm',
                'instructions': 'Explain atomic structure, Rutherford model.', 'format_style': 'exam_oriented',
                'download_format': 'online'}
        self._error(self._post('/api/v1/teacher/notes/generate', dict(form, instructions='')), 400, 'missing_topic')
        self._error(self._post('/api/v1/teacher/notes/generate', dict(form, download_format='zip')), 400,
                    'invalid_download_format')
        note = self._ok(self._post('/api/v1/teacher/notes/generate', form), 201)
        self.assertIn('exam-ready', calls[0][-1]['content'])
        self.assertEqual((note['format_style'], note['download_format'], note['in_library']),
                         ('exam_ready', 'online', False))
        self.assertEqual((note['lecture']['id'], note['lecture']['label']), (noon.id, "Today's Lecture"))
        self.assertEqual(note['sections'], [{'id': self.batch.id, 'name': 'Tsc 7 A'}])
        self.assertTrue(note['preview_text'].startswith('Topic: '))
        self.assertIn("- Rutherford's experiment explained", note['preview_text'])
        self.assertEqual(self._ok(self._get('/api/v1/notes'))['notes'], [], 'Not in the library until saved.')
        self.assertEqual([n['id'] for n in self._ok(self._get('/api/v1/notes?unsaved=1'))['notes']], [note['id']])
        self.assertEqual(self._ok(self._post('/api/v1/teacher/notes/%d/discard' % note['id']))['discarded'], True)
        self._error(self._get('/api/v1/notes/%d' % note['id']), 404, 'not_found')

        note = self._ok(self._post('/api/v1/teacher/notes/generate', dict(form, time='10:00 am')), 201)
        self.assertEqual(note['lecture']['id'], ten.id)
        saved = self._ok(self._post('/api/v1/teacher/notes/%d/save' % note['id'], {
            'lecture_id': earlier.id, 'visible_to_students': True}))
        self.assertEqual((saved['in_library'], saved['state'], saved['lecture']['id']), (True, 'draft', earlier.id))
        self.assertEqual([n['id'] for n in self._ok(self._get('/api/v1/notes'))['notes']], [note['id']])
        self._error(self._post('/api/v1/teacher/notes/%d/discard' % note['id']), 409, 'already_saved')
        published = self._ok(self._post('/api/v1/notes/%d/publish' % note['id'], {'download_format': 'online'}))
        self.assertEqual((published['state'], published['approved']), ('published', True))

        url = '/api/v1/student/notes/%d?student_id=%d' % (note['id'], self.students[0].id)
        family = self._ok(self._get(url, 'tsc_parent', 'ParentPass1!'))
        self.assertEqual((family['can_download_pdf'], family['pdf']), (False, None))
        self.assertEqual(family['content'], '<p>Atoms</p>')
        self._error(self._get('/api/v1/notes/%d/pdf' % note['id'], 'tsc_parent', 'ParentPass1!'), 403,
                    'pdf_not_offered')
        self.assertEqual(self._get('/api/v1/notes/%d/pdf' % note['id']).status_code, 200, 'The teacher always can.')
        self._ok(self._post('/api/v1/notes/%d/update' % note['id'], {'download_format': 'pdf'}))
        family = self._ok(self._get(url, 'tsc_parent', 'ParentPass1!'))
        self.assertEqual((family['can_read_online'], family['content']), (False, None))
        self.assertTrue(family['pdf'])
        self.assertEqual(self._get('/api/v1/notes/%d/pdf' % note['id'], 'tsc_parent', 'ParentPass1!').status_code, 200)

    def test_multimedia_submission_screen(self):
        """Multimedia Submission Tools: student email and photo, the Class /
        Status dropdowns, View Project Report, Download File (one file or a
        ZIP) and the Strengths / Area of Improvement / Suggestions review."""
        project = self._homework(fields.Datetime.now() + timedelta(days=1), project=True, marks=100)
        line = self._hand_in(project, self.students[0])
        line.description = 'Our solar oven project.'
        Attachment = self.env['ir.attachment']
        report = Attachment.create({'name': 'report.pdf', 'raw': b'%PDF-1.4 report', 'mimetype': 'application/pdf',
                                    'res_model': line._name, 'res_id': line.id})
        Attachment.create({'name': 'photo.png', 'raw': base64.b64decode(_png()), 'mimetype': 'image/png',
                           'res_model': line._name, 'res_id': line.id})
        self.students[0].write({'email': 'tsc0@example.com', 'image_1920': _png()})
        data = self._ok(self._get('/api/v1/teacher/submissions?kind=project'))
        row = next(r for r in data['submissions'] if r['submission_id'] == line.id)
        self.assertEqual((row['student_email'], row['photo_url']),
                         ('tsc0@example.com', '/api/v1/students/%d/photo' % self.students[0].id))
        self.assertEqual([c['name'] for c in data['filters']['classes']], ['Tsc Class 7 Tsc 7 A'])
        self.assertEqual(data['filters']['classes'][0]['subjects'][0]['id'], self.maths.id)
        self.assertEqual([s['key'] for s in data['filters']['statuses']], ['all', 'on_time', 'late', 'pending'])
        self.assertEqual(self._get(row['photo_url']).status_code, 200)

        detail = self._ok(self._get('/api/v1/teacher/submissions/%d' % line.id))
        self.assertEqual(detail['report']['text'], 'Our solar oven project.')
        self.assertEqual(detail['report']['file']['id'], report.id)
        self.assertEqual(self.url_open(detail['report']['file']['url']).status_code, 200, 'Opens without the header.')
        self.assertEqual((detail['download']['file_count'], detail['download']['is_zip']), (2, True))
        self.assertEqual(detail['comment_template'], 'Strengths:\nArea of Improvement:\nSuggestions:')
        resp = self._get(detail['download']['url'])
        self.assertEqual(resp.status_code, 200)
        with zipfile.ZipFile(io.BytesIO(resp.content)) as archive:
            self.assertEqual(sorted(archive.namelist()), ['photo.png', 'report.pdf'])
        self._error(self._get(detail['download']['url'], 'tsc_other', 'OtherPass1!'), 403, 'forbidden')

        draft = self._ok(self._post('/api/v1/teacher/submissions/%d/review' % line.id, {
            'marks': 87, 'strengths': 'Clear diagrams', 'suggestions': 'Add a conclusion', 'final': False}))
        self.assertEqual(draft['comments'], 'Strengths: Clear diagrams\nSuggestions: Add a conclusion')
        self.assertEqual((draft['review_state'], draft['marks']), ('draft', 87.0))
        self._error(self._post('/api/v1/teacher/submissions/%d/review' % line.id, {'strengths': 5}), 400,
                    'invalid_strengths')
        final = self._ok(self._post('/api/v1/teacher/submissions/%d/review' % line.id, {'grade': 'A'}))
        self.assertEqual((final['review_state'], final['marks'], final['grade'], final['comments']),
                         ('reviewed', 87.0, 'A', 'Strengths: Clear diagrams\nSuggestions: Add a conclusion'))

        report.unlink()
        single = self._get('/api/v1/teacher/submissions/%d/files' % line.id)
        self.assertEqual((single.status_code, single.headers['Content-Type']), (200, 'image/png'))
