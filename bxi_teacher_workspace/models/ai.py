# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""The teacher app's AI assistant: chats, their messages and files,
projects (folders of chats) and the library of what was saved from a
chat."""
from odoo import api, fields, models

KINDS = [
    ('assistant', 'AI Assistant'),
    ('lesson_plan', 'AI Lesson Planner'),
    ('assignment', 'Assignment Generator'),
    ('notes', 'Auto Notes'),
    ('strategies', 'Teaching Strategies'),
    ('questions', 'Generate Questions'),
]
SAVED_AS = [('lesson_plan', 'Lesson Plan'), ('assignment', 'Assignment'), ('note', 'Notes')]


class BxiAiProject(models.Model):
    _name = 'bxi.ai.project'
    _description = 'AI Assistant Project'
    _order = 'name, id'

    name = fields.Char(required=True)
    user_id = fields.Many2one('res.users', required=True, index=True, ondelete='cascade',
                              default=lambda self: self.env.user)
    conversation_ids = fields.One2many('bxi.ai.conversation', 'project_id', string='Chats')
    conversation_count = fields.Integer(compute='_compute_conversation_count')
    active = fields.Boolean(default=True)

    @api.depends('conversation_ids')
    def _compute_conversation_count(self):
        for project in self:
            project.conversation_count = len(project.conversation_ids)


class BxiAiConversation(models.Model):
    _name = 'bxi.ai.conversation'
    _description = 'AI Assistant Chat'
    _order = 'last_message_at desc, id desc'

    name = fields.Char('Title', required=True, default='New chat')
    user_id = fields.Many2one('res.users', required=True, index=True, ondelete='cascade',
                              default=lambda self: self.env.user)
    kind = fields.Selection(KINDS, required=True, default='assistant')
    project_id = fields.Many2one('bxi.ai.project', index=True, ondelete='set null')
    class_id = fields.Many2one('op.course', string='Class')
    subject_id = fields.Many2one('op.subject', string='Subject')
    archived = fields.Boolean(help='Archived chats are hidden from the chat list but kept.')
    message_ids = fields.One2many('bxi.ai.message', 'conversation_id', string='Messages')
    message_count = fields.Integer(compute='_compute_message_count')
    last_message_at = fields.Datetime(default=fields.Datetime.now, index=True)
    title_set = fields.Boolean(help='Renamed by the teacher: the title no longer follows the first question.')

    @api.depends('message_ids')
    def _compute_message_count(self):
        for conversation in self:
            conversation.message_count = len(conversation.message_ids)


class BxiAiMessage(models.Model):
    _name = 'bxi.ai.message'
    _description = 'AI Assistant Message'
    _order = 'id'

    conversation_id = fields.Many2one('bxi.ai.conversation', required=True, index=True, ondelete='cascade')
    role = fields.Selection([('user', 'Teacher'), ('assistant', 'AI')], required=True)
    content = fields.Text()
    attachment_ids = fields.Many2many('ir.attachment', 'bxi_ai_message_attachment_rel', 'message_id',
                                      'attachment_id', string='Files')
    library_ids = fields.One2many('bxi.ai.library.item', 'message_id', string='Saved As')


class BxiAiLibraryItem(models.Model):
    """Something a teacher saved from an AI answer: the screen's Library."""
    _name = 'bxi.ai.library.item'
    _description = 'AI Assistant Library Item'
    _order = 'id desc'

    name = fields.Char(required=True)
    user_id = fields.Many2one('res.users', required=True, index=True, ondelete='cascade',
                              default=lambda self: self.env.user)
    message_id = fields.Many2one('bxi.ai.message', index=True, ondelete='set null')
    conversation_id = fields.Many2one(related='message_id.conversation_id', store=True, index=True)
    kind = fields.Selection(SAVED_AS, required=True)
    res_model = fields.Char(required=True)
    res_id = fields.Integer(required=True)

    def _record(self):
        self.ensure_one()
        return self.env[self.res_model].sudo().browse(self.res_id).exists()
