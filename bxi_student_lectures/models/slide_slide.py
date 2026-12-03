# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
from datetime import timedelta

import pytz

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError

from .learning_material import check_link

ICONS = [('campus', 'Campus'), ('academic', 'Academic'), ('services', 'Services'), ('safety', 'Safety'),
         ('technology', 'Technology'), ('clubs', 'Clubs & Activities'), ('other', 'Other')]
# The join link opens a little before the class starts.
JOIN_EARLY = timedelta(minutes=15)


class SlideSlide(models.Model):
    _inherit = 'slide.slide'

    bxi_kind = fields.Selection(related='channel_id.bxi_kind')
    bxi_icon = fields.Selection(ICONS, string='App Icon', default='other')
    bxi_live_url = fields.Char('Live Class Link', help='e.g. a Meet or Zoom link. Students get it from 15 minutes '
                                                       'before the start until the end.')
    bxi_live_start = fields.Datetime('Live From')
    bxi_live_end = fields.Datetime('Live Until')
    bxi_lecture_date = fields.Date('Lecture Date', compute='_compute_bxi_lecture_date', store=True, readonly=False,
                                   help='For the date filter of the app. Filled in from the live class.')
    bxi_material_ids = fields.One2many('bxi.learning.material', 'slide_id', string='Lecture Files')

    @api.depends('bxi_live_start')
    def _compute_bxi_lecture_date(self):
        for slide in self:
            if slide.bxi_live_start:
                company = slide.channel_id.bxi_company_id or self.env.company
                zone = pytz.timezone(company.sudo().resource_calendar_id.tz or 'UTC')
                slide.bxi_lecture_date = pytz.utc.localize(slide.bxi_live_start).astimezone(zone).date()
            else:
                slide.bxi_lecture_date = slide.bxi_lecture_date

    @api.constrains('bxi_live_url', 'bxi_live_start', 'bxi_live_end')
    def _check_bxi_live(self):
        for slide in self:
            check_link(slide.bxi_live_url)
            if slide.bxi_live_url and not (slide.bxi_live_start and slide.bxi_live_end):
                raise ValidationError(_('A live class needs a start and an end time.'))
            if slide.bxi_live_start and slide.bxi_live_end and slide.bxi_live_end <= slide.bxi_live_start:
                raise ValidationError(_('The live class must end after it starts.'))

    @api.constrains('bxi_video_url')
    def _check_bxi_video_url(self):
        for slide in self:
            check_link(slide.bxi_video_url)

    def _bxi_live_status(self):
        """upcoming, live or ended; None without a live class."""
        self.ensure_one()
        if not (self.bxi_live_url and self.bxi_live_start and self.bxi_live_end):
            return None
        now = fields.Datetime.now()
        if now < self.bxi_live_start:
            return 'upcoming'
        return 'live' if now <= self.bxi_live_end else 'ended'

    def _bxi_join_url(self):
        """The live link while it is of use, else None."""
        status = self._bxi_live_status()
        early = status == 'upcoming' and fields.Datetime.now() >= self.bxi_live_start - JOIN_EARLY
        return self.bxi_live_url if status == 'live' or early else None

    def _bxi_video_link(self):
        return self.bxi_video_url or (self.url if self.slide_category == 'video' else False) or False

    def _bxi_not_started(self):
        """A coming live class that has no recording yet."""
        return self._bxi_live_status() == 'upcoming' and not self._bxi_video_link()
