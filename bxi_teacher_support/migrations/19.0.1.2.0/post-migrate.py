# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""FAQs grouped by free text get the help category of that name (made
when missing, after the seeded cards)."""
from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    Category = env['bxi.help.category'].with_context(active_test=False)
    faqs = env['bxi.faq'].with_context(active_test=False).search([('category_id', '=', False), ('category', '!=', False)])
    for name in sorted({(faq.category or '').strip() for faq in faqs} - {''}):
        category = Category.search([('name', '=ilike', name)], limit=1) or Category.create(
            {'name': name, 'sequence': 100})
        faqs.filtered(lambda f: (f.category or '').strip() == name).category_id = category
