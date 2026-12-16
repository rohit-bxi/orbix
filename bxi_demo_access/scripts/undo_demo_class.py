# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""Delete the demo class made by build_demo_class.py, from its undo file:

    DEMO_UNDO=/root/demo_class_undo.json odoo-bin shell -c odoo.conf -d orbix_db --no-http < undo_demo_class.py

End and purge the demo registrations first (they hold copies of the sample
people). Only records listed in the undo file are deleted, and only if
they are still marked Demo Record where the model has the mark."""
import json
import os

SCOPE = {'bxi_demo_scope': False, 'bxi_hide_demo': False, 'active_test': False, 'tracking_disable': True}
env = env(context=dict(env.context, **SCOPE), su=True)  # noqa: F821 - the shell's env
made = json.load(open(os.environ.get('DEMO_UNDO', '/tmp/demo_class_undo.json')))
running = env['bxi.demo.registration'].search([('state', '=', 'approved')])
if running:
    raise SystemExit('%s demos are still running: end them first.' % len(running))
# Newest kind first (submissions before homework, homework with its grading
# record); a second round catches what the first could not.
for attempt in (1, 2):
    failed = []
    for model in reversed(list(made)):
        records = env[model].browse(made[model]).exists()
        if 'is_demo' in records._fields:
            records = records.filtered('is_demo')
        if not records:
            continue
        try:
            with env.cr.savepoint():
                if model == 'op.assignment.sub.line' and 'state' in records._fields:
                    records.write({'state': 'draft'})  # only draft submissions may be deleted
                records.unlink()
            print('deleted %-28s %s' % (model, len(records)))
        except Exception as exc:  # noqa: BLE001 - report and go on
            failed.append(model)
            if attempt == 2:
                print('could not delete %s: %s' % (model, exc))
    if not failed:
        break
Param = env['ir.config_parameter']
for key in ('template_student_id', 'template_teacher_id', 'open'):
    Param.set_param('bxi_demo_access.%s' % key, False)
env.cr.commit()
print('Done.')
