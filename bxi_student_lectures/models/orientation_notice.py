# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""Notify Students & Parents from a teacher's Orientation Schedule: who
sent which program's notice, to whom and when (one a day per program and
sender)."""
from odoo import fields, models

AUDIENCES = [('students', 'Students'), ('parents', 'Parents'), ('both', 'Students & Parents')]


class BxiOrientationNotice(models.Model):
    _name = 'bxi.orientation.notice'
    _description = 'Orientation Notice'
    _order = 'create_date desc, id desc'

    channel_id = fields.Many2one('slide.channel', string='Program', required=True, index=True, ondelete='cascade')
    user_id = fields.Many2one('res.users', string='Sent By', required=True, index=True, ondelete='cascade')
    day = fields.Date(required=True, index=True, help="The school's day it was sent on.")
    audience = fields.Selection(AUDIENCES, required=True)
    message = fields.Text()
    student_count = fields.Integer('Students Notified')
    parent_count = fields.Integer('Parents Notified')
    email_count = fields.Integer('Emails Sent')
