# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
from odoo import api, fields, models
from odoo.tools import SQL

MAX_NOTE = 20000


class BxiLectureNote(models.Model):
    """What a student writes down during a lecture. Nobody else reads it:
    no group has access, the API serves it to the student's own login."""
    _name = 'bxi.lecture.note'
    _description = 'Lecture Note'
    _rec_name = 'slide_id'

    student_id = fields.Many2one('op.student', required=True, index=True, ondelete='cascade')
    slide_id = fields.Many2one('slide.slide', required=True, index=True, ondelete='cascade')
    note = fields.Text(required=True)

    _unique_student_slide = models.UniqueIndex('(student_id, slide_id)')

    @api.model
    def _save(self, student, slide, text):
        """The student's note on the lecture becomes `text`. Two first saves
        at once: Odoo retries the second one, so the last one stays."""
        now = fields.Datetime.now()
        self.env.cr.execute(SQL(
            """INSERT INTO bxi_lecture_note (student_id, slide_id, note, create_uid, write_uid, create_date, write_date)
               VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT (student_id, slide_id) DO NOTHING""",
            student.id, slide.id, text, self.env.uid, self.env.uid, now, now))
        self.invalidate_model()
        note = self.sudo().search([('student_id', '=', student.id), ('slide_id', '=', slide.id)], limit=1)
        note.write({'note': text})
        return note
