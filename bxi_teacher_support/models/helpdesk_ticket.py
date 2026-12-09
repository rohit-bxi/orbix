# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""Tickets from the app: where they were started (Live Chat, Email
Support, a form) and a push to the app when the desk answers."""
from odoo import _, api, fields, models
from odoo.tools import html2plaintext

CHANNELS = [('app', 'App Form'), ('chat', 'Live Chat'), ('email', 'Email')]
REPLY_CATEGORY = 'support_reply'
# The app's Related Module dropdown.
RELATED_MODULES = [
    ('attendance', 'Attendance'), ('homework', 'Homework & Assignments'), ('exams', 'Exams & Results'),
    ('timetable', 'Timetable'), ('calendar', 'Calendar & Events'), ('library', 'Library'),
    ('fees', 'Fees'), ('reports', 'Reports & Report Card'), ('notes', 'Notes & Lessons'),
    ('messages', 'Messages & Notifications'), ('profile', 'Profile & Account'), ('login', 'Login'),
    ('other', 'Other'),
]
# Homework and exams a ticket may name, when their apps are installed.
ASSESSMENT_MODELS = [('op.assignment', 'Homework'), ('op.exam', 'Exam')]


class HelpdeskTicket(models.Model):
    _inherit = 'helpdesk.ticket'

    bxi_channel = fields.Selection(CHANNELS, string='Started From', default='app', index=True)
    bxi_user_id = fields.Many2one('res.users', string='App User', index=True, ondelete='set null',
                                  help='The app login that opened the ticket: told when the desk answers.')
    bxi_topic_id = fields.Many2one('bxi.support.topic', string='Support Topic', index=True, ondelete='set null')
    bxi_issue_type = fields.Char(string='Issue Type')
    bxi_sub_issues = fields.Text(string='Ticked Issues', help='The boxes the user ticked, one per line.')
    bxi_related_module = fields.Selection(RELATED_MODULES, string='Related Module')
    bxi_issue_date = fields.Date(string='Date of the Issue')
    bxi_assessment = fields.Reference(selection='_bxi_assessment_models', string='Assessment')

    @api.model
    def _bxi_assessment_models(self):
        return [(model, label) for model, label in ASSESSMENT_MODELS if model in self.env]

    def _bxi_is_open(self):
        self.ensure_one()
        return not self.stage_id.fold

    def _message_post_after_hook(self, message, msg_vals):
        result = super()._message_post_after_hook(message, msg_vals)
        self._bxi_push_desk_reply(message)
        return result

    def _bxi_push_desk_reply(self, message):
        """A public answer of the desk (not an internal note, not the
        customer's own message) reaches the customer's app."""
        self.ensure_one()
        if message.message_type not in ('comment', 'email') or message.subtype_id.internal \
                or not self.partner_id or message.author_id == self.partner_id:
            return
        # A student's record has a contact of its own, apart from the login's.
        users = self.bxi_user_id or self.env['res.users'].sudo().search([('partner_id', '=', self.partner_id.id)])
        if not users:
            return
        body = ' '.join(html2plaintext(message.body or '').split())[:200]
        title = _('Support replied: %s', self.name) if self.bxi_channel != 'chat' else _('New message from support')
        self.env['bxi.notification'].sudo()._notify(users, title, body, category=REPLY_CATEGORY, record=self)
