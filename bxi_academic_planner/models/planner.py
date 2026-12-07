# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""The school calendar's effect on lessons.

A section loses a school day (Monday to Saturday) to:
- a holiday with "Lessons paused", for all classes or its own;
- an exam it sits, unless "Teaching allowed" is on;
- an event for its students (or all teachers) whose lesson impact is
  "Adjusted automatically" or "Manual";
- a parent-teacher meeting for it with "Teaching during: Blocked".

Re-planning a section's subject walks its chapters in order. Each chapter
needs as many school days as its planned dates hold; it starts on its
planned start moved later by what the chapters before it lost, skips the
lost days, and ends when it has had its days. A chapter that is done keeps
its dates; how late it finished carries to the chapters after it. The
result depends only on the planned dates and the calendar, so running it
again changes nothing."""
from datetime import datetime, time, timedelta

import pytz

from odoo import _, api, fields, models

SUNDAY = 6
MAX_DAYS = 800  # a loop guard: no chapter needs more than two years


def _school_day(day):
    return day.weekday() != SUNDAY


def _add_school_days(day, count):
    while count > 0:
        day += timedelta(days=1)
        if _school_day(day):
            count -= 1
    return day


def _school_days_between(first, last):
    """School days in (first, last]."""
    count, day = 0, first
    while day < last:
        day += timedelta(days=1)
        if _school_day(day):
            count += 1
    return count


def _count_school_days(start, end):
    """School days in [start, end]."""
    return _school_days_between(start - timedelta(days=1), end)


class BxiAcademicPlanner(models.AbstractModel):
    _name = 'bxi.academic.planner'
    _description = 'Academic Planner'

    # -- the calendar ----------------------------------------------------------------

    @api.model
    def _tz(self):
        return pytz.timezone(self.env.company.resource_calendar_id.tz or self.env.user.tz or 'UTC')

    @api.model
    def _local_days(self, start, end):
        """The school-time-zone days a UTC [start, end] span touches."""
        if not start or not end:
            return []
        tz = self._tz()
        first = pytz.utc.localize(start).astimezone(tz).date()
        last = pytz.utc.localize(max(end - timedelta(seconds=1), start)).astimezone(tz).date()
        return [first + timedelta(days=n) for n in range((last - first).days + 1)]

    @api.model
    def _utc_bounds(self, date_from, date_to):
        tz = self._tz()
        start = tz.localize(datetime.combine(date_from, time.min)).astimezone(pytz.utc).replace(tzinfo=None)
        end = tz.localize(datetime.combine(date_to, time.max)).astimezone(pytz.utc).replace(tzinfo=None)
        return start, end

    @api.model
    def _blocks(self, date_from, date_to):
        """Everything that takes school days in [date_from, date_to]: dicts
        of kind, record, label, days, auto (re-plans when saved), and who
        it applies to - courses / batches, None for everyone."""
        env = self.env
        start, end = self._utc_bounds(date_from, date_to)
        blocks = []
        holidays = env['resource.calendar.leaves'].sudo().search([
            ('resource_id', '=', False), ('company_id', 'in', [env.company.id, False]),
            ('bxi_academic_impact', '=', 'paused'), ('date_from', '<=', end), ('date_to', '>=', start)])
        for leave in holidays:
            blocks.append({
                'kind': 'holiday', 'record': leave, 'label': _('Holiday: %s', leave.name),
                'days': self._local_days(leave.date_from, leave.date_to),
                'courses': leave.bxi_class_ids or None, 'batches': None,
                'auto': leave.bxi_lesson_adjustment == 'auto'})
        exams = env['bxi.exam.schedule'].sudo().search([
            ('teaching_allowed', '=', False), ('state', '!=', 'cancelled'),
            ('start_date', '<=', date_to), ('end_date', '>=', date_from)])
        for exam in exams:
            span = (exam.end_date - exam.start_date).days + 1
            blocks.append({
                'kind': 'exam', 'record': exam, 'label': _('Exam: %s', exam.name),
                'days': [exam.start_date + timedelta(days=n) for n in range(span)],
                'courses': exam.batch_ids.course_id, 'batches': exam.batch_ids, 'auto': True})
        events = env['event.event'].sudo().search([
            ('bxi_lesson_impact', 'in', ('adjusted', 'manual')), ('kanban_state', '!=', 'cancel'),
            ('target_audience', '!=', 'all_parents'),
            ('date_begin', '<=', end), ('date_end', '>=', start)])
        for event in events:
            specific = event.target_audience == 'specific_class' and (event.course_ids or event.batch_ids)
            blocks.append({
                'kind': 'event', 'record': event, 'label': _('Event: %s', event.name),
                'days': self._local_days(event.date_begin, event.date_end),
                'courses': (event.course_ids | event.batch_ids.course_id) if specific else None,
                'batches': (event.batch_ids or None) if specific else None,
                'auto': event.bxi_lesson_impact == 'adjusted'})
        meetings = env['bxi.ptm.meeting'].sudo().search([
            ('bxi_teaching_during', '=', 'blocked'),
            ('start_datetime', '<=', end), ('end_datetime', '>=', start)])
        for meeting in meetings:
            blocks.append({
                'kind': 'ptm', 'record': meeting, 'label': _('PTM: %s', meeting.name),
                'days': self._local_days(meeting.start_datetime, meeting.end_datetime),
                'courses': meeting.class_ids, 'batches': meeting.batch_ids or None, 'auto': True})
        return blocks

    @api.model
    def _applies(self, block, course, batch=None):
        """Whether `block` takes the day from `batch` (a section) - or,
        with no section, from any section of `course`."""
        if block['courses'] is None:
            return True
        if course not in block['courses']:
            return False
        if block['kind'] == 'exam':
            return bool(batch & block['batches']) if batch else True
        chosen = block['batches'].filtered(lambda b: b.course_id == course) if block['batches'] else None
        if not chosen:
            return True
        return bool(batch & chosen) if batch else True

    @api.model
    def _lost_days(self, blocks, course, batch=None):
        """{school day: [labels]} the blocks take from a section (or class)."""
        lost = {}
        for block in blocks:
            if self._applies(block, course, batch):
                for day in block['days']:
                    if _school_day(day):
                        lost.setdefault(day, []).append(block['label'])
        return lost

    # -- re-planning -------------------------------------------------------------------

    @api.model
    def _walk(self, rows, lost, carry_late=True):
        """{progress row: (start, end, labels)} for one section's subject,
        rows in chapter order (see the module docstring)."""
        result = {}
        offset = 0
        for row in rows:
            chapter = row.chapter_id
            planned_start, planned_end = chapter.planned_start, chapter.planned_end
            if not planned_start or not planned_end:
                continue
            if row.state == 'done':
                finished = row.completed_on or row.end_date or planned_end
                offset = _school_days_between(planned_end, finished) if carry_late and finished > planned_end else 0
                continue
            start = _add_school_days(planned_start, offset) if offset else planned_start
            guard = 0
            while (not _school_day(start) or start in lost) and guard < MAX_DAYS:
                start += timedelta(days=1)
                guard += 1
            need = max(1, _count_school_days(planned_start, planned_end))
            day, end, counted, reasons = start, start, 0, []
            while counted < need and guard < MAX_DAYS:
                if _school_day(day):
                    if day in lost:
                        reasons += [label for label in lost[day] if label not in reasons]
                    else:
                        counted += 1
                        end = day
                day += timedelta(days=1)
                guard += 1
            if end > planned_end:
                offset = max(offset, _school_days_between(planned_end, end))
            result[row] = (start, end, reasons)
        return result

    @api.model
    def _plan_rows(self, rows, lost):
        """{progress row: vals}: the walk with the calendar's lost days,
        compared with the walk without them - so a chapter planned to
        start on a Sunday is not "rescheduled" for starting on Monday."""
        planned = self._walk(rows, {}, carry_late=False)
        result = {}
        for row, (start, end, reasons) in self._walk(rows, lost).items():
            base_start, base_end = planned[row][:2]
            moved = (start, end) != (base_start, base_end)
            shift = _school_days_between(base_end, end) if end > base_end else 0
            if not moved:
                note = False
            elif reasons:
                note = _('Moved %(days)s school day(s): %(why)s', days=shift, why=', '.join(reasons))
            else:
                note = _('Moved %s school day(s) after the chapters before it', shift)
            result[row] = {'start_date': start, 'end_date': end, 'shift_days': shift,
                           'auto_rescheduled': moved, 'adjust_note': note}
        return result

    @api.model
    def _group_rows(self, batch_id, subject_id, year_id):
        return self.env['bxi.syllabus.progress'].sudo().search([
            ('batch_id', '=', batch_id), ('subject_id', '=', subject_id), ('academic_year_id', '=', year_id),
            ('chapter_id.active', '=', True)]).sorted(lambda r: (r.chapter_id.sequence, r.chapter_id.id))

    @api.model
    def _replan_groups(self, groups, force=False, preview=False):
        """Re-plan each (section id, subject id, year id) group. With Auto
        Adjust off (and not `force`), rows that were never moved just
        follow their chapter's planned dates. Returns the changes, as
        dicts, whether written or (`preview`) not."""
        if not groups:
            return []
        groups = [g for g in groups if all(g)]
        Progress = self.env['bxi.syllabus.progress'].sudo()
        auto = force or self.env.company.bxi_auto_adjust_lessons
        rows_by_group = {group: self._group_rows(*group) for group in groups}
        everything = Progress.browse([r.id for rows in rows_by_group.values() for r in rows])
        chapters = everything.chapter_id
        starts = [d for d in chapters.mapped('planned_start') if d]
        ends = [d for d in chapters.mapped('planned_end') if d]
        blocks = self._blocks(min(starts), max(ends) + timedelta(days=400)) if auto and starts and ends else []
        changes = []
        for (batch_id, _subject_id, _year_id), rows in rows_by_group.items():
            batch = self.env['op.batch'].sudo().browse(batch_id)
            if auto:
                plan = self._plan_rows(rows, self._lost_days(blocks, batch.course_id, batch))
            else:
                plan = {row: vals for row, vals in self._plan_rows(rows, {}).items() if not row.auto_rescheduled}
            for row, vals in plan.items():
                if all(row[key] == value for key, value in vals.items()):
                    continue
                changes.append({
                    'row': row,
                    'from': (row.start_date, row.end_date),
                    'vals': vals,
                })
                if not preview:
                    row.with_context(tracking_disable=True).write(vals)
        return changes

    @api.model
    def _replan_courses(self, course_ids=None, force=False, preview=False, subject_ids=None, batch_ids=None):
        """Re-plan every section and subject of these classes (None: all)."""
        domain = [('chapter_id.active', '=', True)]
        if course_ids is not None:
            domain.append(('class_id', 'in', list(course_ids)))
        if subject_ids:
            domain.append(('subject_id', 'in', list(subject_ids)))
        if batch_ids:
            domain.append(('batch_id', 'in', list(batch_ids)))
        rows = self.env['bxi.syllabus.progress'].sudo().search(domain)
        groups = {(r.batch_id.id, r.subject_id.id, r.academic_year_id.id) for r in rows}
        return self._replan_groups(groups, force=force, preview=preview)

    # -- conflicts ---------------------------------------------------------------------

    @api.model
    def _plan_conflicts(self, plans):
        """{lesson plan id: [labels]} for plans whose day the calendar takes
        from their section (or class)."""
        days = [p.plan_date for p in plans if p.plan_date]
        if not days:
            return {}
        blocks = self._blocks(min(days), max(days))
        result = {}
        for plan in plans.filtered('plan_date'):
            lost = self._lost_days(blocks, plan.class_id, plan.batch_id or None)
            if plan.plan_date in lost:
                result[plan.id] = lost[plan.plan_date]
        return result

    @api.model
    def _today(self):
        return fields.Date.context_today(self)
