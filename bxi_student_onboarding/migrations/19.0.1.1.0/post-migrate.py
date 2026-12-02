# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
from odoo.addons.bxi_student_onboarding.models.student_onboarding import split_name


def migrate(cr, version):
    """Fill the new first / middle / last name from the full name."""
    cr.execute("SELECT id, full_name FROM bxi_student_onboarding WHERE full_name IS NOT NULL AND first_name IS NULL")
    for record_id, full_name in cr.fetchall():
        cr.execute(
            "UPDATE bxi_student_onboarding SET first_name = %s, middle_name = %s, last_name = %s WHERE id = %s",
            [part or None for part in split_name(full_name)] + [record_id])
