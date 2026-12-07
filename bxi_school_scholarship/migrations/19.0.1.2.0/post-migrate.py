# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""Programs made before the application form keep asking what they asked:
no Personal / Academic sections, and their "The Family Must Provide" boxes
become document slots that the files already sent belong to."""
from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    programs = env['bxi.scholarship.program'].with_context(active_test=False).search([])
    programs.write({'form_personal': False, 'form_academic': False})
    programs._sync_legacy_slots()
    for program in programs:
        slots = {slot.legacy_doc_type: slot for slot in program.document_requirement_ids if slot.legacy_doc_type}
        documents = env['bxi.student.scholarship.document'].search([
            ('scholarship_id.program_id', '=', program.id), ('requirement_id', '=', False),
            ('doc_type', 'in', list(slots))])
        for document in documents:
            document.requirement_id = slots[document.doc_type]
