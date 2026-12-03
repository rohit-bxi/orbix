# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
from odoo import api, fields, models
from odoo.tools import SQL

# A video counts as completed from here on.
COMPLETE_PERCENT = 90
# Videos play at up to double speed.
MAX_SPEED = 2
# The most one report can add, however long ago the last one was.
MAX_STEP = 600


class BxiLearningProgress(models.Model):
    """How far a student is in an orientation module or a lecture. Kept
    apart from eLearning's own records: those need the student to join, and
    write to them when a course is finished."""
    _name = 'bxi.learning.progress'
    _description = 'Lecture Progress'
    _order = 'write_date desc, id desc'

    student_id = fields.Many2one('op.student', string='Student', required=True, index=True, ondelete='cascade')
    slide_id = fields.Many2one('slide.slide', string='Lecture', required=True, index=True, ondelete='cascade')
    channel_id = fields.Many2one(related='slide_id.channel_id', string='Course', store=True, index=True)
    opened_at = fields.Datetime(default=fields.Datetime.now)
    position_seconds = fields.Integer('Position (s)')
    furthest_seconds = fields.Integer('Furthest (s)')
    watched_seconds = fields.Integer('Time Watched (s)')
    last_report_at = fields.Datetime()
    completed = fields.Boolean()
    completed_at = fields.Datetime()
    percent = fields.Float(compute='_compute_percent', digits=(5, 1))

    _unique_student_slide = models.UniqueIndex('(student_id, slide_id)')

    @api.depends('completed', 'furthest_seconds', 'watched_seconds', 'slide_id.completion_time')
    def _compute_percent(self):
        for progress in self:
            duration = progress.slide_id.sudo().completion_time * 3600
            # Jumping to the end is not watching.
            seen = min(progress.furthest_seconds, progress.watched_seconds)
            progress.percent = 100.0 if progress.completed else (
                round(min(100.0, 100.0 * seen / duration), 1) if duration else 0.0)

    @api.model
    def _get(self, student, slide):
        """The student's progress on the lesson, made when missing. Two
        requests at once: the second one is retried by Odoo."""
        self.env.cr.execute(SQL(
            """INSERT INTO bxi_learning_progress
                      (student_id, slide_id, channel_id, opened_at, create_uid, write_uid, create_date, write_date)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
               ON CONFLICT (student_id, slide_id) DO NOTHING""",
            student.id, slide.id, slide.channel_id.id, fields.Datetime.now(), self.env.uid, self.env.uid,
            fields.Datetime.now(), fields.Datetime.now()))
        self.invalidate_model()
        return self.sudo().search([('student_id', '=', student.id), ('slide_id', '=', slide.id)], limit=1)

    def _report(self, position, watched):
        """The app's player: where it is, and the seconds played since its
        last report - never more than could have been played."""
        self.ensure_one()
        now = fields.Datetime.now()
        elapsed = max(0, (now - (self.last_report_at or self.opened_at or now)).total_seconds())
        added = int(min(watched, MAX_SPEED * elapsed, MAX_STEP))
        duration = int(round(self.slide_id.completion_time * 3600))
        position = min(position, duration) if duration else position
        self.write({
            'position_seconds': position,
            'furthest_seconds': max(self.furthest_seconds, position),
            'watched_seconds': self.watched_seconds + added,
            'last_report_at': now,
        })
        if not self.completed and self.percent >= COMPLETE_PERCENT:
            self._complete()

    def _complete(self):
        self.filtered(lambda p: not p.completed).write({'completed': True, 'completed_at': fields.Datetime.now()})
