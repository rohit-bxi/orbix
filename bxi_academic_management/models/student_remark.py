# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
from odoo import _, api, fields, models
from odoo.exceptions import ValidationError

MAX_REMARK = 1000


class BxiStudentRemark(models.Model):
    """A teacher's remark on a student's report card: one per teacher,
    subject (empty = general) and academic year."""
    _name = 'bxi.student.remark'
    _description = 'Report Card Remark'
    _order = 'remark_date desc, id desc'
    _rec_name = 'student_id'

    student_id = fields.Many2one('op.student', string='Student', required=True, index=True, ondelete='cascade')
    faculty_id = fields.Many2one(
        'op.faculty', string='Teacher', required=True, ondelete='restrict',
        default=lambda self: self.env['op.faculty'].search([('user_id', '=', self.env.uid)], limit=1))
    subject_id = fields.Many2one('op.subject', string='Subject', help='Empty = a general remark.')
    academic_year_id = fields.Many2one('op.academic.year', string='Academic Year', required=True,
                                       default=lambda self: self._default_academic_year())
    remark = fields.Text(required=True)
    remark_date = fields.Date(string='Date', required=True, default=fields.Date.context_today)
    company_id = fields.Many2one('res.company', default=lambda self: self.env.company)

    _unique_remark = models.UniqueIndex(
        '(student_id, faculty_id, COALESCE(subject_id, 0), academic_year_id)',
        'This teacher already wrote a remark here: change that one.')

    @api.model
    def _default_academic_year(self):
        today = fields.Date.context_today(self)
        return self.env['op.academic.year'].search(
            [('start_date', '<=', today), ('end_date', '>=', today)], order='start_date desc', limit=1)

    @api.constrains('remark')
    def _check_remark(self):
        for record in self:
            if not (record.remark or '').strip():
                raise ValidationError(_('Write the remark.'))
            if len(record.remark) > MAX_REMARK:
                raise ValidationError(_('A remark is limited to %s characters.', MAX_REMARK))
