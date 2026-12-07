# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""The Smart Book Curriculum screen's subject cards: what a board's
curriculum says about one subject in one class, entered by the office."""
from odoo import _, api, fields, models
from odoo.exceptions import ValidationError


class BxiCurriculumSubject(models.Model):
    _name = 'bxi.curriculum.subject'
    _description = 'Curriculum Subject'
    _order = 'class_id, sequence, subject_id, id'

    curriculum_id = fields.Many2one('bxi.curriculum', required=True, index=True, ondelete='cascade')
    board_id = fields.Many2one(related='curriculum_id.board_id', store=True)
    class_id = fields.Many2one('op.course', string='Class', required=True, index=True)
    subject_id = fields.Many2one('op.subject', string='Subject', required=True, index=True)
    academic_year_id = fields.Many2one(
        'op.academic.year', string='Academic Year', index=True,
        default=lambda self: self.env['bxi.syllabus.chapter']._default_academic_year())
    sequence = fields.Integer(default=10)
    code = fields.Char('Subject Code', help='The board\'s code for the subject, e.g. 041 for Mathematics.')
    syllabus_year = fields.Char('Syllabus Year', help='e.g. 2026-27')
    exam_duration = fields.Integer('Exam Duration (min)')
    total_marks = fields.Float('Total Marks')
    theory_marks = fields.Float('Theory Marks')
    internal_marks = fields.Float('Internal / Practical Marks')
    exam_date = fields.Date('Board Exam Date')
    description = fields.Text()
    active = fields.Boolean(default=True)
    company_id = fields.Many2one('res.company', default=lambda self: self.env.company)

    _unique_subject = models.Constraint(
        'unique(curriculum_id, class_id, subject_id, academic_year_id)',
        'This subject already has a card for this curriculum, class and year.')

    @api.depends('subject_id', 'class_id', 'code')
    def _compute_display_name(self):
        for card in self:
            name = '%s - %s' % (card.class_id.name or '', card.subject_id.name or '')
            card.display_name = '%s (%s)' % (name, card.code) if card.code else name

    @api.constrains('curriculum_id', 'class_id')
    def _check_class(self):
        for card in self:
            if card.curriculum_id.class_ids and card.class_id not in card.curriculum_id.class_ids:
                raise ValidationError(_('The class is not assigned to this curriculum.'))

    @api.constrains('total_marks', 'theory_marks', 'internal_marks', 'exam_duration')
    def _check_numbers(self):
        for card in self:
            if min(card.total_marks, card.theory_marks, card.internal_marks, card.exam_duration) < 0:
                raise ValidationError(_('Marks and duration cannot be negative.'))
            if card.total_marks and card.theory_marks + card.internal_marks > card.total_marks:
                raise ValidationError(_('Theory and internal marks cannot add up to more than the total.'))

    def _bxi_chapters(self):
        self.ensure_one()
        domain = [('class_id', '=', self.class_id.id), ('subject_id', '=', self.subject_id.id)]
        if self.academic_year_id:
            domain.append(('academic_year_id', '=', self.academic_year_id.id))
        return self.env['bxi.syllabus.chapter'].sudo().search(domain, order='sequence, id')
