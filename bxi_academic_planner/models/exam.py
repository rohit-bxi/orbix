# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""The chapters an online test covers (Assessment Planning's "Linked
Chapters")."""
from odoo import _, api, fields, models
from odoo.exceptions import ValidationError


class BxiExam(models.Model):
    _inherit = 'bxi.exam'

    chapter_ids = fields.Many2many(
        'bxi.syllabus.chapter', 'bxi_exam_chapter_rel', 'exam_id', 'chapter_id', string='Linked Chapters',
        domain="[('class_id', '=', class_id), ('subject_id', '=', subject_id)]")

    @api.constrains('chapter_ids', 'class_id', 'subject_id')
    def _check_bxi_chapters(self):
        for exam in self:
            outside = exam.chapter_ids.filtered(
                lambda c, e=exam: c.class_id != e.class_id or c.subject_id != e.subject_id)
            if outside:
                raise ValidationError(_('%(chapter)s is not a chapter of %(subject)s for %(class)s.',
                                        chapter=outside[0].display_name, subject=exam.subject_id.name,
                                        **{'class': exam.class_id.name}))
