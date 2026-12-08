# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""The teacher's AI assistant (AI Lesson Planner): chats with photos and
files, projects (folders), search, rename / archive / delete, and saving
an answer as a lesson plan, an assignment or notes - the Library. The
microphone is the phone's speech-to-text: the app sends the text.

Every message sent is a paid call to the AI connection set up for test
questions (Settings > Assessments & Exams)."""
import base64
import io
import mimetypes

from PIL import Image

from odoo import fields, http
from odoo.exceptions import UserError
from odoo.http import request

from odoo.addons.bxi_api.controllers.auth import (
    api_error, api_file_response, api_response, parse_request, require_auth,
)
from odoo.addons.bxi_assessment_hub.models.ai_client import BxiAiTimeoutError
from odoo.addons.bxi_teacher_workspace.models.ai_writer import markdown_html, split_marks

from .common import (
    atomic, date_str, get_own_faculty, is_true, json_body, parse_date, parse_pagination, ref, resolve_record,
    school_context,
)
from .planner import _is_staff
from .study_notes import _not_teaching, _teaches

KINDS = ('assistant', 'lesson_plan', 'assignment', 'notes', 'strategies', 'questions')
SAVE_AS = ('lesson_plan', 'assignment', 'note')
# The assistant's home cards: each opens a chat of its kind (screen ai_chat)
# or, for Assignment Ideas, the generator form.
AI_CARDS = (
    {'key': 'lesson_plans', 'title': 'Create Lesson Plans', 'kind': 'lesson_plan', 'screen': 'ai_chat',
     'description': 'Generate comprehensive lesson plans with activities and assessments'},
    {'key': 'assignment_ideas', 'title': 'Assignment Ideas', 'kind': 'assignment', 'screen': 'assignment_generator',
     'description': 'Get creative and engaging assignment ideas for any topic'},
    {'key': 'teaching_strategies', 'title': 'Teaching Strategies', 'kind': 'strategies', 'screen': 'ai_chat',
     'description': 'Discover effective strategies for diverse learning needs'},
    {'key': 'generate_questions', 'title': 'Generate Questions', 'kind': 'questions', 'screen': 'ai_chat',
     'description': 'Create assessment questions with answer keys instantly'},
)
MAX_FILES = 5
MAX_FILE_BYTES = 10 * 1024 * 1024
MAX_MESSAGE = 8000
TITLE_LENGTH = 60


class AiFailed(Exception):
    """An AI call failed: kept apart from UserError so that atomic() does
    not report it as a 400 validation error."""

    def __init__(self, message, timeout=False):
        super().__init__(message)
        self.timeout = timeout


def ai_error(exc):
    """The API answer for a failed AI call: 504 ai_timeout when the AI took
    too long (the app may suggest fewer questions or a shorter text), else
    502 ai_error."""
    message = str(exc.args[0] if exc.args else exc)
    if getattr(exc, 'timeout', False) or isinstance(exc, BxiAiTimeoutError):
        return api_error(message, status=504, code='ai_timeout')
    return api_error(message, status=502, code='ai_error')


def run_ai(func, *args, **kwargs):
    """func(...) with its UserError raised as AiFailed."""
    try:
        return func(*args, **kwargs)
    except UserError as exc:
        raise AiFailed(str(exc.args[0] if exc.args else exc),
                       timeout=isinstance(exc, BxiAiTimeoutError)) from exc


def ai_atomic(func):
    """atomic(func), with an AI failure inside it rolled back and answered
    502 ai_error."""
    try:
        return atomic(func)
    except AiFailed as exc:
        return None, ai_error(exc)


def can_use_ai(env):
    return bool(get_own_faculty(env)) or _is_staff(env.user)


def upload_mimetype(upload):
    """The upload's declared type, or the one its name suggests."""
    mimetype = upload.get('mimetype') or 'application/octet-stream'
    if mimetype == 'application/octet-stream':
        mimetype = mimetypes.guess_type(upload['name'])[0] or mimetype
    return mimetype


def check_images(files):
    """400 invalid_image for a picture that cannot be read, e.g. one cut
    short in the upload: Odoo would otherwise fail on it while saving."""
    for upload in files:
        mimetype = upload_mimetype(upload)
        if not mimetype.startswith('image/') or mimetype == 'image/svg+xml':
            continue
        try:
            with Image.open(io.BytesIO(upload['content'])) as image:
                image.load()
        except Exception:  # noqa: BLE001 - any decoding failure means a bad file
            return api_error('%s could not be read as a picture.' % upload['name'], status=400,
                             code='invalid_image')
    return None


def store_files(files, res_model=None, res_id=0):
    """ir.attachment records for parsed upload files."""
    Attachment = request.env['ir.attachment'].sudo()
    records = Attachment
    for f in files:
        mimetype = upload_mimetype(f)
        records |= Attachment.create({
            'name': f['name'], 'datas': base64.b64encode(f['content']), 'mimetype': mimetype,
            'res_model': res_model or False, 'res_id': res_id or 0,
        })
    return records


def check_files(files):
    if len(files) > MAX_FILES:
        return api_error('Attach at most %d files.' % MAX_FILES, status=400, code='too_many_files')
    if any(len(f['content']) > MAX_FILE_BYTES for f in files):
        return api_error('Each file must be %d MB or smaller.' % (MAX_FILE_BYTES // (1024 * 1024)), status=413,
                         code='file_too_large')
    return check_images(files)


def _file_list(message):
    return [{'id': a.id, 'name': a.name, 'mimetype': a.mimetype, 'size': a.file_size,
             'url': '/api/v1/teacher/ai/messages/%d/files/%d' % (message.id, a.id)} for a in message.attachment_ids]


def _library_dict(item):
    record = item._record()
    return {
        'id': item.id,
        'name': item.name,
        'kind': item.kind,
        'record': {'model': item.res_model, 'id': item.res_id, 'name': record.display_name if record else None,
                   'exists': bool(record), 'state': record['state'] if record and 'state' in record._fields else None},
        'conversation': ref(item.conversation_id),
        'message_id': item.message_id.id or None,
        'created_at': date_str(item.create_date),
    }


def _message_dict(message):
    return {
        'id': message.id,
        'role': message.role,
        'content': message.content or '',
        'files': _file_list(message),
        'saved_as': [_library_dict(item) for item in message.library_ids],
        'created_at': date_str(message.create_date),
    }


def _conversation_dict(conversation, messages=False):
    last = conversation.message_ids[-1:]
    data = {
        'id': conversation.id,
        'title': conversation.name,
        'kind': conversation.kind,
        'project': ref(conversation.project_id),
        'class': ref(conversation.class_id),
        'subject': ref(conversation.subject_id),
        'archived': conversation.archived,
        'message_count': conversation.message_count,
        'preview': (last.content or '')[:120] if last else None,
        'last_message_at': date_str(conversation.last_message_at),
        'created_at': date_str(conversation.create_date),
    }
    if messages:
        data['messages'] = [_message_dict(m) for m in conversation.message_ids]
    return data


def send_message(conversation, text, files):
    """(user message, AI message, error): store the teacher's message, ask
    the AI and store its answer. On an AI failure nothing is kept."""
    env = request.env
    Message = env['bxi.ai.message'].sudo()
    attachments = store_files(files, 'bxi.ai.conversation', conversation.id)
    mine = Message.create({'conversation_id': conversation.id, 'role': 'user', 'content': text,
                           'attachment_ids': [(6, 0, attachments.ids)]})
    try:
        reply = env['bxi.teacher.ai'].sudo().chat(conversation, mine)
    except UserError as exc:
        mine.unlink()
        attachments.unlink()
        return None, None, ai_error(exc)
    answer = Message.create({'conversation_id': conversation.id, 'role': 'assistant', 'content': reply})
    vals = {'last_message_at': fields.Datetime.now()}
    if not conversation.title_set and len(conversation.message_ids) <= 2:
        title = ' '.join((text or (attachments[:1].name or '')).split())
        vals['name'] = (title[:TITLE_LENGTH - 1] + '…') if len(title) > TITLE_LENGTH else (title or 'New chat')
    conversation.write(vals)
    return mine, answer, None


class BxiApiSupportTeacherAiController(http.Controller):

    def _conversation(self, conversation_id):
        conversation = request.env['bxi.ai.conversation'].sudo().browse(conversation_id).exists()
        if not conversation or conversation.user_id != request.env.user:
            return None, api_error('Chat not found.', status=404, code='not_found')
        return conversation, None

    def _project(self, value):
        project, error = resolve_record(request.env, 'bxi.ai.project', value, 'project_id')
        if error:
            return None, error
        if project and project.user_id != request.env.user:
            return None, api_error('project_id is not one of your projects.', status=400, code='invalid_project_id')
        return project, None

    @staticmethod
    def _guard():
        if not can_use_ai(request.env):
            return api_error('Only teachers and coordinators can use the AI assistant.', status=403,
                             code='forbidden')
        return None

    # -- the assistant's home ------------------------------------------------------

    @http.route('/api/v1/teacher/ai/home', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def home(self, **kwargs):
        """The "How can I help you today?" screen: the greeting, the four
        cards, and your latest chats. A card opens a chat of its kind
        (POST /teacher/ai/conversations with "kind"), except Assignment
        Ideas, which can also open the generator form (screen
        assignment_generator; its dropdowns: GET
        /teacher/assignment-generator/options)."""
        error = self._guard()
        if error:
            return error
        recent = request.env['bxi.ai.conversation'].sudo().search(
            [('user_id', '=', request.env.user.id), ('archived', '=', False)], limit=5)
        return api_response({
            'title': 'How can I help you today?',
            'subtitle': ("I'm your teaching assistant. Ask me anything about lesson planning, assignments, "
                         'teaching strategies, or educational content.'),
            'cards': [dict(card, start_chat={'method': 'POST', 'path': '/api/v1/teacher/ai/conversations',
                                             'body': {'kind': card['kind']}}) for card in AI_CARDS],
            'recent_chats': [_conversation_dict(c) for c in recent],
        })

    # -- chats ------------------------------------------------------------------

    @http.route('/api/v1/teacher/ai/conversations', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def conversations(self, **kwargs):
        """Your chats, latest first: ?q (title or text), ?project_id,
        ?kind, ?archived=1 (the archived ones instead), paging."""
        error = self._guard()
        if error:
            return error
        limit, offset, error = parse_pagination(kwargs)
        if error:
            return error
        domain = [('user_id', '=', request.env.user.id), ('archived', '=', is_true(kwargs.get('archived')))]
        if kwargs.get('project_id'):
            project, error = self._project(kwargs['project_id'])
            if error:
                return error
            domain.append(('project_id', '=', project.id))
        if kwargs.get('kind'):
            if kwargs['kind'] not in KINDS:
                return api_error('kind must be one of %s.' % ', '.join(KINDS), status=400, code='invalid_kind')
            domain.append(('kind', '=', kwargs['kind']))
        q = (kwargs.get('q') or '').replace('\x00', '').strip()
        if q:
            domain += ['|', ('name', 'ilike', q), ('message_ids.content', 'ilike', q)]
        Conversation = request.env['bxi.ai.conversation'].sudo()
        total = Conversation.search_count(domain)
        chats = Conversation.search(domain, limit=limit, offset=offset)
        return api_response({'conversations': [_conversation_dict(c) for c in chats]},
                            meta={'total': total, 'limit': limit, 'offset': offset})

    @http.route('/api/v1/teacher/ai/conversations', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def new_conversation(self, **kwargs):
        """New chat: {"title"?, "kind"? (assistant | lesson_plan |
        assignment | notes | strategies | questions), "project_id"?, "class_id"?, "subject_id"?,
        "message"?, "attachments"?} - JSON with base64 attachments or
        multipart. With a message (or files) the AI answers at once."""
        error = self._guard()
        if error:
            return error
        payload, files, error = parse_request(MAX_FILE_BYTES)
        if error:
            return error
        error = check_files(files)
        if error:
            return error
        kind = payload.get('kind') or 'assistant'
        if kind not in KINDS:
            return api_error('kind must be one of %s.' % ', '.join(KINDS), status=400, code='invalid_kind')
        vals = {'user_id': request.env.user.id, 'kind': kind}
        if payload.get('title'):
            vals.update(name=str(payload['title']).strip()[:200], title_set=True)
        project, error = self._project(payload.get('project_id'))
        if error:
            return error
        vals['project_id'] = project.id or False
        for key, model in (('class_id', 'op.course'), ('subject_id', 'op.subject')):
            record, error = resolve_record(request.env, model, payload.get(key), key)
            if error:
                return error
            vals[key] = record.id or False
        text = str(payload.get('message') or '').strip()
        if len(text) > MAX_MESSAGE:
            return api_error('message must be %d characters or fewer.' % MAX_MESSAGE, status=400,
                             code='message_too_long')
        conversation = request.env['bxi.ai.conversation'].sudo().create(vals)
        if text or files:
            _mine, _answer, error = send_message(conversation, text, files)
            if error:
                conversation.unlink()
                return error
        return api_response(_conversation_dict(conversation, messages=True), status=201)

    @http.route('/api/v1/teacher/ai/conversations/<int:conversation_id>', type='http', auth='public',
                methods=['GET'], csrf=False)
    @require_auth
    def conversation(self, conversation_id, **kwargs):
        conversation, error = self._conversation(conversation_id)
        if error:
            return error
        return api_response(_conversation_dict(conversation, messages=True))

    @http.route('/api/v1/teacher/ai/conversations/<int:conversation_id>/messages', type='http', auth='public',
                methods=['POST'], csrf=False)
    @require_auth
    def message(self, conversation_id, **kwargs):
        """{"message", "attachments"?} (or multipart): the teacher's message
        and the AI's answer. 502 ai_error when the AI fails; nothing is
        kept then."""
        conversation, error = self._conversation(conversation_id)
        if error:
            return error
        payload, files, error = parse_request(MAX_FILE_BYTES)
        if error:
            return error
        error = check_files(files)
        if error:
            return error
        text = str(payload.get('message') or '').strip()
        if not text and not files:
            return api_error('message is required.', status=400, code='missing_message')
        if len(text) > MAX_MESSAGE:
            return api_error('message must be %d characters or fewer.' % MAX_MESSAGE, status=400,
                             code='message_too_long')
        mine, answer, error = send_message(conversation, text, files)
        if error:
            return error
        if conversation.archived:
            conversation.archived = False
        return api_response({'conversation': _conversation_dict(conversation),
                             'messages': [_message_dict(mine), _message_dict(answer)]}, status=201)

    @http.route('/api/v1/teacher/ai/conversations/<int:conversation_id>/<any("rename", "archive", "move", "delete"):action>',
                type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def manage(self, conversation_id, action, **kwargs):
        """rename {"title"}; archive {"archived"? (default true)}; move
        {"project_id" (null: out of its project)}; delete."""
        conversation, error = self._conversation(conversation_id)
        if error:
            return error
        payload = json_body() or {}
        if action == 'delete':
            conversation.unlink()
            return api_response({'id': conversation_id, 'deleted': True})
        if action == 'rename':
            title = str(payload.get('title') or '').strip()
            if not title:
                return api_error('title is required.', status=400, code='missing_title')
            conversation.write({'name': title[:200], 'title_set': True})
        elif action == 'archive':
            archived = payload.get('archived', True)
            if not isinstance(archived, bool):
                return api_error('archived must be true or false.', status=400, code='invalid_archived')
            conversation.archived = archived
        else:
            project, error = self._project(payload.get('project_id'))
            if error:
                return error
            conversation.project_id = project
        return api_response(_conversation_dict(conversation))

    @http.route('/api/v1/teacher/ai/messages/<int:message_id>/files/<int:attachment_id>', type='http',
                auth='public', methods=['GET'], csrf=False)
    @require_auth
    def message_file(self, message_id, attachment_id, **kwargs):
        message = request.env['bxi.ai.message'].sudo().browse(message_id).exists()
        if not message or message.conversation_id.user_id != request.env.user:
            return api_error('File not found.', status=404, code='not_found')
        attachment = message.attachment_ids.filtered(lambda a: a.id == attachment_id)
        if not attachment:
            return api_error('File not found.', status=404, code='not_found')
        return api_file_response(attachment.raw or b'', attachment.name,
                                 attachment.mimetype or 'application/octet-stream')

    # -- saving an answer -------------------------------------------------------

    @http.route('/api/v1/teacher/ai/messages/<int:message_id>/save', type='http', auth='public', methods=['POST'],
                csrf=False)
    @require_auth
    def save(self, message_id, **kwargs):
        """Save an AI answer: {"as": "lesson_plan" | "assignment" | "note",
        "class_id", "subject_id", "section_id"?, "chapter_id"?, "title"?}
        plus, for a lesson plan, "start_date"? (default today) /
        "end_date"? (default the start date) and "quarter_id"? (default the term covering the start
        date). A lesson plan goes for review; an assignment becomes an
        Assignment Generator draft; notes a draft note. The lesson plan
        and the assignment are one more AI call each. 403
        not_your_subject for a class and subject you do not teach."""
        env = request.env
        message = env['bxi.ai.message'].sudo().browse(message_id).exists()
        if not message or message.conversation_id.user_id != env.user:
            return api_error('Message not found.', status=404, code='not_found')
        if message.role != 'assistant':
            return api_error('Only an AI answer can be saved.', status=400, code='not_an_answer')
        payload = json_body() or {}
        kind = payload.get('as')
        if kind not in SAVE_AS:
            return api_error('as must be lesson_plan, assignment or note.', status=400, code='invalid_as')
        context = school_context(env)
        teacher = context['faculty']
        if not teacher:
            return api_error('No teacher profile is linked to this account.', status=403, code='not_a_teacher')
        permissions = env.user._bxi_teacher_permissions(context)
        if kind == 'lesson_plan' and not permissions['lesson_plans']:
            return api_error('You are not allowed to create lesson plans.', status=403,
                             code='teacher_permission_denied')
        if kind == 'assignment' and not permissions['homework']:
            return api_error('You are not allowed to assign homework.', status=403, code='teacher_permission_denied')
        conversation = message.conversation_id
        refs = {}
        for key, model in (('class_id', 'op.course'), ('subject_id', 'op.subject'), ('section_id', 'op.batch'),
                           ('chapter_id', 'bxi.syllabus.chapter')):
            default = conversation[key] if key in ('class_id', 'subject_id') else None
            record, error = resolve_record(env, model, payload.get(key), key)
            if error:
                return error
            refs[key] = record or default or env[model]
        for key in ('class_id', 'subject_id'):
            if not refs[key]:
                return api_error('%s is required.' % key, status=400, code='missing_%s' % key)
        course, subject, section, chapter = refs['class_id'], refs['subject_id'], refs['section_id'], refs['chapter_id']
        if section and section.course_id != course:
            return api_error('The section must belong to the class.', status=400, code='section_not_in_class')
        if chapter and (chapter.class_id, chapter.subject_id) != (course, subject):
            return api_error('The chapter must be from the class and subject.', status=400, code='chapter_mismatch')
        if not _teaches(env, context, course.id, subject.id):
            return _not_teaching()
        # Everything is checked before the AI is asked (each call is paid).
        today = fields.Date.context_today(env.user)
        dates = {}
        for key in ('start_date', 'end_date'):
            # The end date defaults to the start date, the start date to today.
            default = dates.get('start_date', today)
            dates[key], error = parse_date(payload[key], key) if payload.get(key) else (default, None)
            if error:
                return error
        quarter = env['op.academic.term']
        if kind == 'lesson_plan':
            if dates['end_date'] < dates['start_date']:
                return api_error('end_date cannot be before start_date.', status=400, code='invalid_dates')
            quarter, error = resolve_record(env, 'op.academic.term', payload.get('quarter_id'), 'quarter_id')
            if error:
                return error
            quarter = quarter or env['bxi.lesson.plan']._bxi_quarter_for(dates['start_date'])
            if not quarter:
                return api_error('No academic term (quarter) covers the start date: add one first, or send '
                                 'quarter_id.', status=400, code='no_quarter')
        spec = {'class_name': course.name, 'subject_name': subject.name, 'chapter': chapter.name if chapter else None}
        title = str(payload.get('title') or '').strip() or conversation.name
        Writer = env['bxi.teacher.ai'].sudo()
        try:
            if kind == 'lesson_plan':
                structured = Writer.lesson_plan_from_text(message.content or '', spec)
            elif kind == 'assignment':
                rows = Writer.questions_from_text(message.content or '', spec)
        except UserError as exc:
            return ai_error(exc)

        def create():
            if kind == 'lesson_plan':
                lines = []
                for field, line_type in (('recall_questions', 'recall_question'), ('class_work', 'class_work'),
                                         ('home_work', 'home_work'), ('teaching_aids', 'teaching_aid')):
                    for index, text in enumerate(structured.get(field) or [], start=1):
                        if str(text).strip():
                            lines.append((0, 0, {'line_type': line_type, 'name': str(text).strip()[:500],
                                                 'sequence': index * 10}))
                record = env['bxi.lesson.plan'].sudo().create({
                    'teacher_id': teacher.id, 'class_id': course.id, 'subject_id': subject.id,
                    'batch_id': section.id or False, 'chapter_id': chapter.id or False,
                    'topic': str(structured.get('topic') or title)[:200],
                    'objective': structured.get('objective') or '-',
                    'activities': structured.get('activities') or '-',
                    'resources': structured.get('resources') or '-',
                    'assessment_method': structured.get('assessment_method') or '-',
                    'start_date': dates['start_date'], 'end_date': dates['end_date'],
                    'plan_date': dates['start_date'], 'quarter_id': quarter.id, 'line_ids': lines,
                })
            elif kind == 'assignment':
                record = env['bxi.exam'].sudo().create({
                    'name': title[:200], 'class_id': course.id, 'subject_id': subject.id,
                    'teacher_id': teacher.id, 'source': 'ai', 'bxi_generator': True,
                    'bxi_assignment_type': 'homework', 'bxi_chapter_id': chapter.id or False,
                    'bxi_batch_ids': [(6, 0, section.ids)], 'bxi_conversation_id': conversation.id,
                })
                record._bxi_set_questions(split_marks(rows))
            else:
                record = env['bxi.study.note'].sudo().create({
                    'name': title[:200], 'course_id': course.id, 'subject_id': subject.id,
                    'batch_ids': [(6, 0, section.ids)], 'faculty_id': teacher.id, 'bxi_source': 'ai',
                    'bxi_chapter_id': chapter.id or False, 'chapter': chapter.name if chapter else False,
                    'content': markdown_html(message.content or ''), 'state': 'draft',
                    'bxi_visible_to_students': True,
                })
            return env['bxi.ai.library.item'].sudo().create({
                'name': record.display_name or title, 'user_id': env.user.id, 'message_id': message.id,
                'kind': kind, 'res_model': record._name, 'res_id': record.id,
            })

        item, error = atomic(create)
        if error:
            return error
        return api_response(_library_dict(item), status=201)

    @http.route('/api/v1/teacher/ai/library', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def library(self, **kwargs):
        """What you saved from your chats: ?kind=lesson_plan|assignment|note,
        ?q, paging."""
        error = self._guard()
        if error:
            return error
        limit, offset, error = parse_pagination(kwargs)
        if error:
            return error
        domain = [('user_id', '=', request.env.user.id)]
        if kwargs.get('kind'):
            if kwargs['kind'] not in SAVE_AS:
                return api_error('kind must be lesson_plan, assignment or note.', status=400, code='invalid_kind')
            domain.append(('kind', '=', kwargs['kind']))
        if kwargs.get('q'):
            domain.append(('name', 'ilike', kwargs['q']))
        Item = request.env['bxi.ai.library.item'].sudo()
        total = Item.search_count(domain)
        return api_response({'items': [_library_dict(i) for i in Item.search(domain, limit=limit, offset=offset)]},
                            meta={'total': total, 'limit': limit, 'offset': offset})

    @http.route('/api/v1/teacher/ai/library/<int:item_id>/delete', type='http', auth='public', methods=['POST'],
                csrf=False)
    @require_auth
    def library_delete(self, item_id, **kwargs):
        """Take an item out of the Library (the lesson plan, assignment or
        note itself stays)."""
        item = request.env['bxi.ai.library.item'].sudo().browse(item_id).exists()
        if not item or item.user_id != request.env.user:
            return api_error('Library item not found.', status=404, code='not_found')
        item.unlink()
        return api_response({'id': item_id, 'deleted': True})

    # -- projects ---------------------------------------------------------------

    @http.route('/api/v1/teacher/ai/projects', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def projects(self, **kwargs):
        error = self._guard()
        if error:
            return error
        projects = request.env['bxi.ai.project'].sudo().search([('user_id', '=', request.env.user.id)])
        return api_response({'projects': [{'id': p.id, 'name': p.name, 'conversation_count': p.conversation_count}
                                          for p in projects]})

    @http.route('/api/v1/teacher/ai/projects', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def new_project(self, **kwargs):
        """{"name"}"""
        error = self._guard()
        if error:
            return error
        name = str((json_body() or {}).get('name') or '').strip()
        if not name:
            return api_error('name is required.', status=400, code='missing_name')
        project = request.env['bxi.ai.project'].sudo().create({'name': name[:120], 'user_id': request.env.user.id})
        return api_response({'id': project.id, 'name': project.name, 'conversation_count': 0}, status=201)

    @http.route('/api/v1/teacher/ai/projects/<int:project_id>/<any("rename", "delete"):action>', type='http',
                auth='public', methods=['POST'], csrf=False)
    @require_auth
    def manage_project(self, project_id, action, **kwargs):
        """rename {"name"}; delete (its chats stay, outside any project)."""
        project = request.env['bxi.ai.project'].sudo().browse(project_id).exists()
        if not project or project.user_id != request.env.user:
            return api_error('Project not found.', status=404, code='not_found')
        if action == 'delete':
            project.unlink()
            return api_response({'id': project_id, 'deleted': True})
        name = str((json_body() or {}).get('name') or '').strip()
        if not name:
            return api_error('name is required.', status=400, code='missing_name')
        project.name = name[:120]
        return api_response({'id': project.id, 'name': project.name,
                             'conversation_count': project.conversation_count})
