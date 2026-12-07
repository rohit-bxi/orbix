# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).

from odoo import fields, models

from .help_category import AUDIENCES


class BxiFaq(models.Model):
    _name = 'bxi.faq'
    _description = 'Frequently Asked Question'
    _order = 'sequence, id'

    question = fields.Char(required=True)
    answer = fields.Html(required=True)
    category_id = fields.Many2one('bxi.help.category', string='Help Category', index=True, ondelete='set null')
    category = fields.Char(help='Free-text group of older FAQs; the help category replaces it.')
    audience = fields.Selection(AUDIENCES, default='all', required=True)
    featured = fields.Boolean(help='Listed on the Help screen itself, not only under its category.')
    video_url = fields.Char(string='Video Guide URL', help='A step-by-step video for this question.')
    attachment_ids = fields.Many2many(
        'ir.attachment', 'bxi_faq_attachment_rel', 'faq_id', 'attachment_id', string='Guides',
        help='Files the app offers with the answer (PDF guides, screenshots).')
    sequence = fields.Integer(default=10)
    active = fields.Boolean(default=True)
