# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
from odoo import _, fields, models


class ResConfigSettings(models.TransientModel):
    _inherit = 'res.config.settings'

    bxi_demo_open = fields.Boolean(
        string='Open Demo Registration', config_parameter='bxi_demo_access.open',
        help='Anyone may register for a demo from the website or app. Turn on only on the demo database.')
    bxi_demo_days = fields.Integer(
        string='Demo Days', config_parameter='bxi_demo_access.days', default=15,
        help='How long a demo login works after approval (at most 90).')
    bxi_demo_purge_days = fields.Integer(
        string='Delete Demo Data After (days)', config_parameter='bxi_demo_access.purge_days', default=30,
        help="Days after a demo ends before the person's copied data is deleted.")
    bxi_demo_notify_emails = fields.Char(
        string='Tell About New Registrations', config_parameter='bxi_demo_access.notify_emails',
        help='Comma-separated email addresses.')
    bxi_demo_template_student_id = fields.Many2one(
        'op.student', string='Sample Student', config_parameter='bxi_demo_access.template_student_id',
        domain=[('is_demo', '=', True), ('demo_owner', '=', 0)],
        help='Demo students (and parents\' demo children) are copied from this student: section, '
             'attendance, homework and published results.')
    bxi_demo_template_teacher_id = fields.Many2one(
        'op.faculty', string='Sample Teacher', config_parameter='bxi_demo_access.template_teacher_id',
        domain=[('is_demo', '=', True), ('demo_owner', '=', 0)],
        help="Demo teachers get this teacher's classes, sections, subjects and permissions.")
    bxi_demo_max_active = fields.Integer(
        string='Running Demos At Most', config_parameter='bxi_demo_access.max_active', default=50)
    bxi_demo_max_per_day = fields.Integer(
        string='Registrations A Day', config_parameter='bxi_demo_access.max_per_day', default=20)
    bxi_demo_ai_calls = fields.Integer(
        string='AI Requests A Day (per demo)', config_parameter='bxi_demo_access.ai_calls_per_day', default=5)

    def action_bxi_demo_end_all(self):
        ended = self.env['bxi.demo.registration'].action_end_all()
        return {'type': 'ir.actions.client', 'tag': 'display_notification', 'params': {
            'title': _('Demo stopped'), 'type': 'warning', 'sticky': False,
            'message': _('Registration is closed and %s running demos were ended.') % ended,
            'next': {'type': 'ir.actions.client', 'tag': 'reload'}}}
