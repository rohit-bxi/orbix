# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).

from odoo import fields, models


class OpCourse(models.Model):
    _inherit = 'op.course'

    bxi_previous_docs_optional = fields.Boolean(
        string='TC and Marksheet Optional',
        help='Tick for the first classes (Nursery, KG, Class 1): the website admission form then does not ask for '
             'a marksheet and TC of the previous school.')
