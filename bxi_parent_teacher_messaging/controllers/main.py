# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).

from odoo import http
from odoo.http import request

from odoo.addons.bxi_api.controllers.auth import api_error, api_response, json_body, require_auth


def _thread_participant_role(env, thread):
    """parent / teacher / student: may read and write. 'family': a parent
    of the student reading the student's own conversation (read only)."""
    user = env.user
    if thread.parent_id and thread.parent_id.user_id.id == user.id:
        return 'parent'
    if thread.teacher_id.user_id.id == user.id:
        return 'teacher'
    if not thread.parent_id:
        if thread.student_id.user_id.id == user.id:
            return 'student'
        if user in thread.student_id.parent_ids.user_id:
            return 'family'
    return None


MAX_SUBJECT = 200
MAX_BODY = 5000


def _subject_and_message(payload, body_key):
    """(subject, body, None) or (None, None, error) from a JSON body."""
    values = {}
    for key, limit in (('subject', MAX_SUBJECT), (body_key, MAX_BODY)):
        value = payload.get(key)
        if value is not None and not isinstance(value, str):
            return None, None, api_error('%s must be text.' % key, status=400, code='invalid_%s' % key)
        value = (value or '').strip()
        if len(value) > limit:
            return None, None, api_error('%s can be at most %s characters.' % (key, limit), status=400,
                                         code='invalid_%s' % key)
        values[key] = value
    if values['subject'] and not values[body_key]:
        return None, None, api_error('Write the message too.', status=400, code='missing_%s' % body_key)
    return values['subject'] or False, values[body_key], None


def _post(thread, subject, body):
    message = request.env['bxi.message'].sudo().create({
        'thread_id': thread.id, 'sender_user_id': request.env.user.id, 'subject': subject, 'body': body,
    })
    if subject:
        thread.sudo().subject = subject
    return message


def _own_student(env):
    return env['op.student'].sudo().search([('user_id', '=', env.user.id)], limit=1)


def _teacher_teaches_student(env, teacher, student):
    """A thread may only be opened with a teacher who actually teaches the
    student (Subject Mapping, the section's timetable or homework set for
    the student - see bxi.message.thread._bxi_teacher_teaches), not any
    op.faculty id a caller happens to pass - being that student's parent is
    not by itself grounds to message an arbitrary teacher.
    """
    return env['bxi.message.thread']._bxi_teacher_teaches(teacher, student)


def _resolve_thread(env, thread_id, write=False):
    thread = env['bxi.message.thread'].sudo().browse(int(thread_id))
    if not thread.exists():
        return None, api_error('Thread not found.', status=404, code='not_found')
    role = _thread_participant_role(env, thread)
    if not role:
        return None, api_error('Not authorized for this thread.', status=403, code='forbidden')
    if write and role == 'family':
        return None, api_error("This is the student's own conversation: parents can read it only.", status=403,
                               code='read_only')
    return thread, None


class BxiParentTeacherMessagingController(http.Controller):

    @http.route('/api/v1/messages/threads', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def list_threads(self, **kwargs):
        """Parent and teacher conversations, plus the student's own ones
        (`kind` student): for the student, their teacher, and - read only
        (`read_only`) - their parents."""
        user = request.env.user
        threads = request.env['bxi.message.thread'].sudo().search([
            '|', '|', '|', ('parent_id.user_id', '=', user.id), ('teacher_id.user_id', '=', user.id),
            '&', ('parent_id', '=', False), ('student_id.user_id', '=', user.id),
            '&', ('parent_id', '=', False), ('student_id.parent_ids.user_id', '=', user.id),
        ], order='last_message_at desc')

        result = []
        for thread in threads:
            last_message = thread.message_ids[-1:] if thread.message_ids else thread.message_ids
            result.append({
                'id': thread.id,
                'kind': 'parent' if thread.parent_id else 'student',
                'read_only': _thread_participant_role(request.env, thread) == 'family',
                'student': thread.student_id.display_name,
                'parent': thread.parent_id.display_name or None,
                'teacher': thread.teacher_id.display_name,
                'teacher_id': thread.teacher_id.id,
                'subject': thread.subject or None,
                'last_message': last_message.body if last_message else None,
                'last_message_at': thread.last_message_at.isoformat() if thread.last_message_at else None,
                'unread_count': thread._unread_count_for(user),
            })
        return api_response({'threads': result})

    @http.route('/api/v1/messages/threads', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def start_thread(self, **kwargs):
        """A parent: {"student_id", "teacher_id"}. A student: {"teacher_id"}
        - their own conversation, which their parents can read. Either way
        only with a teacher of the student's class."""
        payload = json_body()
        student_id = payload.get('student_id')
        teacher_id = payload.get('teacher_id')
        own = _own_student(request.env)
        if not teacher_id or not (student_id or own):
            return api_error('student_id and teacher_id are required.', status=400, code='missing_fields')
        for key, value in (('student_id', student_id), ('teacher_id', teacher_id)):
            if value and (isinstance(value, bool) or not str(value).isdigit()):
                return api_error('%s must be a number.' % key, status=400, code='invalid_%s' % key)

        user = request.env.user
        parent = request.env['op.parent'].sudo()
        if own and (not student_id or int(student_id) == own.id):
            student = own
        else:
            parent = parent.search([('user_id', '=', user.id)], limit=1)
            if not parent:
                return api_error('No parent record is linked to this account.', status=403, code='not_a_parent')
            student = request.env['op.student'].sudo().browse(int(student_id))
        teacher = request.env['op.faculty'].sudo().browse(int(teacher_id))
        if not student.exists() or not teacher.exists():
            return api_error('Student or teacher not found.', status=404, code='not_found')
        if parent and student.id not in parent.student_ids.ids:
            return api_error('This student is not linked to your account.', status=403, code='forbidden')
        if not _teacher_teaches_student(request.env, teacher, student):
            return api_error('This teacher does not teach this student.', status=403, code='forbidden')

        subject, message, error = _subject_and_message(payload, 'message')
        if error:
            return error
        thread = request.env['bxi.message.thread']._get_or_create(student, parent, teacher)
        data = {'thread_id': thread.id, 'kind': 'parent' if parent else 'student'}
        if message:
            # "Write message to Teacher": the conversation and its first
            # message (with its subject) in one call.
            data['message_id'] = _post(thread, subject, message).id
        return api_response(data)

    @http.route('/api/v1/messages/threads/<int:thread_id>/messages', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def list_messages(self, thread_id, **kwargs):
        thread, error = _resolve_thread(request.env, thread_id)
        if error:
            return error
        return api_response({
            'messages': [{
                'id': m.id,
                'sender_user_id': m.sender_user_id.id,
                'sender': m.sender_user_id.name,
                'subject': m.subject or None,
                'body': m.body,
                'create_date': m.create_date.isoformat(),
                'read_at': m.read_at.isoformat() if m.read_at else None,
            } for m in thread.message_ids],
        })

    @http.route('/api/v1/messages/threads/<int:thread_id>/messages', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def send_message(self, thread_id, **kwargs):
        thread, error = _resolve_thread(request.env, thread_id, write=True)
        if error:
            return error
        payload = json_body()
        subject, body, error = _subject_and_message(payload, 'body')
        if error:
            return error
        if not body:
            return api_error('body is required.', status=400, code='missing_body')
        message = _post(thread, subject, body)
        return api_response({'id': message.id, 'create_date': message.create_date.isoformat()})

    @http.route('/api/v1/messages/threads/<int:thread_id>/read', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def mark_read(self, thread_id, **kwargs):
        thread, error = _resolve_thread(request.env, thread_id, write=True)
        if error:
            return error
        thread._mark_read_for(request.env.user)
        return api_response({'marked_read': True})
