# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""Achievement badges (the Notifications screen's "Achievement Unlocked"):
each badge is a rule over the student's own school data - homework marks,
homework handed in on time, exam / online-test averages, attendance and
reading streaks. The school edits the badges; a daily job (and opening
the badges screen) awards what a student has earned, once per badge (per
subject for subject badges). Rules, not AI."""
from collections import defaultdict
from datetime import timedelta

import pytz

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError
from odoo.fields import Domain

RULES = [
    ('assignments_scored', 'Homework marked at or above a percentage'),
    ('homework_on_time', 'Homework handed in on time'),
    ('exam_average', 'Average in exams and online tests'),
    ('attendance_streak', 'School days present in a row'),
    ('reading_streak', 'Reading days in a row'),
]
# Rules that may run per subject; the others are about the whole student.
SUBJECT_RULES = ('assignments_scored', 'homework_on_time', 'exam_average')
# Rules whose bar is min_percentage (the rest count up to threshold).
PERCENT_RULES = ('exam_average',)
HANDED_IN = ('submit', 'accept')
ATTENDANCE_LOOKBACK_DAYS = 400


class BxiBadge(models.Model):
    _name = 'bxi.badge'
    _description = 'Achievement Badge'
    _order = 'sequence, id'

    name = fields.Char(required=True, translate=True)
    description = fields.Text(translate=True, help='What the student did to earn it - shown on the badge.')
    icon = fields.Char(help='Icon name the app shows, e.g. trophy, star, medal, book, calendar-check.')
    color = fields.Char(default='green', help='Colour name the app shows, e.g. green, purple, blue, gold.')
    sequence = fields.Integer(default=10)
    active = fields.Boolean(default=True)
    rule = fields.Selection(RULES, required=True, default='assignments_scored')
    threshold = fields.Integer(
        'How Many', default=1,
        help='Homework count, or days in a row, the student needs. Not used for averages.')
    min_percentage = fields.Float(
        'Minimum %', help='Homework: the mark each counted piece needs. Averages: the average needed.')
    subject_id = fields.Many2one('op.subject', string='Subject', help='Only this subject. Empty: any.')
    per_subject = fields.Boolean(
        'One per Subject',
        help='Earned separately in each subject ("Subject Master: Mathematics"). Without it, '
             'homework from every subject counts together.')
    award_ids = fields.One2many('bxi.badge.award', 'badge_id', string='Awards')
    award_count = fields.Integer(compute='_compute_award_count')

    @api.depends('award_ids')
    def _compute_award_count(self):
        counts = dict(self.env['bxi.badge.award']._read_group(
            [('badge_id', 'in', self.ids)], ['badge_id'], ['__count']))
        for badge in self:
            badge.award_count = counts.get(badge, 0)

    @api.constrains('rule', 'threshold', 'min_percentage', 'subject_id', 'per_subject')
    def _check_rule(self):
        for badge in self:
            if badge.rule in PERCENT_RULES and not 0 < badge.min_percentage <= 100:
                raise ValidationError(_('"%s" needs a minimum percentage between 1 and 100.', badge.name))
            if badge.rule not in PERCENT_RULES and badge.threshold < 1:
                raise ValidationError(_('"%s" needs "How Many" of at least 1.', badge.name))
            if badge.min_percentage < 0 or badge.min_percentage > 100:
                raise ValidationError(_('The minimum percentage must be between 0 and 100.'))
            if (badge.subject_id or badge.per_subject) and badge.rule not in SUBJECT_RULES:
                raise ValidationError(_('"%s": attendance and reading badges cannot be per subject.', badge.name))

    # -- progress ---------------------------------------------------------------

    def _bxi_progress(self, student):
        """[{'subject': op.subject (maybe empty), 'current', 'target',
        'earned'}] for one badge and student: one row per subject for a
        per-subject badge (subjects with no data yet are left out), else
        one row."""
        self.ensure_one()
        student = student.sudo()
        rows = getattr(self, '_bxi_value_%s' % self.rule)(student)  # {subject or empty: value}
        Subject = self.env['op.subject']
        if self.subject_id:
            rows = {self.subject_id: rows.get(self.subject_id, 0)}
        elif not self.per_subject:
            if self.rule in PERCENT_RULES:
                # Best subject average for a badge open to any subject.
                best = max(rows.items(), key=lambda kv: kv[1], default=(Subject, 0))
                rows = {best[0]: best[1]}
            else:
                rows = {Subject: sum(rows.values())}
        if not rows:
            rows = {Subject: 0}
        target = self.min_percentage if self.rule in PERCENT_RULES else self.threshold
        return [{'subject': subject, 'current': round(value, 1) if self.rule in PERCENT_RULES else int(value),
                 'target': target, 'earned': value >= target}
                for subject, value in rows.items()]

    def _bxi_value_assignments_scored(self, student):
        counts = defaultdict(int)
        for line in self.env['op.assignment.sub.line'].sudo().search([
                ('student_id', '=', student.id), ('state', '=', 'accept')]):
            assignment = line.assignment_id
            out_of = assignment.marks or assignment.point  # the homework's maximum mark
            if out_of and 100.0 * line.marks / out_of >= self.min_percentage:
                counts[assignment.subject_id] += 1
        return counts

    def _bxi_value_homework_on_time(self, student):
        counts = defaultdict(int)
        for line in self.env['op.assignment.sub.line'].sudo().search([
                ('student_id', '=', student.id), ('state', 'in', HANDED_IN)]):
            assignment = line.assignment_id
            if not assignment.submission_date or line.submission_date <= assignment.submission_date:
                counts[assignment.subject_id] += 1
        return counts

    def _bxi_value_exam_average(self, student):
        return {subject: sum(values) / len(values)
                for subject, values in student._bxi_subject_results().items() if values}

    def _bxi_value_attendance_streak(self, student):
        """School days present (or late) in a row, newest first: a day with
        any absent period ends it; days with no marks (holidays,
        weekends) and excused days are skipped."""
        if 'hr.attendance' not in self.env:
            return {}
        Attendance = self.env['hr.attendance'].sudo()
        if not hasattr(Attendance, '_attendance_date') or 'student_id' not in Attendance._fields:
            return {}  # bxi_student_attendance is not installed
        since = fields.Date.today() - timedelta(days=ATTENDANCE_LOOKBACK_DAYS)
        rows = Attendance.search(Domain.AND([
            [('student_id', '=', student.id), ('status', '!=', False)],
            Attendance._date_range_domain(since, None)]))
        days = defaultdict(set)
        for row in rows:
            day = row._attendance_date()
            if day:
                days[day].add(row.status)
        streak = 0
        for day in sorted(days, reverse=True):
            statuses = days[day]
            if 'absent' in statuses:
                break
            if statuses & {'present', 'late'}:
                streak += 1
        return {self.env['op.subject']: streak}

    def _bxi_value_reading_streak(self, student):
        tz = pytz.timezone(self.env.company.sudo().resource_calendar_id.tz or 'UTC')
        today = pytz.utc.localize(fields.Datetime.now()).astimezone(tz).date()
        return {self.env['op.subject']: self.env['bxi.reading.day']._bxi_streak(student, today)}

    # -- awarding ---------------------------------------------------------------

    @api.model
    def _bxi_award(self, students):
        """Award every active badge the students have earned and not yet
        got. Returns the new bxi.badge.award records."""
        Award = self.env['bxi.badge.award'].sudo()
        badges = self.sudo().search([])
        if not badges or not students:
            return Award
        have = {(a.badge_id.id, a.student_id.id, a.subject_id.id) for a in Award.search([
            ('student_id', 'in', students.ids), ('badge_id', 'in', badges.ids)])}
        vals_list = []
        for student in students:
            for badge in badges:
                for row in badge._bxi_progress(student):
                    # Only a subject badge is earned once per subject.
                    subject = row['subject'] if badge.per_subject or badge.subject_id else self.env['op.subject']
                    key = (badge.id, student.id, subject.id)
                    if row['earned'] and key not in have:
                        have.add(key)
                        vals_list.append({'badge_id': badge.id, 'student_id': student.id,
                                          'subject_id': subject.id or False, 'value': row['current']})
        return Award.create(vals_list) if vals_list else Award

    @api.model
    def _cron_bxi_award_badges(self):
        """Daily: award badges to every student in a running class."""
        students = self.env['op.student.course'].sudo().search([('state', '=', 'running')]).student_id
        self._bxi_award(students)


class BxiBadgeAward(models.Model):
    _name = 'bxi.badge.award'
    _description = 'Badge Earned'
    _order = 'awarded_on desc, id desc'

    badge_id = fields.Many2one('bxi.badge', required=True, index=True, ondelete='cascade')
    student_id = fields.Many2one('op.student', required=True, index=True, ondelete='cascade')
    subject_id = fields.Many2one('op.subject', string='Subject', ondelete='cascade')
    awarded_on = fields.Datetime(required=True, default=fields.Datetime.now, readonly=True)
    value = fields.Float(help='The count or average the student had when they earned it.')
    name = fields.Char(compute='_compute_name', store=True)

    _unique_award = models.UniqueIndex('(badge_id, student_id, COALESCE(subject_id, 0))')

    @api.depends('badge_id.name', 'subject_id.name')
    def _compute_name(self):
        for award in self:
            award.name = '%s: %s' % (award.badge_id.name, award.subject_id.name) if award.subject_id \
                else award.badge_id.name
