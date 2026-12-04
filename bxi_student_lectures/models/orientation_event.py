# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""The in-person side of an orientation program: its days and sessions,
what to bring and whom to call."""
import re

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError

EMAIL_RE = re.compile(r'^[^@\s]+@[^@\s]+\.[^@\s]+$')
ORIENTATION_DOMAIN = [('bxi_kind', '=', 'orientation')]


def hours_label(hours):
    """9.5 -> "9:30 AM"."""
    minutes = int(round((hours or 0) * 60))
    hour, minute = divmod(minutes, 60)
    return '%d:%02d %s' % (hour % 12 or 12, minute, 'AM' if hour < 12 else 'PM')


def hours_clock(hours):
    """9.5 -> "09:30"."""
    hour, minute = divmod(int(round((hours or 0) * 60)), 60)
    return '%02d:%02d' % (hour, minute)


def duration_label(hours):
    """0.75 -> "45 minutes", 1 -> "1 hour", 1.5 -> "1.5 hours"."""
    minutes = int(round((hours or 0) * 60))
    if minutes < 60:
        return '%d minutes' % minutes
    value = ('%.2f' % (minutes / 60)).rstrip('0').rstrip('.')
    return '1 hour' if value == '1' else '%s hours' % value


class BxiOrientationDay(models.Model):
    _name = 'bxi.orientation.day'
    _description = 'Orientation Day'
    _order = 'date, sequence, id'

    channel_id = fields.Many2one('slide.channel', string='Program', required=True, index=True, ondelete='cascade',
                                 domain=ORIENTATION_DOMAIN)
    sequence = fields.Integer(default=10)
    date = fields.Date(required=True)
    name = fields.Char('Title', required=True, help='e.g. "Welcome & Introduction".')
    session_ids = fields.One2many('bxi.orientation.session', 'day_id', string='Sessions', copy=True)
    session_count = fields.Integer(compute='_compute_session_count')

    _day_unique = models.Constraint('unique(channel_id, date)', 'A program has one schedule per day.')

    @api.depends('session_ids')
    def _compute_session_count(self):
        for day in self:
            day.session_count = len(day.session_ids)

    @api.depends('date', 'name')
    def _compute_display_name(self):
        for day in self:
            day.display_name = '%s: %s' % (fields.Date.to_string(day.date), day.name) if day.date else day.name


class BxiOrientationSession(models.Model):
    _name = 'bxi.orientation.session'
    _description = 'Orientation Session'
    _order = 'start_time, sequence, id'

    day_id = fields.Many2one('bxi.orientation.day', string='Day', required=True, index=True, ondelete='cascade')
    channel_id = fields.Many2one(related='day_id.channel_id', store=True, index=True, string='Program')
    date = fields.Date(related='day_id.date', store=True)
    sequence = fields.Integer(default=10)
    start_time = fields.Float('Starts At', required=True, help='School time, e.g. 9:30.')
    duration = fields.Float('Duration (hours)', required=True, default=1.0)
    name = fields.Char('Title', required=True)
    description = fields.Char()
    venue = fields.Char()
    mandatory = fields.Boolean(default=True, help='Shown as Mandatory, else Optional.')

    @api.constrains('start_time', 'duration')
    def _check_times(self):
        for session in self:
            if not 0 <= session.start_time < 24:
                raise ValidationError(_('A session starts between 00:00 and 23:59.'))
            if session.duration <= 0:
                raise ValidationError(_('A session lasts longer than zero minutes.'))
            if session.start_time + session.duration > 24:
                raise ValidationError(_('A session ends on the day it starts.'))


class BxiOrientationItem(models.Model):
    _name = 'bxi.orientation.item'
    _description = 'Orientation: What to Bring'
    _order = 'kind, sequence, id'

    channel_id = fields.Many2one('slide.channel', string='Program', required=True, index=True, ondelete='cascade',
                                 domain=ORIENTATION_DOMAIN)
    sequence = fields.Integer(default=10)
    kind = fields.Selection([('required', 'Required Document'), ('recommended', 'Recommended Item')],
                            required=True, default='required')
    name = fields.Char(required=True)


class BxiOrientationContact(models.Model):
    _name = 'bxi.orientation.contact'
    _description = 'Orientation: Important Contact'
    _order = 'sequence, id'

    channel_id = fields.Many2one('slide.channel', string='Program', required=True, index=True, ondelete='cascade',
                                 domain=ORIENTATION_DOMAIN)
    sequence = fields.Integer(default=10)
    name = fields.Char(required=True, help='e.g. "Orientation Office".')
    phone = fields.Char()
    email = fields.Char()
    note = fields.Char(help='e.g. "24/7 Emergency Line".')

    @api.constrains('name', 'phone', 'email')
    def _check_reachable(self):
        for contact in self:
            if contact.email and not EMAIL_RE.match(contact.email.strip()):
                raise ValidationError(_('%s is not an email address.', contact.email))
            if not (contact.phone or contact.email):
                raise ValidationError(_('Give %s a phone number or an email.', contact.name))
