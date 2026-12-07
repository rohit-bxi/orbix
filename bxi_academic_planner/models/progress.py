# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""How far one section has got with one chapter. start_date / end_date
are the section's own window: the chapter's planned dates, moved later
when the school calendar takes days from that section (see
bxi.academic.planner)."""
from odoo import _, api, fields, models
from odoo.exceptions import ValidationError

PROGRESS_STATES = [('pending', 'Pending'), ('in_progress', 'In Progress'), ('done', 'Done')]
STATUSES = [('pending', 'Pending'), ('in_progress', 'In Progress'), ('delayed', 'Delayed'), ('done', 'Done')]


class BxiSyllabusProgress(models.Model):
    _name = 'bxi.syllabus.progress'
    _description = 'Syllabus Progress per Section'
    _inherit = ['mail.thread']
    _order = 'batch_id, subject_id, sequence, chapter_id'

    chapter_id = fields.Many2one('bxi.syllabus.chapter', required=True, index=True, ondelete='cascade')
    batch_id = fields.Many2one('op.batch', string='Section', required=True, index=True, ondelete='cascade')
    class_id = fields.Many2one(related='chapter_id.class_id', store=True, string='Class')
    subject_id = fields.Many2one(related='chapter_id.subject_id', store=True, string='Subject', index=True)
    academic_year_id = fields.Many2one(related='chapter_id.academic_year_id', store=True, string='Academic Year')
    sequence = fields.Integer(related='chapter_id.sequence', store=True)
    teacher_id = fields.Many2one('op.faculty', string='Teacher', tracking=True,
                                 help='Who teaches it: set when the chapter is started or marked done.')
    state = fields.Selection(PROGRESS_STATES, default='pending', required=True, tracking=True)
    status = fields.Selection(STATUSES, compute='_compute_status',
                              help='Delayed: the end date has passed and the chapter is not done.')
    started_on = fields.Date('Started On', tracking=True)
    completed_on = fields.Date('Completed On', tracking=True)
    start_date = fields.Date('Start', tracking=True)
    end_date = fields.Date('End', tracking=True)
    shift_days = fields.Integer('Days Moved', help='School days this chapter moved later because of the calendar.')
    auto_rescheduled = fields.Boolean('Rescheduled', help='The calendar moved this chapter from its planned dates.')
    adjust_note = fields.Char('Why It Moved')

    _unique_section = models.Constraint('unique(chapter_id, batch_id)',
                                        'A chapter has one progress line per section.')

    @api.depends('state', 'end_date')
    def _compute_status(self):
        today = fields.Date.context_today(self)
        for row in self:
            if row.state != 'done' and row.end_date and row.end_date < today:
                row.status = 'delayed'
            else:
                row.status = row.state

    @api.constrains('chapter_id', 'batch_id')
    def _check_section(self):
        for row in self:
            if row.batch_id.course_id != row.chapter_id.class_id:
                raise ValidationError(_('%(section)s is not a section of %(class)s.', section=row.batch_id.display_name,
                                        **{'class': row.chapter_id.class_id.name}))

    def _bxi_set_state(self, state, teacher=None, on=None):
        """Move these rows to `state` (pending / in_progress / done) on
        `on` (default today), recording who did it."""
        on = on or fields.Date.context_today(self)
        for row in self:
            vals = {'state': state}
            if teacher:
                vals['teacher_id'] = teacher.id
            if state == 'pending':
                vals.update(started_on=False, completed_on=False)
            elif state == 'in_progress':
                vals.update(started_on=row.started_on or on, completed_on=False)
            else:
                vals.update(started_on=row.started_on or on, completed_on=on)
            row.write(vals)
