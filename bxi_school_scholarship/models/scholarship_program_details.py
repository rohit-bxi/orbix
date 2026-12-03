# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""What the app shows about a program before and after applying: its
eligibility list, its application process and helpful resources."""
from odoo import _, api, fields, models
from odoo.exceptions import ValidationError

STEP_KINDS = [
    ('application', 'Application form'),
    ('documents', 'Required documents'),
    ('interview', 'Interview'),
    ('decision', 'Review and decision'),
    ('other', 'Other'),
]
# The office marks these; the rest follow the application by themselves.
MANUAL_STEP_KINDS = ('interview', 'other')


class ScholarshipEligibility(models.Model):
    _name = 'bxi.scholarship.eligibility'
    _description = 'Scholarship Eligibility Requirement'
    _order = 'program_id, sequence, id'

    program_id = fields.Many2one('bxi.scholarship.program', required=True, ondelete='cascade', index=True)
    sequence = fields.Integer(default=10)
    kind = fields.Selection([('academic', 'Academic'), ('additional', 'Additional')], required=True, default='academic')
    name = fields.Char(string='Requirement', required=True)


class ScholarshipStep(models.Model):
    _name = 'bxi.scholarship.step'
    _description = 'Scholarship Application Step'
    _order = 'program_id, sequence, id'

    program_id = fields.Many2one('bxi.scholarship.program', required=True, ondelete='cascade', index=True)
    sequence = fields.Integer(default=10)
    name = fields.Char(required=True)
    description = fields.Char()
    kind = fields.Selection(STEP_KINDS, required=True, default='other',
                            help='Application, documents and decision are ticked automatically; '
                                 'the office ticks interview and other steps on the application.')


class ScholarshipResource(models.Model):
    _name = 'bxi.scholarship.resource'
    _description = 'Scholarship Resource'
    _order = 'sequence, id'

    name = fields.Char(required=True)
    description = fields.Char()
    sequence = fields.Integer(default=10)
    program_id = fields.Many2one('bxi.scholarship.program', ondelete='cascade', index=True,
                                 help='Leave empty for a resource that fits every scholarship.')
    url = fields.Char(string='Link')
    file = fields.Binary(attachment=True)
    file_name = fields.Char()
    active = fields.Boolean(default=True)
    company_id = fields.Many2one('res.company', default=lambda self: self.env.company)

    @api.constrains('name', 'url', 'file')
    def _check_source(self):
        for resource in self:
            if not resource.url and not resource.file:
                raise ValidationError(_('Add a link or a file to the resource "%s".', resource.name))
            if resource.url and not resource.url.lower().startswith(('http://', 'https://')):
                raise ValidationError(_('The link must start with http:// or https://.'))
