# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
from odoo import fields, models


class ResCompany(models.Model):
    _inherit = 'res.company'

    bxi_onboarding_auto_admit = fields.Boolean(
        string='Admit Website Applications Automatically', default=True,
        help='An admission form sent from the school website creates the student and the parents at once. '
             'One that needs a person (a phone number already in the system under another name, an email '
             'used by somebody else) waits on the Upload Documents step for the office.')


class ResConfigSettings(models.TransientModel):
    _inherit = 'res.config.settings'

    bxi_onboarding_auto_admit = fields.Boolean(related='company_id.bxi_onboarding_auto_admit', readonly=False)
