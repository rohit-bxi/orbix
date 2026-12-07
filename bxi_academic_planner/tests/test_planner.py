# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""Chapters, progress per section, and the calendar moving chapters:
holidays, exams, events and PTMs, the Auto Adjust setting, locks and
lesson plans marked taught."""
from datetime import date, datetime

import pytz

from odoo.exceptions import UserError, ValidationError
from odoo.tests import TransactionCase, tagged


def d(text):
    return date.fromisoformat(text)


@tagged('post_install', '-at_install')
class TestAcademicPlanner(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.company.resource_calendar_id.tz = 'Asia/Kolkata'
        cls.env.company.bxi_auto_adjust_lessons = True
        cls.maths = cls.env['op.subject'].create({'name': 'Plan Maths', 'code': 'PLN-M'})
        cls.course = cls.env['op.course'].create({'name': 'Plan Class 8', 'code': 'PLN-8',
                                                  'subject_ids': [(6, 0, cls.maths.ids)]})
        cls.other_course = cls.env['op.course'].create({'name': 'Plan Class 9', 'code': 'PLN-9'})
        Batch = cls.env['op.batch']
        cls.batch_a = Batch.create({'name': 'Plan 8 A', 'code': 'PLN-8A', 'course_id': cls.course.id,
                                    'start_date': '2031-01-01', 'end_date': '2032-12-31'})
        cls.batch_b = Batch.create({'name': 'Plan 8 B', 'code': 'PLN-8B', 'course_id': cls.course.id,
                                    'start_date': '2031-01-01', 'end_date': '2032-12-31'})
        cls.year = cls.env['op.academic.year'].create({'name': 'Plan AY 2031', 'start_date': '2031-03-17',
                                                       'end_date': '2032-03-16'})
        Chapter = cls.env['bxi.syllabus.chapter']
        # Mon 7 Apr - Sat 12 Apr 2031, then Mon 14 - Sat 19 Apr: six school days each.
        cls.ch1 = Chapter.create({'name': 'Integers', 'code': 'Ch 1', 'sequence': 1, 'class_id': cls.course.id,
                                  'subject_id': cls.maths.id, 'academic_year_id': cls.year.id,
                                  'planned_start': '2031-04-07', 'planned_end': '2031-04-12'})
        cls.ch2 = Chapter.create({'name': 'Fractions', 'code': 'Ch 2', 'sequence': 2, 'class_id': cls.course.id,
                                  'subject_id': cls.maths.id, 'academic_year_id': cls.year.id,
                                  'planned_start': '2031-04-14', 'planned_end': '2031-04-19'})

    def _row(self, chapter, batch=None):
        return chapter.progress_ids.filtered(lambda r: r.batch_id == (batch or self.batch_a))

    def _dates(self, chapter, batch=None):
        row = self._row(chapter, batch)
        return row.start_date, row.end_date

    def _holiday(self, day, **vals):
        tz = pytz.timezone('Asia/Kolkata')
        start = tz.localize(datetime.combine(d(day), datetime.min.time())).astimezone(pytz.utc).replace(tzinfo=None)
        end = tz.localize(datetime.combine(d(day), datetime.max.time().replace(microsecond=0))) \
            .astimezone(pytz.utc).replace(tzinfo=None)
        return self.env['resource.calendar.leaves'].with_context(leave_fast_create=True, bxi_no_notify=True).create(
            dict({'name': 'Plan Holiday %s' % day, 'date_from': start, 'date_to': end, 'resource_id': False,
                  'calendar_id': False, 'company_id': self.env.company.id}, **vals))

    def test_every_section_gets_the_chapter_at_its_planned_dates(self):
        self.assertEqual(self.ch1.progress_ids.batch_id, self.batch_a | self.batch_b)
        self.assertEqual(self._dates(self.ch1), (d('2031-04-07'), d('2031-04-12')))
        self.assertEqual(self._row(self.ch1).state, 'pending')
        self.assertEqual(self.ch1.display_name, 'Ch 1: Integers')

    def test_a_holiday_moves_the_remaining_chapters(self):
        holiday = self._holiday('2031-04-09')
        # Ch 1 loses Wednesday: its sixth day is Monday 14 (Sunday skipped).
        self.assertEqual(self._dates(self.ch1), (d('2031-04-07'), d('2031-04-14')))
        row = self._row(self.ch1)
        self.assertTrue(row.auto_rescheduled)
        self.assertEqual(row.shift_days, 1)
        self.assertIn('Plan Holiday 2031-04-09', row.adjust_note)
        # Ch 2 starts a school day later and ends on Monday 21.
        self.assertEqual(self._dates(self.ch2), (d('2031-04-15'), d('2031-04-21')))
        self.assertTrue(self._row(self.ch2).auto_rescheduled)
        holiday.unlink()
        self.assertEqual(self._dates(self.ch2), (d('2031-04-14'), d('2031-04-19')))
        self.assertFalse(self._row(self.ch2).auto_rescheduled)

    def test_running_it_again_changes_nothing(self):
        self._holiday('2031-04-09')
        changes = self.env['bxi.academic.planner']._replan_courses({self.course.id})
        self.assertEqual(changes, [])

    def test_a_holiday_for_another_class_or_with_no_impact_moves_nothing(self):
        self._holiday('2031-04-09', bxi_class_ids=[(6, 0, self.other_course.ids)])
        self._holiday('2031-04-10', bxi_academic_impact='none')
        self.assertEqual(self._dates(self.ch1), (d('2031-04-07'), d('2031-04-12')))

    def test_auto_adjust_off_waits_for_a_reschedule(self):
        self.env.company.bxi_auto_adjust_lessons = False
        self._holiday('2031-04-09')
        self.assertEqual(self._dates(self.ch1), (d('2031-04-07'), d('2031-04-12')))
        preview = self.env['bxi.academic.planner']._replan_courses({self.course.id}, force=True, preview=True)
        self.assertEqual(len(preview), 4, 'Both chapters, both sections.')
        self.assertEqual(self._dates(self.ch1), (d('2031-04-07'), d('2031-04-12')), 'A preview saves nothing.')
        self.env['bxi.academic.planner']._replan_courses({self.course.id}, force=True)
        self.assertEqual(self._dates(self.ch1), (d('2031-04-07'), d('2031-04-14')))

    def test_a_manual_holiday_waits_for_a_reschedule(self):
        self._holiday('2031-04-09', bxi_lesson_adjustment='manual')
        self.assertEqual(self._dates(self.ch1), (d('2031-04-07'), d('2031-04-12')))
        self.env['bxi.academic.planner']._replan_courses(force=True)
        self.assertEqual(self._dates(self.ch1), (d('2031-04-07'), d('2031-04-14')))

    def test_an_exam_without_teaching_moves_only_its_sections(self):
        schedule = self.env['bxi.exam.schedule'].create({
            'name': 'Plan Unit Test', 'start_date': '2031-04-10', 'end_date': '2031-04-11',
            'batch_ids': [(6, 0, self.batch_a.ids)], 'subject_ids': [(6, 0, self.maths.ids)],
            'chapter_ids': [(6, 0, self.ch1.ids)]})
        self.assertEqual(self._dates(self.ch1), (d('2031-04-07'), d('2031-04-15')))
        self.assertEqual(self._dates(self.ch1, self.batch_b), (d('2031-04-07'), d('2031-04-12')))
        schedule.teaching_allowed = True
        self.assertEqual(self._dates(self.ch1), (d('2031-04-07'), d('2031-04-12')))

    def test_an_exam_cannot_cover_another_subjects_chapter(self):
        science = self.env['op.subject'].create({'name': 'Plan Science', 'code': 'PLN-S'})
        self.course.subject_ids = [(4, science.id)]
        with self.assertRaises(UserError):
            self.env['bxi.exam.schedule'].create({
                'name': 'Plan Science Test', 'start_date': '2031-05-10', 'end_date': '2031-05-10',
                'batch_ids': [(6, 0, self.batch_a.ids)], 'subject_ids': [(6, 0, science.ids)],
                'chapter_ids': [(6, 0, self.ch1.ids)]})

    def test_a_blocking_ptm_and_an_adjusted_event_move_their_classes(self):
        self.env['bxi.ptm.meeting'].create({
            'name': 'Plan PTM', 'venue': 'Hall', 'class_ids': [(6, 0, self.course.ids)],
            'batch_ids': [(6, 0, self.batch_b.ids)],
            'start_datetime': '2031-04-08 04:30:00', 'end_datetime': '2031-04-08 08:30:00'})
        self.assertEqual(self._dates(self.ch1, self.batch_b), (d('2031-04-07'), d('2031-04-14')))
        self.assertEqual(self._dates(self.ch1), (d('2031-04-07'), d('2031-04-12')))
        event = self.env['event.event'].create({
            'name': 'Plan Sports Day', 'date_begin': '2031-04-10 03:30:00', 'date_end': '2031-04-10 10:30:00',
            'target_audience': 'specific_class', 'course_ids': [(6, 0, self.course.ids)],
            'bxi_lesson_impact': 'adjusted'})
        self.assertEqual(self._dates(self.ch1), (d('2031-04-07'), d('2031-04-14')))
        event.kanban_state = 'cancel'
        self.assertEqual(self._dates(self.ch1), (d('2031-04-07'), d('2031-04-12')))

    def test_an_event_with_no_impact_moves_nothing(self):
        self.env['event.event'].create({
            'name': 'Plan Workshop', 'date_begin': '2031-04-10 03:30:00', 'date_end': '2031-04-10 10:30:00',
            'target_audience': 'everyone'})
        self.assertEqual(self._dates(self.ch1), (d('2031-04-07'), d('2031-04-12')))

    def test_a_locked_item_cannot_change_until_unlocked(self):
        holiday = self._holiday('2031-04-09')
        holiday.bxi_locked = True
        with self.assertRaises(UserError):
            holiday.name = 'Renamed'
        with self.assertRaises(UserError):
            holiday.unlink()
        holiday.bxi_locked = False
        holiday.name = 'Renamed'
        self.assertEqual(holiday.name, 'Renamed')

    def test_a_done_chapter_keeps_its_dates_and_lateness_carries_on(self):
        row = self._row(self.ch1)
        # Finished on Tuesday 15, two school days late (Mon 14, Tue 15).
        row._bxi_set_state('done', on=d('2031-04-15'))
        self.env['bxi.academic.planner']._replan_courses({self.course.id})
        self.assertEqual(self._dates(self.ch1), (d('2031-04-07'), d('2031-04-12')))
        self.assertEqual(self._dates(self.ch2), (d('2031-04-16'), d('2031-04-22')))
        self.assertEqual(self._row(self.ch2).shift_days, 2)

    def test_delayed_once_the_end_date_passes(self):
        row = self._row(self.ch1)
        row.end_date = date(2020, 1, 1)
        self.assertEqual(row.status, 'delayed')
        row._bxi_set_state('done')
        self.assertEqual(row.status, 'done')

    def test_chapter_rules(self):
        Chapter = self.env['bxi.syllabus.chapter']
        with self.assertRaises(ValidationError):
            Chapter.create({'name': 'integers', 'class_id': self.course.id, 'subject_id': self.maths.id,
                            'academic_year_id': self.year.id})
        with self.assertRaises(ValidationError):
            Chapter.create({'name': 'Outside', 'class_id': self.course.id, 'subject_id': self.maths.id,
                            'academic_year_id': self.year.id, 'planned_start': '2035-01-01'})
        with self.assertRaises(ValidationError):
            Chapter.create({'name': 'Backwards', 'class_id': self.course.id, 'subject_id': self.maths.id,
                            'academic_year_id': self.year.id, 'planned_start': '2031-05-10',
                            'planned_end': '2031-05-01'})
        art = self.env['op.subject'].create({'name': 'Plan Art', 'code': 'PLN-A'})
        with self.assertRaises(ValidationError):
            Chapter.create({'name': 'Colours', 'class_id': self.course.id, 'subject_id': art.id,
                            'academic_year_id': self.year.id})

    def test_a_started_chapter_cannot_change_class(self):
        self._row(self.ch1)._bxi_set_state('in_progress', on=d('2031-04-07'))
        with self.assertRaises(ValidationError):
            self.ch1.class_id = self.other_course

    def test_marking_a_lesson_taught_starts_its_chapter(self):
        faculty = self.env['op.faculty'].create({'first_name': 'Plan', 'last_name': 'Teacher', 'gender': 'female',
                                                 'birth_date': '1985-01-01'})
        term = self.env['op.academic.term'].create({'name': 'Plan T1', 'term_start_date': '2031-03-17',
                                                    'term_end_date': '2031-09-30', 'academic_year_id': self.year.id})
        plan = self.env['bxi.lesson.plan'].create({
            'teacher_id': faculty.id, 'subject_id': self.maths.id, 'class_id': self.course.id,
            'quarter_id': term.id, 'topic': 'Adding integers', 'objective': 'x', 'activities': 'x',
            'resources': 'x', 'assessment_method': 'x', 'start_date': '2026-01-05', 'end_date': '2026-01-09',
            'plan_date': '2026-01-05', 'chapter_id': self.ch1.id, 'batch_id': self.batch_a.id})
        plan.action_bxi_mark_taught(on=d('2026-01-05'))
        self.assertTrue(plan.taught)
        row = self._row(self.ch1)
        self.assertEqual((row.state, row.teacher_id), ('in_progress', faculty))
        self.assertEqual(self._row(self.ch1, self.batch_b).state, 'pending')
        with self.assertRaises(UserError):
            plan.action_bxi_mark_taught(on=d('2099-01-01'))
        with self.assertRaises(ValidationError):
            plan.chapter_id = self.env['bxi.syllabus.chapter'].create({
                'name': 'Other class chapter', 'class_id': self.other_course.id, 'subject_id': self.maths.id,
                'academic_year_id': self.year.id})

    def test_lesson_plan_conflicts_with_the_calendar(self):
        faculty = self.env['op.faculty'].create({'first_name': 'Plan', 'last_name': 'Conflict', 'gender': 'female',
                                                 'birth_date': '1985-01-01'})
        term = self.env['op.academic.term'].create({'name': 'Plan T2', 'term_start_date': '2031-03-17',
                                                    'term_end_date': '2031-09-30', 'academic_year_id': self.year.id})
        plan = self.env['bxi.lesson.plan'].create({
            'teacher_id': faculty.id, 'subject_id': self.maths.id, 'class_id': self.course.id,
            'quarter_id': term.id, 'topic': 'On a holiday', 'objective': 'x', 'activities': 'x',
            'resources': 'x', 'assessment_method': 'x', 'start_date': '2031-04-07', 'end_date': '2031-04-12',
            'plan_date': '2031-04-09', 'batch_id': self.batch_a.id})
        self.assertFalse(self.env['bxi.academic.planner']._plan_conflicts(plan))
        self._holiday('2031-04-09')
        conflicts = self.env['bxi.academic.planner']._plan_conflicts(plan)
        self.assertEqual(conflicts, {plan.id: ['Holiday: Plan Holiday 2031-04-09']})
