# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
from odoo import fields, models


class BxiStudentDoubt(models.Model):
    _inherit = 'bxi.student.doubt'

    bxi_slide_id = fields.Many2one('slide.slide', string='Lecture', ondelete='set null')
