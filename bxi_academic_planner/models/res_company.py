# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
from odoo import fields, models

AUTO_ADJUST_HELP = ('When a holiday, an exam, an event or a parent-teacher meeting takes school days from a '
                    'section, its remaining syllabus chapters move later by the days lost. Lesson plans keep '
                    'their dates and are shown as conflicts for the teacher.')


class ResCompany(models.Model):
    _inherit = 'res.company'

    bxi_auto_adjust_lessons = fields.Boolean(
        string='Auto Adjust Lessons', default=True, help=AUTO_ADJUST_HELP)


class ResConfigSettings(models.TransientModel):
    _inherit = 'res.config.settings'

    bxi_auto_adjust_lessons = fields.Boolean(related='company_id.bxi_auto_adjust_lessons', readonly=False,
                                             help=AUTO_ADJUST_HELP)
