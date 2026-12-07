# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""The cards at the top of the app's Help & Support screen (Getting
Started, Admission Support, Troubleshooting, Contact Support)."""
from odoo import fields, models

AUDIENCES = [
    ('all', 'All'),
    ('student', 'Student'),
    ('parent', 'Parent'),
    ('teacher', 'Teacher'),
]


class BxiHelpCategory(models.Model):
    _name = 'bxi.help.category'
    _description = 'Help Category'
    _order = 'sequence, id'

    name = fields.Char(required=True, translate=True)
    subtitle = fields.Char(translate=True, help='The line under the name on the card.')
    icon = fields.Char(help='Icon key the app draws, e.g. book, briefcase, help-circle, at-sign.')
    color = fields.Char(help='Card colour, e.g. #3B82F6.')
    action = fields.Selection([
        ('faqs', 'Show its FAQs'),
        ('contact', 'Open Contact Support'),
    ], default='faqs', required=True, help='What tapping the card does in the app.')
    audience = fields.Selection(AUDIENCES, default='all', required=True)
    sequence = fields.Integer(default=10)
    active = fields.Boolean(default=True)
    faq_ids = fields.One2many('bxi.faq', 'category_id', string='FAQs')
