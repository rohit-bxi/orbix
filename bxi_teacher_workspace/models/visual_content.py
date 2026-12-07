# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""Interactive Visual Content: a diagram, animation, chart or simulation a
teacher uploads or links, with labels placed on it, an explanation and
how students may interact with it."""
from odoo import _, api, fields, models
from odoo.exceptions import ValidationError

CONTENT_TYPES = [('diagram', 'Diagram'), ('animation', 'Animation'), ('chart', 'Chart'),
                 ('simulation', 'Simulation')]


class BxiVisualContent(models.Model):
    _name = 'bxi.visual.content'
    _description = 'Interactive Visual Content'
    _inherit = ['mail.thread']
    _order = 'write_date desc, id desc'

    name = fields.Char('Title', required=True, tracking=True)
    teacher_id = fields.Many2one('op.faculty', string='Teacher', index=True, tracking=True)
    class_id = fields.Many2one('op.course', string='Class', required=True, index=True)
    batch_ids = fields.Many2many('op.batch', 'bxi_visual_content_batch_rel', 'content_id', 'batch_id',
                                 string='Sections', help='Empty: every section of the class.')
    subject_id = fields.Many2one('op.subject', string='Subject', required=True, index=True)
    chapter_id = fields.Many2one('bxi.syllabus.chapter', string='Chapter', ondelete='set null')
    topic = fields.Char('Topic')
    content_type = fields.Selection(CONTENT_TYPES, required=True, default='diagram')
    attachment_id = fields.Many2one('ir.attachment', string='File', ondelete='set null')
    url = fields.Char('Link', help='A video, animation or simulation page, used when there is no file.')
    explanation = fields.Text('Explanation')
    label_ids = fields.One2many('bxi.visual.content.label', 'content_id', string='Labels', copy=True)
    enable_zoom = fields.Boolean('Zoom and Pan', default=True)
    show_labels = fields.Boolean('Show Labels', default=True)
    enable_step_through = fields.Boolean('Step Through', default=False,
                                         help='Students reveal the labels one at a time.')
    mode = fields.Selection([('view_only', 'View Only'), ('interactive', 'Interactive')], default='interactive',
                            required=True)
    state = fields.Selection([('draft', 'Draft'), ('published', 'Published')], default='draft', required=True,
                             tracking=True)
    publish_date = fields.Datetime('Published On', copy=False)
    active = fields.Boolean(default=True)
    company_id = fields.Many2one('res.company', default=lambda self: self.env.company)

    @api.constrains('batch_ids', 'class_id')
    def _check_sections(self):
        for content in self:
            if content.batch_ids.filtered(lambda b: b.course_id != content.class_id):
                raise ValidationError(_('Every section must belong to the class.'))

    @api.constrains('chapter_id', 'class_id', 'subject_id')
    def _check_chapter(self):
        for content in self.filtered('chapter_id'):
            if (content.chapter_id.class_id, content.chapter_id.subject_id) != (content.class_id, content.subject_id):
                raise ValidationError(_('The chapter must be from the class and subject.'))

    @api.constrains('state', 'attachment_id', 'url')
    def _check_source(self):
        for content in self.filtered(lambda c: c.state == 'published'):
            if not content.attachment_id and not content.url:
                raise ValidationError(_('Add a file or a link before publishing.'))

    def action_publish(self):
        self.write({'state': 'published', 'publish_date': fields.Datetime.now()})

    def action_unpublish(self):
        self.write({'state': 'draft'})

    @api.model
    def _bxi_student_domain(self, enrollment):
        return [('state', '=', 'published'), ('class_id', '=', enrollment.course_id.id),
                '|', ('batch_ids', '=', False), ('batch_ids', 'in', enrollment.batch_id.ids)]


class BxiVisualContentLabel(models.Model):
    _name = 'bxi.visual.content.label'
    _description = 'Visual Content Label'
    _order = 'content_id, sequence, id'

    content_id = fields.Many2one('bxi.visual.content', required=True, index=True, ondelete='cascade')
    sequence = fields.Integer(default=10)
    text = fields.Char(required=True)
    description = fields.Text()
    x = fields.Float('X (%)', help='From the left edge, 0-100.')
    y = fields.Float('Y (%)', help='From the top edge, 0-100.')

    @api.constrains('x', 'y')
    def _check_position(self):
        for label in self:
            if not (0 <= label.x <= 100 and 0 <= label.y <= 100):
                raise ValidationError(_('A label\'s position must be between 0 and 100%.'))
