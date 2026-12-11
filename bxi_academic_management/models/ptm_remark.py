# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
from odoo import _, api, fields, models
from odoo.exceptions import ValidationError

MAX_PTM_REMARK = 1000


class BxiPtmRemark(models.Model):
    """What a teacher noted about one student at a PTM - the parent app's
    "Previous PTM: Remarks". One per meeting, student and teacher."""
    _name = 'bxi.ptm.remark'
    _description = 'PTM Remark'
    _order = 'meeting_date desc, id desc'
    _rec_name = 'student_id'

    meeting_id = fields.Many2one('bxi.ptm.meeting', string='PTM', required=True, index=True, ondelete='cascade')
    meeting_date = fields.Datetime(related='meeting_id.start_datetime', store=True, string='PTM Date')
    student_id = fields.Many2one('op.student', string='Student', required=True, index=True, ondelete='cascade')
    faculty_id = fields.Many2one(
        'op.faculty', string='Teacher', required=True, ondelete='restrict',
        default=lambda self: self.env['op.faculty'].search([('user_id', '=', self.env.uid)], limit=1))
    remark = fields.Text(required=True)
    company_id = fields.Many2one('res.company', default=lambda self: self.env.company)

    _unique_remark = models.Constraint(
        'UNIQUE(meeting_id, student_id, faculty_id)',
        'A teacher writes one remark per student and PTM: edit the existing one.')

    @api.constrains('remark')
    def _check_remark(self):
        for record in self:
            if not (record.remark or '').strip():
                raise ValidationError(_('Write the remark.'))
            if len(record.remark) > MAX_PTM_REMARK:
                raise ValidationError(_('A remark can be at most %s characters.', MAX_PTM_REMARK))
