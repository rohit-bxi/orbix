# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""Request Book Access: a reader asks for a book in a format, for a
number of days and a purpose; once the librarian approves, the book opens
for them until the access ends."""
from datetime import timedelta

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError

FORMATS = [('pdf', 'PDF'), ('epub', 'EPUB'), ('both', 'Both')]
ACCESS_DAYS = (15, 30, 90)
DEFAULT_ACCESS_DAYS = 30
PURPOSES = [
    ('course_study', 'Course Study Material'), ('lesson_planning', 'Lesson Planning'),
    ('research', 'Research / Project'), ('exam_preparation', 'Exam Preparation'),
    ('reference', 'Reference'), ('personal', 'Personal Reading'), ('other', 'Other'),
]
NOTIFY_CATEGORY = 'library_request'


class BxiLibraryBookRequest(models.Model):
    _name = 'bxi.library.book.request'
    _description = 'Library Book Request'
    _inherit = ['mail.thread']
    _order = 'create_date desc'

    name = fields.Char(string='Request ID', copy=False, readonly=True, default=lambda self: _('New'))
    requester_user_id = fields.Many2one('res.users', string='Requested By', required=True, readonly=True)
    teacher_id = fields.Many2one('op.faculty', string='Teacher')
    media_id = fields.Many2one('op.media', string='Book / Resource', required=True, tracking=True)
    reason = fields.Text()
    student_id = fields.Many2one('op.student', string='Student', help='Set when a student asks.')
    course_id = fields.Many2one('op.course', string='Class / Grade')
    subject_id = fields.Many2one('op.subject', string='Subject / Course')
    book_format = fields.Selection(FORMATS, string='Preferred Format', default='pdf', tracking=True)
    access_days = fields.Integer(string='Access Duration (days)', default=DEFAULT_ACCESS_DAYS, tracking=True)
    purpose = fields.Selection(PURPOSES, string='Purpose of Request')
    notes = fields.Text(string='Additional Notes')
    terms_accepted = fields.Boolean(string='Accepted the Terms', readonly=True)
    access_start = fields.Datetime(readonly=True, copy=False)
    access_end = fields.Datetime(readonly=True, copy=False, index=True)
    status = fields.Selection([
        ('pending', 'Pending Review'),
        ('approved', 'Approved'),
        ('rejected', 'Rejected'),
    ], default='pending', required=True, tracking=True)
    reviewed_by = fields.Many2one('res.users', readonly=True, copy=False)
    reviewed_at = fields.Datetime(readonly=True, copy=False)
    review_notes = fields.Text(readonly=True, copy=False)

    @api.constrains('access_days')
    def _check_access_days(self):
        for request in self:
            if request.access_days and request.access_days not in ACCESS_DAYS:
                raise ValidationError(_('Access lasts %s days.', ' / '.join(map(str, ACCESS_DAYS))))

    def _bxi_access_active(self):
        self.ensure_one()
        return self.status == 'approved' and bool(self.access_end) and self.access_end > fields.Datetime.now()

    @api.model
    def _bxi_active_access(self, user, media):
        """Whether `user` holds an approved request for `media` whose access
        has not ended."""
        return bool(self.sudo().search_count([
            ('requester_user_id', '=', user.id), ('media_id', '=', media.id), ('status', '=', 'approved'),
            ('access_end', '>', fields.Datetime.now())], limit=1))

    def _bxi_notify_requester(self):
        """A system notice to the requester, whoever reviews."""
        for request in self.sudo():
            if request.status == 'approved':
                title = _('Book access approved: %s', request.media_id.name)
                body = _('You can read it until %s.', fields.Date.to_string(request.access_end.date())) \
                    if request.access_end else None
            else:
                title = _('Book request declined: %s', request.media_id.name)
                body = request.review_notes or None
            self.env['bxi.notification'].sudo()._notify(request.requester_user_id, title, body,
                                                          category=NOTIFY_CATEGORY, record=request)

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get('name', _('New')) == _('New'):
                vals['name'] = self.env['ir.sequence'].next_by_code('bxi.library.book.request') or _('New')
        return super().create(vals_list)

    def action_approve(self, notes=None):
        for request in self:
            if request.status != 'pending':
                raise UserError(_('Only a pending request can be approved.'))
            now = fields.Datetime.now()
            request.write({
                'status': 'approved', 'reviewed_by': self.env.user.id,
                'reviewed_at': now, 'review_notes': notes,
                'access_start': now, 'access_end': now + timedelta(days=request.access_days or DEFAULT_ACCESS_DAYS),
            })
        self._bxi_notify_requester()

    def action_reject(self, notes=None):
        for request in self:
            if request.status != 'pending':
                raise UserError(_('Only a pending request can be rejected.'))
            request.write({
                'status': 'rejected', 'reviewed_by': self.env.user.id,
                'reviewed_at': fields.Datetime.now(), 'review_notes': notes,
            })
        self._bxi_notify_requester()
