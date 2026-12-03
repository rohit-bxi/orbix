# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""What makes an eLearning course a school's orientation program or a
lecture course: who it is for, and its materials."""
from odoo import _, api, fields, models
from odoo.exceptions import ValidationError

KINDS = [('course', 'eLearning Course'), ('orientation', 'Orientation Program'), ('lecture', 'Classroom Lectures')]
# Families reach these through the app only, by class: they are never open
# on the website, whatever the form says.
PRIVATE = {'visibility': 'members', 'enroll': 'invite'}


class SlideChannel(models.Model):
    _inherit = 'slide.channel'

    bxi_kind = fields.Selection(KINDS, string='Used As', default='course', required=True, index=True)
    bxi_class_ids = fields.Many2many(
        'op.course', 'bxi_slide_channel_class_rel', 'channel_id', 'course_id', string='School Classes',
        help='Who sees it in the app. An orientation program without a class is for the whole school.')
    bxi_section_ids = fields.Many2many(
        'op.batch', 'bxi_slide_channel_section_rel', 'channel_id', 'batch_id', string='School Sections',
        domain="[('course_id', 'in', bxi_class_ids)]", help='Empty = every section of the classes.')
    bxi_subject_id = fields.Many2one('op.subject', string='Subject')
    bxi_teacher_id = fields.Many2one('op.faculty', string='Teacher', help='Gets the questions students ask.')
    bxi_company_id = fields.Many2one('res.company', string='School', default=lambda self: self.env.company)
    bxi_material_ids = fields.One2many('bxi.learning.material', 'channel_id', string='Materials')

    @api.constrains('bxi_kind', 'bxi_class_ids', 'bxi_section_ids')
    def _check_bxi_audience(self):
        for channel in self:
            if channel.bxi_kind == 'lecture' and not channel.bxi_class_ids:
                raise ValidationError(_('Choose the class the lectures are for.'))
            if channel.bxi_section_ids.course_id - channel.bxi_class_ids:
                raise ValidationError(_('Every section must belong to one of the classes.'))

    @api.model_create_multi
    def create(self, vals_list):
        default = self.env.context.get('default_bxi_kind')
        for vals in vals_list:
            if vals.get('bxi_kind', default) in ('orientation', 'lecture'):
                vals.update(PRIVATE)
        return super().create(vals_list)

    def write(self, vals):
        if not {'bxi_kind', 'visibility', 'enroll'} & set(vals):
            return super().write(vals)
        school = self.filtered(lambda c: vals.get('bxi_kind', c.bxi_kind) in ('orientation', 'lecture'))
        if school:
            super(SlideChannel, school).write(dict(vals, **PRIVATE))
        if self - school:
            super(SlideChannel, self - school).write(vals)
        return True

    @api.model
    def _bxi_for_student(self, student, kind):
        """The published programs/courses (sudo) meant for this student: of
        their class and section, or - orientation only - of the whole
        school. The ones made for the class come first."""
        student = student.sudo()
        enrollment = student.course_detail_ids.filtered(lambda line: line.state == 'running')[:1]
        company = student.partner_id.company_id or self.env.company
        domain = [('bxi_kind', '=', kind), ('is_published', '=', True), ('bxi_company_id', 'in', [False, company.id])]
        if kind == 'orientation':
            domain += ['|', ('bxi_class_ids', '=', False), ('bxi_class_ids', 'in', enrollment.course_id.ids)]
        else:
            domain += [('bxi_class_ids', 'in', enrollment.course_id.ids or [0])]
        channels = self.sudo().search(domain, order='sequence, name, id')

        def meant(channel):
            sections = channel.bxi_section_ids.filtered(lambda s: s.course_id == enrollment.course_id)
            return not sections or enrollment.batch_id in sections

        return channels.filtered(meant).sorted(lambda c: not c.bxi_class_ids)

    def _bxi_lessons(self):
        """Published lessons (sudo), in order."""
        return self.env['slide.slide'].sudo().search(
            [('channel_id', 'in', self.ids), ('website_published', '=', True), ('is_category', '=', False)],
            order='sequence, id')
