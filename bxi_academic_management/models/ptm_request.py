# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError


class BxiPtmRequest(models.Model):
    """A parent asks for a meeting with a teacher (the report card's
    "Schedule Parent Teacher Meeting"); the school sets the time."""
    _name = 'bxi.ptm.request'
    _description = 'Parent-Teacher Meeting Request'
    _inherit = ['mail.thread']
    _order = 'create_date desc, id desc'
    _rec_name = 'student_id'

    student_id = fields.Many2one('op.student', string='Student', required=True, index=True, ondelete='cascade',
                                 tracking=True)
    parent_id = fields.Many2one('op.parent', string='Parent', ondelete='set null')
    requested_by = fields.Many2one('res.users', string='Requested By', default=lambda self: self.env.user,
                                   readonly=True, copy=False)
    teacher_id = fields.Many2one('op.faculty', string='Teacher', required=True, tracking=True)
    subject_id = fields.Many2one('op.subject', string='Subject')
    reason = fields.Text()
    preferred_date = fields.Date()
    preferred_time = fields.Selection([('morning', 'Morning'), ('afternoon', 'Afternoon'), ('evening', 'Evening')])
    state = fields.Selection([
        ('pending', 'Pending'), ('confirmed', 'Confirmed'), ('declined', 'Declined'),
    ], default='pending', required=True, readonly=True, copy=False, tracking=True)
    meeting_datetime = fields.Datetime(string='Meeting Time', copy=False, tracking=True)
    venue = fields.Char(copy=False, tracking=True)
    reply = fields.Text(string='Message to the Parent', copy=False)
    company_id = fields.Many2one('res.company', default=lambda self: self.env.company)

    # In the database, so that two taps cannot ask twice.
    _unique_pending = models.UniqueIndex(
        "(student_id, teacher_id) WHERE state = 'pending'",
        'There is already an open request for this teacher.')

    @api.constrains('meeting_datetime', 'state')
    def _check_meeting(self):
        for request in self:
            if request.state == 'confirmed' and not request.meeting_datetime:
                raise ValidationError(_('Set the meeting time.'))

    def action_confirm(self):
        for request in self:
            if request.state != 'pending':
                raise UserError(_('Only a pending request can be confirmed.'))
            if not request.meeting_datetime or request.meeting_datetime < fields.Datetime.now():
                raise UserError(_('Set a meeting time in the future first.'))
        self.write({'state': 'confirmed'})

    def action_decline(self):
        for request in self:
            if request.state != 'pending':
                raise UserError(_('Only a pending request can be declined.'))
        self.write({'state': 'declined', 'meeting_datetime': False})
