# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""Contact Support's Quick Help topics (Login Issues, Attendance &
Reports, ...): each one's screen in the app - the tick boxes, the issue
types, the quick solutions or possible reasons, and which extra fields the
ticket form asks for. The office edits them; the app draws what it gets."""
from odoo import api, fields, models

from .help_category import AUDIENCES


def _lines(text):
    return [line.strip(' -•\t') for line in (text or '').splitlines() if line.strip(' -•\t')]


class BxiSupportTopic(models.Model):
    _name = 'bxi.support.topic'
    _description = 'Support Topic'
    _order = 'sequence, id'

    key = fields.Char(required=True, help='Stable key the app links to, e.g. login, technical_errors.')
    name = fields.Char(required=True, translate=True)
    icon = fields.Char(help='Icon key the app draws.')
    audience = fields.Selection(AUDIENCES, default='all', required=True)
    sequence = fields.Integer(default=10)
    active = fields.Boolean(default=True)
    tag_id = fields.Many2one('helpdesk.tag', string='Ticket Tag', ondelete='set null',
                             help='Put on every ticket raised from this topic.')
    sub_issues = fields.Text(translate=True, help='Tick boxes on the topic screen, one per line.')
    issue_types = fields.Text(translate=True, help='The "Issue Type" choices, one per line. Empty: no dropdown.')
    tips_title = fields.Char(translate=True, default='Possible Reasons',
                             help='Heading of the tips, e.g. Quick Solutions, Possible Reasons, Possible Causes.')
    tips = fields.Text(translate=True, help='The tips, one per line.')
    describe_title = fields.Char(translate=True, default='Still facing an issue?')
    describe_placeholder = fields.Char(translate=True, default='Describe the issue')
    submit_label = fields.Char(translate=True, default='Submit Ticket')
    ask_priority = fields.Boolean(string='Ask Priority')
    ask_date = fields.Boolean(string='Ask Date')
    ask_assessment = fields.Boolean(string='Ask Assessment', help='A homework or exam picker.')
    ticket_ids = fields.One2many('helpdesk.ticket', 'bxi_topic_id', string='Tickets')
    ticket_count = fields.Integer(compute='_compute_ticket_count')

    _key_unique = models.Constraint('unique(key)', 'A topic with this key already exists.')

    @api.depends('ticket_ids')
    def _compute_ticket_count(self):
        counts = {topic.id: count for topic, count in self.env['helpdesk.ticket'].sudo()._read_group(
            [('bxi_topic_id', 'in', self.ids)], ['bxi_topic_id'], ['__count'])}
        for topic in self:
            topic.ticket_count = counts.get(topic.id, 0)

    def sub_issue_list(self):
        return _lines(self.sub_issues)

    def issue_type_list(self):
        return _lines(self.issue_types)

    def tip_list(self):
        return _lines(self.tips)
