# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""A syllabus chapter: one step of a class's subject in an academic year
("Ch 1: Number Systems", 1-15 Apr, 12 periods). Every section of the class
follows the same list; how far each section has got is kept on
bxi.syllabus.progress."""
from odoo import _, api, fields, models
from odoo.exceptions import ValidationError


class BxiSyllabusChapter(models.Model):
    _name = 'bxi.syllabus.chapter'
    _description = 'Syllabus Chapter'
    _inherit = ['mail.thread']
    _order = 'academic_year_id desc, class_id, subject_id, sequence, id'

    name = fields.Char('Chapter', required=True, tracking=True)
    code = fields.Char('Code', tracking=True, help='As shown before the name, e.g. "Ch 1".')
    sequence = fields.Integer(default=10)
    class_id = fields.Many2one('op.course', string='Class', required=True, index=True, tracking=True)
    subject_id = fields.Many2one('op.subject', string='Subject', required=True, index=True, tracking=True)
    academic_year_id = fields.Many2one(
        'op.academic.year', string='Academic Year', required=True, index=True, tracking=True,
        default=lambda self: self._default_academic_year())
    curriculum_id = fields.Many2one('bxi.curriculum', string='Curriculum', tracking=True)
    planned_start = fields.Date('Planned Start', tracking=True)
    planned_end = fields.Date('Planned End', tracking=True)
    planned_periods = fields.Integer('Planned Periods', tracking=True)
    description = fields.Text('Description')
    active = fields.Boolean(default=True)
    company_id = fields.Many2one('res.company', default=lambda self: self.env.company)

    progress_ids = fields.One2many('bxi.syllabus.progress', 'chapter_id', string='Progress per Section')
    lesson_plan_ids = fields.One2many('bxi.lesson.plan', 'chapter_id', string='Lesson Plans')
    sections_done = fields.Integer('Sections Done', compute='_compute_sections_done')

    @api.model
    def _default_academic_year(self):
        today = fields.Date.context_today(self)
        return self.env['op.academic.year'].search(
            [('start_date', '<=', today), ('end_date', '>=', today)], limit=1, order='start_date desc')

    @api.depends('code', 'name')
    def _compute_display_name(self):
        for chapter in self:
            chapter.display_name = '%s: %s' % (chapter.code, chapter.name) if chapter.code else chapter.name

    @api.depends('progress_ids.state')
    def _compute_sections_done(self):
        for chapter in self:
            chapter.sections_done = len(chapter.progress_ids.filtered(lambda p: p.state == 'done'))

    @api.constrains('planned_start', 'planned_end', 'academic_year_id')
    def _check_dates(self):
        for chapter in self:
            if chapter.planned_start and chapter.planned_end and chapter.planned_end < chapter.planned_start:
                raise ValidationError(_('The planned end cannot be before the planned start.'))
            year = chapter.academic_year_id
            for day in (chapter.planned_start, chapter.planned_end):
                if day and year and not year.start_date <= day <= year.end_date:
                    raise ValidationError(_('%(chapter)s: planned dates must fall in %(year)s.',
                                            chapter=chapter.name, year=year.name))

    @api.constrains('class_id', 'subject_id')
    def _check_subject(self):
        for chapter in self:
            listed = chapter.class_id.subject_ids
            if listed and chapter.subject_id not in listed:
                raise ValidationError(_('%(subject)s is not a subject of %(class)s.', subject=chapter.subject_id.name,
                                        **{'class': chapter.class_id.name}))

    @api.constrains('name', 'class_id', 'subject_id', 'academic_year_id')
    def _check_unique(self):
        for chapter in self:
            twin = self.search([
                ('id', '!=', chapter.id), ('name', '=ilike', chapter.name), ('class_id', '=', chapter.class_id.id),
                ('subject_id', '=', chapter.subject_id.id), ('academic_year_id', '=', chapter.academic_year_id.id),
            ], limit=1)
            if twin:
                raise ValidationError(_('%(chapter)s is already a chapter of %(subject)s for %(class)s.',
                                        chapter=chapter.name, subject=chapter.subject_id.name,
                                        **{'class': chapter.class_id.name}))

    # -- progress rows ------------------------------------------------------------

    def _sections(self):
        """The class's sections that follow this chapter: current ones,
        and any the chapter already has progress for."""
        self.ensure_one()
        sections = self.env['op.batch'].sudo().search([('course_id', '=', self.class_id.id)])
        return sections | self.progress_ids.batch_id

    def _ensure_progress(self, batches=None):
        """A progress row for every (chapter, section) pair: the sections
        given, or all the class's sections. Returns the rows."""
        Progress = self.env['bxi.syllabus.progress'].sudo()
        rows = Progress
        for chapter in self:
            wanted = batches.filtered(lambda b, c=chapter: b.course_id == c.class_id) if batches is not None \
                else chapter._sections()
            have = chapter.progress_ids
            missing = wanted - have.batch_id
            if missing:
                have |= Progress.create([{
                    'chapter_id': chapter.id, 'batch_id': batch.id,
                    'start_date': chapter.planned_start, 'end_date': chapter.planned_end,
                } for batch in missing])
            rows |= have.filtered(lambda p, w=wanted: p.batch_id in w)
        return rows

    @api.model_create_multi
    def create(self, vals_list):
        chapters = super().create(vals_list)
        chapters._ensure_progress()
        chapters._bxi_replan()
        return chapters

    def write(self, vals):
        moved = {'class_id', 'subject_id', 'academic_year_id'} & set(vals)
        groups = self._bxi_groups() if moved else set()
        if 'class_id' in vals:
            changed = self.filtered(lambda c: c.class_id.id != vals['class_id'])
            if changed.progress_ids.filtered(lambda p: p.state != 'pending'):
                raise ValidationError(_('A section has started this chapter: it cannot move to another class.'))
            # The old class's sections leave it.
            changed.progress_ids.sudo().unlink()
        res = super().write(vals)
        if moved or 'active' in vals:
            self.filtered('active')._ensure_progress()
        if moved or {'planned_start', 'planned_end', 'sequence', 'active'} & set(vals):
            self.env['bxi.academic.planner']._replan_groups(groups | self._bxi_groups())
        return res

    def unlink(self):
        groups = self._bxi_groups()
        res = super().unlink()
        self.env['bxi.academic.planner']._replan_groups(groups)
        return res

    def _bxi_groups(self):
        """{(section id, subject id, year id)} these chapters belong to."""
        return {(row.batch_id.id, chapter.subject_id.id, chapter.academic_year_id.id)
                for chapter in self.sudo() for row in chapter.progress_ids}

    def _bxi_replan(self):
        self.env['bxi.academic.planner']._replan_groups(self._bxi_groups())
