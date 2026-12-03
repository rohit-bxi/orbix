# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""The app's side of scholarships: the certificate behind "View
Certificate" and the deadline reminders ("Set Deadline Reminders")."""
from datetime import timedelta

from odoo import _, api, fields, models

from .push_triggers import _notify
from .student_preferences import _already_sent

REMINDER_CATEGORY = 'scholarship_reminder'
# Days before the deadline: to everyone who may still apply, and to those
# with an unfinished application.
OPEN_REMINDER_DAYS = (7,)
DRAFT_REMINDER_DAYS = (7, 3, 1)


class StudentScholarship(models.Model):
    _inherit = 'bxi.student.scholarship'

    certificate_id = fields.Many2one('op.certificate', string='Certificate', copy=False, ondelete='set null',
                                     domain="[('student_id', '=', student_id)]")


class ScholarshipProgram(models.Model):
    _inherit = 'bxi.scholarship.program'

    @api.model
    def _cron_bxi_deadline_reminders(self):
        """Daily: remind families of scholarships closing in 7, 3 or 1 days."""
        today = fields.Date.context_today(self)
        days = sorted(set(OPEN_REMINDER_DAYS + DRAFT_REMINDER_DAYS))
        programs = self.sudo().search([
            ('is_published', '=', True), ('deadline_date', 'in', [today + timedelta(days=d) for d in days])])
        programs = programs.filtered(lambda p: not p.open_date or p.open_date <= today)
        since = fields.Datetime.now() - timedelta(hours=20)
        sent = _already_sent(self.env, REMINDER_CATEGORY, self._name, programs.ids, since)
        for program in programs:
            left = (program.deadline_date - today).days
            applications = self.env['bxi.student.scholarship'].sudo().search([
                ('program_id', '=', program.id), ('academic_year_id', '=', program._application_year().id)])
            drafts = applications.filtered(lambda a: a.origin == 'family' and a.approval_status == 'draft')
            students = drafts.student_id if left in DRAFT_REMINDER_DAYS else self.env['op.student']
            if left in OPEN_REMINDER_DAYS:
                domain = [('state', '=', 'running')]
                if program.course_ids:
                    domain.append(('course_id', 'in', program.course_ids.ids))
                eligible = self.env['op.student.course'].sudo().search(domain).student_id
                live = applications.filtered(lambda a: a.approval_status != 'rejected')
                students |= eligible - live.student_id
            users = students._bxi_family_users().filtered(lambda u: (u.id, program.id) not in sent)
            when = _('tomorrow') if left == 1 else _('in %s days', left)
            _notify(self.env, users, _('Scholarship deadline: %s', program.name),
                    _('Applications close %s.', when), REMINDER_CATEGORY, program)
