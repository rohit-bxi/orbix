# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""What holidays, exams, events and parent-teacher meetings do to lessons
(the Academic Calendar Integration cards), and their lock.

Saving one that takes school days re-plans the chapters of the classes it
touches, when the school's Auto Adjust Lessons setting is on. A locked
item cannot be changed or deleted until it is unlocked."""
from odoo import _, api, fields, models
from odoo.exceptions import UserError


class PlannerLocked(UserError):
    """Refusing a change to a locked calendar item."""


class BxiPlannerCalendarMixin(models.AbstractModel):
    _name = 'bxi.planner.calendar.mixin'
    _description = 'Academic Planner: calendar item'

    bxi_locked = fields.Boolean('Locked', copy=False,
                                help='Locked: the date is final and the item cannot be changed until unlocked.')

    # Changes refused while locked, and changes that re-plan chapters.
    _bxi_lock_fields = ()
    _bxi_impact_fields = ()

    def _bxi_counts(self):
        """Whether this item takes school days (see bxi.academic.planner)."""
        return False

    def _bxi_auto(self):
        """Whether saving it re-plans chapters at once."""
        return True

    def _bxi_courses(self):
        """The classes it touches: op.course ids, or None for all."""
        return None

    def _bxi_scope(self):
        """The classes to re-plan for these items: a set of ids, None for
        all, or an empty set for none."""
        scope = set()
        for record in self:
            if record._bxi_counts() and record._bxi_auto():
                courses = record._bxi_courses()
                if courses is None:
                    return None
                scope |= set(courses)
        return scope

    def _bxi_replan(self, scope):
        if scope == set() or not self.env.company.bxi_auto_adjust_lessons:
            return
        self.env['bxi.academic.planner'].sudo()._replan_courses(scope)

    def _bxi_check_lock(self, vals=None):
        if self.env.context.get('bxi_planner_unlock'):
            return
        locked = self.filtered('bxi_locked')
        if locked and (vals is None or set(vals) & set(self._bxi_lock_fields)):
            raise PlannerLocked(_('%s is locked: unlock it to change it.', locked[0].display_name))

    def _bxi_create(self, records):
        records._bxi_replan(records._bxi_scope())
        return records

    def _bxi_write(self, vals, write):
        self._bxi_check_lock(vals)
        impact = bool(set(vals) & set(self._bxi_impact_fields))
        before = self._bxi_scope() if impact else set()
        result = write(vals)
        if impact:
            after = self._bxi_scope()
            self._bxi_replan(None if before is None or after is None else before | after)
        return result

    def _bxi_unlink(self, unlink):
        self._bxi_check_lock()
        before = self._bxi_scope()
        result = unlink()
        self._bxi_replan(before)
        return result


def _union(*course_sets):
    ids = set()
    for courses in course_sets:
        ids |= set(courses.ids)
    return ids


class ResourceCalendarLeaves(models.Model):
    _name = 'resource.calendar.leaves'
    _inherit = ['resource.calendar.leaves', 'bxi.planner.calendar.mixin']

    bxi_class_ids = fields.Many2many(
        'op.course', 'bxi_holiday_course_rel', 'leave_id', 'course_id', string='Applicable To',
        help='The classes on holiday. Empty: the whole school.')
    bxi_academic_impact = fields.Selection(
        [('paused', 'Lessons Paused'), ('none', 'No Impact')], string='Academic Impact', default='paused')
    bxi_lesson_adjustment = fields.Selection(
        [('auto', 'Auto-rescheduled'), ('manual', 'Manual')], string='Lesson Adjustment', default='auto',
        help='Auto-rescheduled: saving the holiday moves the chapters it interrupts. Manual: the coordinator '
             're-plans from the Academic Planner.')

    _bxi_lock_fields = ('name', 'date_from', 'date_to', 'description', 'bxi_class_ids', 'bxi_academic_impact',
                        'bxi_lesson_adjustment')
    _bxi_impact_fields = ('date_from', 'date_to', 'bxi_class_ids', 'bxi_academic_impact', 'bxi_lesson_adjustment',
                          'resource_id')

    def _bxi_counts(self):
        return not self.resource_id and self.bxi_academic_impact == 'paused'

    def _bxi_auto(self):
        return self.bxi_lesson_adjustment == 'auto'

    def _bxi_courses(self):
        return set(self.bxi_class_ids.ids) or None

    @api.model_create_multi
    def create(self, vals_list):
        return self._bxi_create(super().create(vals_list))

    def write(self, vals):
        return self._bxi_write(vals, super().write)

    def unlink(self):
        return self._bxi_unlink(super().unlink)


class BxiExamSchedule(models.Model):
    _name = 'bxi.exam.schedule'
    _inherit = ['bxi.exam.schedule', 'bxi.planner.calendar.mixin']

    chapter_ids = fields.Many2many(
        'bxi.syllabus.chapter', 'bxi_exam_schedule_chapter_rel', 'schedule_id', 'chapter_id',
        string='Syllabus Covered', help='The chapters this exam covers.')
    teaching_allowed = fields.Boolean(
        'Teaching Allowed', help='On: classes go on during the exam days. Off: the sections sitting it lose '
                                 'those days and their chapters move later.')

    _bxi_lock_fields = ('name', 'start_date', 'end_date', 'batch_ids', 'subject_ids', 'exam_type_id',
                        'chapter_ids', 'teaching_allowed', 'active')
    _bxi_impact_fields = ('start_date', 'end_date', 'batch_ids', 'teaching_allowed', 'active')

    def _bxi_counts(self):
        return self.active and not self.teaching_allowed and self.state != 'cancelled'

    def _bxi_courses(self):
        return set(self.batch_ids.course_id.ids)

    @api.constrains('chapter_ids', 'subject_ids', 'batch_ids')
    def _check_bxi_chapters(self):
        for schedule in self:
            outside = schedule.chapter_ids.filtered(
                lambda c, s=schedule: c.subject_id not in s.subject_ids or c.class_id not in s.batch_ids.course_id)
            if outside:
                raise UserError(_('%s is not a chapter of this exam\'s classes and subjects.',
                                  outside[0].display_name))

    @api.model_create_multi
    def create(self, vals_list):
        return self._bxi_create(super().create(vals_list))

    def write(self, vals):
        return self._bxi_write(vals, super().write)

    def unlink(self):
        return self._bxi_unlink(super().unlink)


class EventEvent(models.Model):
    _name = 'event.event'
    _inherit = ['event.event', 'bxi.planner.calendar.mixin']

    bxi_lesson_impact = fields.Selection(
        [('none', 'No Impact'), ('adjusted', 'Adjusted Automatically'), ('manual', 'Manual')],
        string='Lesson Impact', default='none',
        help='No Impact: classes go on. Adjusted Automatically: the classes taking part lose the event\'s days '
             'and their chapters move later at once. Manual: they lose the days and the coordinator re-plans.')

    _bxi_lock_fields = ('name', 'date_begin', 'date_end', 'target_audience', 'course_ids', 'batch_ids',
                        'bxi_lesson_impact', 'kanban_state', 'active')
    _bxi_impact_fields = ('date_begin', 'date_end', 'target_audience', 'course_ids', 'batch_ids',
                          'bxi_lesson_impact', 'kanban_state', 'active')

    def _bxi_counts(self):
        return self.active and self.bxi_lesson_impact != 'none' and self.kanban_state != 'cancel' \
            and self.target_audience != 'all_parents'

    def _bxi_auto(self):
        return self.bxi_lesson_impact == 'adjusted'

    def _bxi_courses(self):
        if self.target_audience == 'specific_class' and (self.course_ids or self.batch_ids):
            return _union(self.course_ids, self.batch_ids.course_id)
        return None

    @api.model_create_multi
    def create(self, vals_list):
        return self._bxi_create(super().create(vals_list))

    def write(self, vals):
        return self._bxi_write(vals, super().write)

    def unlink(self):
        return self._bxi_unlink(super().unlink)


class BxiPtmMeeting(models.Model):
    _name = 'bxi.ptm.meeting'
    _inherit = ['bxi.ptm.meeting', 'bxi.planner.calendar.mixin']

    bxi_teaching_during = fields.Selection(
        [('blocked', 'Blocked'), ('allowed', 'Allowed')], string='Teaching During', default='blocked',
        help='Blocked: the classes invited lose the day and their chapters move later.')

    _bxi_lock_fields = ('name', 'start_datetime', 'end_datetime', 'venue', 'class_ids', 'batch_ids',
                        'bxi_teaching_during', 'active')
    _bxi_impact_fields = ('start_datetime', 'end_datetime', 'class_ids', 'batch_ids', 'bxi_teaching_during',
                          'active')

    def _bxi_counts(self):
        return self.active and self.bxi_teaching_during == 'blocked'

    def _bxi_courses(self):
        return set(self.class_ids.ids)

    @api.model_create_multi
    def create(self, vals_list):
        return self._bxi_create(super().create(vals_list))

    def write(self, vals):
        return self._bxi_write(vals, super().write)

    def unlink(self):
        return self._bxi_unlink(super().unlink)
