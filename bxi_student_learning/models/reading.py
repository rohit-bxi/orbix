# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""The digital library's reading side: how far a reader is in a book
("Continue Reading 65%"), their reading list, and the days they read
(for the reading streak). A reader is a student, or - for teachers and
staff, who read as themselves - a login (`user_id`)."""
from datetime import timedelta

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError


def reader_field(reader):
    """The field a reader (an op.student or a res.users) is kept in."""
    return 'student_id' if reader._name == 'op.student' else 'user_id'


class BxiReaderMixin(models.AbstractModel):
    _name = 'bxi.reader.mixin'
    _description = 'Library Reader'

    student_id = fields.Many2one('op.student', index=True, ondelete='cascade')
    user_id = fields.Many2one('res.users', string='Reader (staff)', index=True, ondelete='cascade',
                              help='A teacher or staff member reading as themselves.')

    @api.model_create_multi
    def create(self, vals_list):
        records = super().create(vals_list)
        records._check_reader()  # constrains alone skip a row sent without either field
        return records

    @api.constrains('student_id', 'user_id')
    def _check_reader(self):
        for record in self:
            if bool(record.student_id) == bool(record.user_id):
                raise ValidationError(_('A row belongs to a student or to a staff login, not both or neither.'))


class BxiReadingProgress(models.Model):
    _name = 'bxi.reading.progress'
    _inherit = ['bxi.reader.mixin']
    _description = 'Reading Progress'
    _order = 'last_read desc, id desc'

    media_id = fields.Many2one('op.media', string='Book', required=True, index=True, ondelete='cascade')
    percent = fields.Float('Progress (%)', default=0.0)
    current_page = fields.Integer()
    total_pages = fields.Integer()
    chapter = fields.Char(help='Where the reader is, e.g. "Chapter 5: Quadratic Equations".')
    last_read = fields.Datetime(default=fields.Datetime.now, index=True)
    completed = fields.Boolean(compute='_compute_completed', store=True)

    _unique_student_media = models.Constraint('unique(student_id, media_id)',
                                              'A student has one reading position per book.')
    _unique_user_media = models.Constraint('unique(user_id, media_id)', 'A reader has one reading position per book.')

    @api.depends('percent')
    def _compute_completed(self):
        for progress in self:
            progress.completed = progress.percent >= 100


class BxiReadingListItem(models.Model):
    _name = 'bxi.reading.list.item'
    _inherit = ['bxi.reader.mixin']
    _description = 'Reading List Item'
    _order = 'create_date desc, id desc'

    media_id = fields.Many2one('op.media', string='Book', required=True, index=True, ondelete='cascade')

    _unique_student_media = models.Constraint('unique(student_id, media_id)', 'This book is already on the list.')
    _unique_user_media = models.Constraint('unique(user_id, media_id)', 'This book is already on the list.')


class BxiReadingDay(models.Model):
    _name = 'bxi.reading.day'
    _inherit = ['bxi.reader.mixin']
    _description = 'Reading Day'
    _order = 'day desc'

    day = fields.Date(required=True, index=True)

    _unique_student_day = models.Constraint('unique(student_id, day)', 'One row per student and day.')
    _unique_user_day = models.Constraint('unique(user_id, day)', 'One row per reader and day.')

    @api.model
    def _bxi_mark(self, reader, day):
        """`reader`: an op.student, or a staff res.users."""
        field = reader_field(reader)
        if not self.sudo().search_count([(field, '=', reader.id), ('day', '=', day)], limit=1):
            self.sudo().create({field: reader.id, 'day': day})

    @api.model
    def _bxi_streak(self, reader, today):
        """Consecutive reading days ending today (or yesterday, so the
        streak survives until the reader reads today)."""
        days = set(self.sudo().search([(reader_field(reader), '=', reader.id),
                                       ('day', '>=', today - timedelta(days=366))]).mapped('day'))
        day = today if today in days else today - timedelta(days=1)
        streak = 0
        while day in days:
            streak += 1
            day -= timedelta(days=1)
        return streak
