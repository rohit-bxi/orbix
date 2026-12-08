# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).

from odoo import api, fields, models


class BxiMessageThread(models.Model):
    """Always scoped to exactly one teacher and one student, and either one
    parent (a parent's conversation about the child) or no parent (the
    student's own conversation, "Send Message" on Task Details - the
    student's parents may read it). There is no group chat. Re-requesting
    a thread for the same people reuses the existing one rather than
    creating a duplicate.
    """
    _name = 'bxi.message.thread'
    _description = 'Parent-Teacher Message Thread'
    _order = 'last_message_at desc'

    student_id = fields.Many2one('op.student', required=True, index=True)
    # Empty: the student's own conversation with the teacher.
    parent_id = fields.Many2one('op.parent', index=True)
    teacher_id = fields.Many2one('op.faculty', required=True, index=True)
    subject = fields.Char()
    message_ids = fields.One2many('bxi.message', 'thread_id')
    message_count = fields.Integer(compute='_compute_message_stats', store=True)
    last_message_at = fields.Datetime(compute='_compute_message_stats', store=True)

    _thread_unique = models.Constraint(
        'unique(student_id, parent_id, teacher_id)',
        'A thread for this student/parent/teacher combination already exists.')
    # NULL parents are never equal for the constraint above.
    _student_thread_unique = models.UniqueIndex(
        '(student_id, teacher_id) WHERE parent_id IS NULL',
        'This student already has a conversation with this teacher.')

    @api.depends('message_ids.create_date')
    def _compute_message_stats(self):
        for thread in self:
            thread.message_count = len(thread.message_ids)
            thread.last_message_at = max(thread.message_ids.mapped('create_date'), default=thread.create_date)

    @api.model
    def _get_or_create(self, student, parent, teacher):
        """`parent` empty: the student's own conversation."""
        thread = self.sudo().search([
            ('student_id', '=', student.id), ('parent_id', '=', parent.id or False), ('teacher_id', '=', teacher.id),
        ], limit=1)
        if thread:
            return thread
        return self.sudo().create({
            'student_id': student.id, 'parent_id': parent.id or False, 'teacher_id': teacher.id,
        })

    @api.model
    def _bxi_teacher_teaches(self, teacher, student):
        """True when `teacher` teaches `student` now: Subject Mapping for the
        student's current class, a timetable period of their section, or
        homework set for them. Mapping alone missed most real teachers: a
        school often maps a class to one teacher while the timetable has
        several."""
        enrollment = student.course_detail_ids.filtered(lambda line: line.state == 'running')[:1]
        if not enrollment or not teacher:
            return False
        env = self.env(su=True)
        if env['bxi.subject.mapping'].search_count(
                [('teacher_id', '=', teacher.id), ('class_id', '=', enrollment.course_id.id)], limit=1):
            return True
        if enrollment.batch_id and 'op.session' in env and env['op.session'].search_count(
                [('faculty_id', '=', teacher.id), ('batch_id', '=', enrollment.batch_id.id)], limit=1):
            return True
        return bool('op.assignment' in env and env['op.assignment'].search_count([
            ('faculty_id', '=', teacher.id), ('allocation_ids', 'in', student.id),
            ('state', 'in', ('publish', 'finish'))], limit=1))

    def _unread_count_for(self, user):
        return self.env['bxi.message'].sudo().search_count([
            ('thread_id', '=', self.id),
            ('sender_user_id', '!=', user.id),
            ('read_at', '=', False),
        ])

    def _mark_read_for(self, user):
        unread = self.env['bxi.message'].sudo().search([
            ('thread_id', '=', self.id),
            ('sender_user_id', '!=', user.id),
            ('read_at', '=', False),
        ])
        unread.write({'read_at': fields.Datetime.now()})
