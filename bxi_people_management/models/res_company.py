# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
from odoo import fields, models


class ResCompany(models.Model):
    _inherit = 'res.company'

    bxi_school_medium = fields.Char(string='Medium of Instruction', default='English',
                                    help="The school's teaching language; a student's own medium overrides it.")
