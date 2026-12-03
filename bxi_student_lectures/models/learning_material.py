# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
import base64
import os

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError

MATERIAL_KINDS = [
    ('slides', 'Slides'), ('code', 'Code Examples'), ('practice', 'Practice Problems'), ('reading', 'Reading'),
    ('syllabus', 'Syllabus'), ('map', 'Campus Map'), ('handbook', 'Handbook'), ('other', 'Other'),
]


def check_link(link):
    if link and not link.lower().startswith(('http://', 'https://')):
        raise ValidationError(_('A link must start with http:// or https://.'))


class BxiLearningMaterial(models.Model):
    """A file or link of a program/course, or of one of its lessons."""
    _name = 'bxi.learning.material'
    _description = 'Learning Material'
    _order = 'sequence, id'

    channel_id = fields.Many2one('slide.channel', string='Course', required=True, index=True, ondelete='cascade',
                                 compute='_compute_channel_id', store=True, readonly=False, precompute=True)
    slide_id = fields.Many2one('slide.slide', string='Lecture', index=True, ondelete='cascade',
                               help='Empty = for the whole course.')
    sequence = fields.Integer(default=10)
    name = fields.Char(required=True)
    description = fields.Char()
    kind = fields.Selection(MATERIAL_KINDS, required=True, default='other')
    file = fields.Binary(attachment=True)
    file_name = fields.Char()
    file_size = fields.Integer(readonly=True)
    link = fields.Char(help='Instead of a file.')

    @api.depends('slide_id')
    def _compute_channel_id(self):
        for material in self:
            if material.slide_id:
                material.channel_id = material.slide_id.channel_id

    # name: also checked when neither is given.
    @api.constrains('name', 'file', 'link')
    def _check_content(self):
        for material in self:
            check_link(material.link)
            if bool(material.file) == bool(material.link):
                raise ValidationError(_('Give either a file or a link.'))

    @api.constrains('slide_id', 'channel_id')
    def _check_channel(self):
        for material in self:
            if material.slide_id and material.slide_id.channel_id != material.channel_id:
                raise ValidationError(_('The lecture belongs to another course.'))

    @api.model_create_multi
    def create(self, vals_list):
        return super().create([self._with_size(vals) for vals in vals_list])

    def write(self, vals):
        return super().write(self._with_size(vals))

    @api.model
    def _with_size(self, vals):
        if 'file' not in vals:
            return vals
        return dict(vals, file_size=len(base64.b64decode(vals['file'] or b'')))

    def _file_title(self):
        """The name a download gets: the material's, with the file's type."""
        extension = os.path.splitext(self.file_name or '')[1]
        name = (self.name or 'file').replace('/', '-').replace('\\', '-').strip() or 'file'
        return name if name.lower().endswith(extension.lower()) else name + extension
