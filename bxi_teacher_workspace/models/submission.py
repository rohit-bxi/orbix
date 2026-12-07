# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""Reviewing homework and projects: letter grade, comments, a review saved
as a draft, late hand-ins, reminders, and telling the teacher when work
is handed in."""
from odoo import _, api, fields, models


class OpAssignmentSubLine(models.Model):
    _inherit = 'op.assignment.sub.line'

    bxi_grade = fields.Char('Grade')
    bxi_review_comments = fields.Text('Review Comments')
    bxi_review_draft = fields.Boolean(
        'Review Draft', copy=False,
        help='The teacher saved a review without submitting it: marks, grade and comments are not final yet.')
    bxi_draft_marks = fields.Float('Draft Marks', copy=False)
    bxi_reviewed_on = fields.Datetime('Reviewed On', copy=False)
    bxi_reviewed_by = fields.Many2one('res.users', 'Reviewed By', copy=False)
    bxi_is_late = fields.Boolean('Late', compute='_compute_bxi_is_late', store=True)

    @api.depends('submission_date', 'assignment_id.submission_date')
    def _compute_bxi_is_late(self):
        for line in self:
            due = line.assignment_id.submission_date
            line.bxi_is_late = bool(line.submission_date and due and line.submission_date > due)

    @api.model_create_multi
    def create(self, vals_list):
        lines = super().create(vals_list)
        lines.filtered(lambda line: line.state == 'submit')._bxi_notify_teacher()
        return lines

    def write(self, vals):
        handed_in = self.browse()
        if vals.get('state') == 'submit':
            handed_in = self.filtered(lambda line: line.state != 'submit')
        res = super().write(vals)
        handed_in._bxi_notify_teacher()
        return res

    def _bxi_notify_teacher(self):
        """Tell the homework's teacher that a student handed it in."""
        if self.env.context.get('bxi_no_notify'):
            return
        Notification = self.env['bxi.notification'].sudo()
        for line in self.sudo():
            assignment = line.assignment_id
            teacher = assignment.faculty_id.user_id
            if not teacher or not teacher.active:
                continue
            kind = _('Project') if assignment.bxi_is_project else _('Homework')
            title = _('%(kind)s handed in: %(name)s', kind=kind, name=assignment.name)
            body = _('%(student)s, %(section)s%(late)s', student=line.student_id.name,
                     section=assignment.batch_id.name or '', late=_(' (late)') if line.bxi_is_late else '')
            Notification._notify(teacher, title, body, category='submission', record=line)


class BxiAssignmentReminder(models.Model):
    """One reminder sent to a student about homework they have not handed
    in: at most one a day per student and homework."""
    _name = 'bxi.assignment.reminder'
    _description = 'Homework Reminder'
    _order = 'id desc'

    assignment_id = fields.Many2one('op.assignment', required=True, index=True, ondelete='cascade')
    student_id = fields.Many2one('op.student', required=True, index=True, ondelete='cascade')
    user_id = fields.Many2one('res.users', 'Sent By', default=lambda self: self.env.user)
    sent_on = fields.Date(required=True, default=fields.Date.context_today, index=True)

    _unique_day = models.Constraint('unique(assignment_id, student_id, sent_on)',
                                    'This student was already reminded today.')
