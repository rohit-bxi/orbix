# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""Study notes (bxi_student_learning) - the student app's Notes and Note
Details screens, and teachers publishing notes for their classes."""
from odoo import _, fields, http
from odoo.fields import Domain
from odoo.http import request

from odoo.addons.bxi_api.controllers.auth import api_error, api_file_response, api_response, parse_int, require_auth

from .academic import _is_coordinator_or_manager
from .common import (
    STUDENT_STAFF_GROUPS, date_str, get_app_student, is_true, json_body, parse_pagination, ref, resolve_record, resolve_records, running_enrollment,
    school_context,
)
from .notice import _notice_dict, _visible_domain as visible_notices_domain
from .people_account import PeopleError, transaction
from .people_fields import _document_entries, apply_document_sets

PRIORITIES = ('normal', 'high')
TEXT_FIELDS = ('chapter', 'summary', 'key_points', 'content')


def _lines(text):
    return [line.strip() for line in (text or '').splitlines() if line.strip()]


def _attachment_list(attachments):
    return [{'id': a.id, 'name': a.name, 'mimetype': a.mimetype or None, 'size': a.file_size} for a in attachments]


def student_notes_domain(env, students):
    """The published notes any of `students` sees."""
    domains = [env['bxi.study.note']._bxi_student_domain(enrollment)
               for enrollment in (running_enrollment(student) for student in students) if enrollment]
    return Domain.OR(domains) if domains else Domain.FALSE


def _note_dict(note, detail=False, related_domain=None):
    """`related_domain`: the notes the reader may see."""
    user = request.env.user
    data = {
        'id': note.id,
        'title': note.name,
        'subject': ref(note.subject_id),
        'class': ref(note.course_id),
        'sections': [ref(b) for b in note.batch_ids],
        'teacher': ref(note.faculty_id),
        'chapter': note.chapter or None,
        'priority': note.priority,
        'tags': [t.name for t in note.tag_ids],
        'summary': note.summary or None,
        'key_points': _lines(note.key_points),
        'read_minutes': note.read_minutes,
        'publish_date': date_str(note.publish_date),
        'updated_at': date_str(note.write_date),
        'state': note.state,
        'comment_count': note.comment_count,
        'attachment_count': len(note.attachment_ids),
        'bookmarked': user in note.bookmark_user_ids,
    }
    if detail:
        related = request.env['bxi.study.note'].sudo().search(Domain([
            ('id', '!=', note.id), ('state', '=', 'published'), ('subject_id', '=', note.subject_id.id),
            ('course_id', '=', note.course_id.id)]) & Domain(related_domain or []), limit=3)
        data.update({
            'content': note.content or None,
            'attachments': _attachment_list(note.attachment_ids),
            'related': [{'id': r.id, 'title': r.name, 'chapter': r.chapter or None, 'read_minutes': r.read_minutes}
                        for r in related],
        })
    return data


def note_pdf_response(note):
    pdf, _type = request.env['ir.actions.report'].sudo()._render_qweb_pdf(
        'bxi_student_learning.action_report_study_note', note.ids)
    return api_file_response(pdf, 'Note - %s.pdf' % note.name)


def _comment_dict(comment):
    user = request.env.user
    return {
        'id': comment.id,
        'author': {'id': comment.author_id.id, 'name': comment.author_id.name},
        'body': comment.body,
        'created_at': date_str(comment.create_date),
        'parent_id': comment.parent_id.id or None,
        'likes': len(comment.like_user_ids),
        'liked': user in comment.like_user_ids,
        'replies': [_comment_dict(r) for r in comment.reply_ids.filtered(lambda r: not r.hidden).sorted('id')],
    }


def family_note_access(note, data=None):
    """What a student or parent may do with the note, from its Download
    Format: PDF (Printable) has no online text, View Online Only no PDF.
    With `data` (the note's dict), drops what is not offered."""
    can_pdf = note._bxi_student_can_pdf() if 'bxi_download_format' in note._fields else True
    online = note._bxi_student_can_read_online() if 'bxi_download_format' in note._fields else True
    access = {'download_format': note.bxi_download_format if 'bxi_download_format' in note._fields else 'both',
              'can_download_pdf': can_pdf, 'can_read_online': online}
    if data is not None:
        data.update(access)
        if not online:
            data['content'] = None
    return access


def pdf_not_offered():
    return api_error('The teacher shares these notes to read in the app only, not as a PDF.', status=403,
                     code='pdf_not_offered')


def _can_edit(env, note):
    context = school_context(env)
    return _is_coordinator_or_manager(env.user) or (context['faculty'] and note.faculty_id == context['faculty'])


def _is_office(user):
    return any(user.has_group(group) for group in STUDENT_STAFF_GROUPS)


def _teaches(env, context, course_id, subject_id):
    """Whether the teacher takes this subject in this class: by the subject
    mapping or the timetable, or it is one of their subjects and the class
    is assigned to them."""
    teacher = context['faculty']
    if env['bxi.subject.mapping'].sudo().search_count([
            ('teacher_id', '=', teacher.id), ('class_id', '=', course_id), ('subject_id', '=', subject_id)], limit=1):
        return True
    if env['bxi.timetable.line'].sudo().search_count([
            ('teacher_id', '=', teacher.id), ('timetable_id.course_id', '=', course_id),
            ('subject_id', '=', subject_id)], limit=1):
        return True
    return course_id in context['teaching_courses'].ids and subject_id in teacher.faculty_subject_ids.ids


def _not_teaching():
    return api_error('You do not teach this subject in this class.', status=403, code='not_your_subject')


def _note_vals(payload, note=None):
    """(vals, files, error) from a teacher's create / update body."""
    env = request.env
    vals = {}
    if 'title' in payload:
        if not isinstance(payload['title'], str) or not payload['title'].strip():
            return None, None, api_error('title is required.', status=400, code='missing_title')
        vals['name'] = payload['title'].strip()
    for key, model, field in (('subject_id', 'op.subject', 'subject_id'), ('class_id', 'op.course', 'course_id')):
        if key in payload:
            record, error = resolve_record(env, model, payload[key], key)
            if error:
                return None, None, error
            if not record:
                return None, None, api_error('%s is required.' % key, status=400, code='missing_%s' % key)
            vals[field] = record.id
    if 'section_ids' in payload:
        sections, error = resolve_records(env, 'op.batch', payload['section_ids'] or [], 'section_ids')
        if error:
            return None, None, error
        course_id = vals.get('course_id') or (note.course_id.id if note else None)
        if sections.filtered(lambda b: b.course_id.id != course_id):
            return None, None, api_error('Every section must belong to the class.', status=400,
                                         code='section_not_in_class')
        vals['batch_ids'] = [(6, 0, sections.ids)]
    for key in TEXT_FIELDS:
        if key in payload:
            value = payload[key]
            if isinstance(value, list) and key == 'key_points':
                value = '\n'.join(str(v) for v in value)
            vals[key] = value or False
    if 'priority' in payload:
        if payload['priority'] not in PRIORITIES:
            return None, None, api_error('priority must be normal or high.', status=400, code='invalid_priority')
        vals['priority'] = payload['priority']
    if 'tags' in payload:
        Tag = env['bxi.study.note.tag'].sudo()
        tags = Tag
        for name in payload['tags'] or []:
            name = str(name or '').strip()
            if name:
                tags |= Tag.search([('name', '=ilike', name)], limit=1) or Tag.create({'name': name})
        vals['tag_ids'] = [(6, 0, tags.ids)]
    files = None
    if 'attachments' in payload:
        files, error = _document_entries(payload['attachments'], 'attachments', 'attachments', 10 * 1024 * 1024)
        if error:
            return None, None, error
    return vals, files, None


class BxiApiSupportStudyNotesController(http.Controller):

    def _note(self, note_id, for_edit=False):
        env = request.env
        note = env['bxi.study.note'].sudo().browse(note_id).exists()
        if not note.active:  # none, or deleted
            return None, api_error('Note not found.', status=404, code='not_found')
        if for_edit:
            if not _can_edit(env, note):
                return None, api_error('Only the note\'s teacher or a coordinator can change it.', status=403,
                                       code='forbidden')
            return note, None
        if _can_edit(env, note):
            return note, None
        context = school_context(env)
        if note.state == 'published' and (context['faculty'] or _is_office(env.user)):
            return note, None
        if note.filtered_domain(student_notes_domain(env, context['students'])):
            return note, None
        return None, api_error('Note not found.', status=404, code='not_found')

    # -- students -------------------------------------------------------------

    @http.route('/api/v1/notes', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def list_notes(self, student_id=None, subject_id=None, q=None, bookmarked=None, state=None, **kwargs):
        """Student (or a parent's child): the Notes screen - `subjects` (the
        chips, with counts), `announcement` (the latest pinned notice),
        `today` (published today) and `recent` (the rest, paginated);
        ?subject_id, ?q, ?bookmarked=1. Teacher: their Notes
        Library (coordinators: all), ?state=draft|published, ?unsaved=1
        (AI notes not yet saved or published)."""
        env = request.env
        limit, offset, error = parse_pagination(kwargs)
        if error:
            return error
        Note = env['bxi.study.note'].sudo()
        context = school_context(env)
        filters = []
        if subject_id:
            value, error = parse_int(subject_id, 'subject_id')
            if error:
                return error
            filters.append(('subject_id', '=', value))
        q = (q or '').replace('\x00', '').strip()
        if q:
            filters += ['|', ('name', 'ilike', q), ('summary', 'ilike', q)]
        if bookmarked in ('1', 'true', 'True'):
            filters.append(('bookmark_user_ids', 'in', env.user.id))

        if student_id or (context['students'] and not context['faculty']):
            student, error = get_app_student(env, student_id)
            if error:
                return error
            enrollment = running_enrollment(student)
            if not enrollment:
                return api_response({'subjects': [], 'announcement': None, 'today': [], 'recent': []},
                                    meta={'total': 0, 'limit': limit, 'offset': offset})
            visible = Note._bxi_student_domain(enrollment)
            subjects = {}
            for note in Note.search(visible):
                entry = subjects.setdefault(note.subject_id.id, {'id': note.subject_id.id,
                                                                 'name': note.subject_id.name, 'count': 0})
                entry['count'] += 1
            notes = Note.search(visible + filters)
            today = fields.Date.context_today(Note)
            todays = notes.filtered(lambda n: n.publish_date
                                    and fields.Datetime.context_timestamp(n, n.publish_date).date() == today)
            rest = notes - todays
            notice = env['bxi.notice'].sudo().search(visible_notices_domain(env), order='is_pinned desc, id desc',
                                                     limit=1) if 'bxi.notice' in env else None
            return api_response({
                'subjects': sorted(subjects.values(), key=lambda s: s['name'] or ''),
                'announcement': _notice_dict(notice) if notice else None,
                'today': [_note_dict(n) for n in todays],
                'recent': [_note_dict(n) for n in rest[offset:offset + limit]],
            }, meta={'total': len(rest), 'limit': limit, 'offset': offset})

        if not (context['faculty'] or _is_coordinator_or_manager(env.user)):
            return api_error('student_id is required.', status=400, code='missing_student_id')
        domain = list(filters)
        if not _is_coordinator_or_manager(env.user):
            domain.append(('faculty_id', '=', context['faculty'].id))
        # The Notes Library: notes the AI has just written stay out until saved
        # or published (?unsaved=1 lists those instead).
        if 'bxi_in_library' in Note._fields:
            domain.append(('bxi_in_library', '=', not is_true(kwargs.get('unsaved'))))
        if state:
            domain.append(('state', '=', state))
        total = Note.search_count(domain)
        notes = Note.search(domain, limit=limit, offset=offset)
        return api_response({'notes': [_note_dict(n) for n in notes]},
                            meta={'total': total, 'limit': limit, 'offset': offset})

    @http.route('/api/v1/notes/<int:note_id>', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def get_note(self, note_id, **kwargs):
        note, error = self._note(note_id)
        if error:
            return error
        env, context = request.env, school_context(request.env)
        family_only = not (context['faculty'] or _is_coordinator_or_manager(env.user) or _is_office(env.user))
        data = _note_dict(
            note, detail=True, related_domain=student_notes_domain(env, context['students']) if family_only else None)
        if family_only:
            family_note_access(note, data)
        if _can_edit(env, note):
            from .teacher_content import note_extra
            data.update(note_extra(note))
        return api_response(data)

    @http.route('/api/v1/notes/<int:note_id>/pdf', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def note_pdf(self, note_id, **kwargs):
        """The Note Details screen's "Download PDF" (403 pdf_not_offered
        for a student or parent when the note is View Online Only)."""
        note, error = self._note(note_id)
        if error:
            return error
        env, context = request.env, school_context(request.env)
        family_only = not (context['faculty'] or _is_coordinator_or_manager(env.user) or _is_office(env.user))
        if family_only and not family_note_access(note)['can_download_pdf']:
            return pdf_not_offered()
        return note_pdf_response(note)

    @http.route('/api/v1/notes/<int:note_id>/attachments/<int:attachment_id>', type='http', auth='public',
                methods=['GET'], csrf=False)
    @require_auth
    def note_attachment(self, note_id, attachment_id, **kwargs):
        note, error = self._note(note_id)
        if error:
            return error
        attachment = note.attachment_ids.filtered(lambda a: a.id == attachment_id)
        if not attachment:
            return api_error('Attachment not found.', status=404, code='not_found')
        return api_file_response(attachment.raw, attachment.name, attachment.mimetype or 'application/octet-stream')

    @http.route('/api/v1/notes/<int:note_id>/bookmark', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def bookmark(self, note_id, **kwargs):
        """{"bookmarked": true|false}; without it, toggles."""
        note, error = self._note(note_id)
        if error:
            return error
        payload = json_body() or {}
        user = request.env.user
        wanted = payload['bookmarked'] if 'bookmarked' in payload else user not in note.bookmark_user_ids
        note.bookmark_user_ids = [(4 if wanted else 3, user.id)]
        return api_response({'id': note.id, 'bookmarked': bool(wanted)})

    @http.route('/api/v1/notes/<int:note_id>/comments', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def comments(self, note_id, **kwargs):
        note, error = self._note(note_id)
        if error:
            return error
        limit, offset, error = parse_pagination(kwargs)
        if error:
            return error
        top = note.comment_ids.filtered(lambda c: not c.hidden and not c.parent_id)
        return api_response({'comments': [_comment_dict(c) for c in top[offset:offset + limit]]},
                            meta={'total': len(top), 'limit': limit, 'offset': offset})

    @http.route('/api/v1/notes/<int:note_id>/comments', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def add_comment(self, note_id, **kwargs):
        """{"body", "parent_id"? (reply)}"""
        note, error = self._note(note_id)
        if error:
            return error
        payload = json_body() or {}
        body = payload.get('body')
        if not isinstance(body, str) or not body.strip():
            return api_error('body is required.', status=400, code='missing_body')
        vals = {'note_id': note.id, 'author_id': request.env.user.id, 'body': body.strip()[:2000]}
        if payload.get('parent_id'):
            parent_id, error = parse_int(payload['parent_id'], 'parent_id')
            if error:
                return error
            parent = note.comment_ids.filtered(lambda c: c.id == parent_id and not c.hidden)
            if not parent:
                return api_error('parent_id is not a comment of this note.', status=400, code='invalid_parent_id')
            vals['parent_id'] = parent.id
        comment = request.env['bxi.study.note.comment'].sudo().create(vals)
        return api_response(_comment_dict(comment), status=201)

    @http.route('/api/v1/notes/comments/<int:comment_id>/like', type='http', auth='public', methods=['POST'],
                csrf=False)
    @require_auth
    def like_comment(self, comment_id, **kwargs):
        comment = request.env['bxi.study.note.comment'].sudo().browse(comment_id).exists()
        if not comment or comment.hidden:
            return api_error('Comment not found.', status=404, code='not_found')
        _note, error = self._note(comment.note_id.id)
        if error:
            return error
        user = request.env.user
        comment.like_user_ids = [(3 if user in comment.like_user_ids else 4, user.id)]
        return api_response(_comment_dict(comment))

    # -- teachers -------------------------------------------------------------

    @http.route('/api/v1/notes', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def create_note(self, **kwargs):
        """Teachers (for the subjects and classes they teach, else 403
        not_your_subject) and coordinators: {"title", "subject_id",
        "class_id", "section_ids"?, "chapter"?, "priority"?, "tags"?,
        "summary"?, "key_points"? (list or lines), "content"? (HTML),
        "attachments"? [base64 | {data, filename}], "publish"? (default
        true - students of the class are notified)}."""
        env = request.env
        context = school_context(env)
        coordinator = _is_coordinator_or_manager(env.user)
        if not (context['faculty'] or coordinator):
            return api_error('Only teachers and coordinators can publish notes.', status=403, code='forbidden')
        payload = json_body() or {}
        for key in ('title', 'subject_id', 'class_id'):
            if not payload.get(key):
                return api_error('%s is required.' % key, status=400, code='missing_%s' % key)
        vals, files, error = _note_vals(payload)
        if error:
            return error
        if coordinator and payload.get('teacher_id'):
            teacher, error = resolve_record(env, 'op.faculty', payload['teacher_id'], 'teacher_id')
            if error:
                return error
            vals['faculty_id'] = teacher.id
        elif context['faculty']:
            vals['faculty_id'] = context['faculty'].id
        else:
            return api_error('teacher_id is required.', status=400, code='missing_teacher_id')
        if not coordinator and not _teaches(env, context, vals['course_id'], vals['subject_id']):
            return _not_teaching()

        def create():
            note = env['bxi.study.note'].sudo().create(vals)
            if files:
                apply_document_sets(note, {'attachment_ids': files})
            if payload.get('publish', True):
                note.action_publish()
                self._announce(note)
            return note

        note, error = transaction(create)
        if error:
            return error
        return api_response(_note_dict(note, detail=True), status=201)

    @http.route('/api/v1/notes/<int:note_id>/update', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def update_note(self, note_id, **kwargs):
        """Any create key; "attachments" is the whole list (ids to keep plus
        new files); "publish": true / false publishes or unpublishes. Auto
        Notes keys too: "format_style", "visible_to_students",
        "syllabus_chapter_id", "session_id" / "lecture_id" (the lecture),
        "taught_on", "download_format" (pdf | online | both). A
        change to the text clears an AI note's approval."""
        from .teacher_content import _check_note_links, note_extra, note_settings_vals
        note, error = self._note(note_id, for_edit=True)
        if error:
            return error
        payload = json_body() or {}
        vals, files, error = _note_vals(payload, note)
        if error:
            return error
        extra, error = note_settings_vals(request.env, {k: v for k, v in payload.items() if k in (
            'format_style', 'visible_to_students', 'syllabus_chapter_id', 'session_id', 'lecture_id', 'taught_on',
            'download_format')})
        if error:
            return error
        vals.update(extra)
        if note.bxi_approved and any(k in vals for k in ('name', 'summary', 'key_points', 'content')) \
                and payload.get('publish') is not True:
            vals.update(bxi_approved=False, bxi_approved_by=False, bxi_approved_on=False)
        course_id = vals.get('course_id', note.course_id.id)
        subject_id = vals.get('subject_id', note.subject_id.id)
        # Moved to another class or subject: one they teach.
        if (course_id, subject_id) != (note.course_id.id, note.subject_id.id) \
                and not _is_coordinator_or_manager(request.env.user) \
                and not _teaches(request.env, school_context(request.env), course_id, subject_id):
            return _not_teaching()

        def write():
            was_published = note.state == 'published'
            if vals:
                note.write(vals)
            link_error = _check_note_links(note)
            if link_error:
                raise PeopleError('invalid link', 'invalid_link', response=link_error)
            if files is not None:
                apply_document_sets(note, {'attachment_ids': files})
            if payload.get('publish') is True and not was_published:
                note.action_publish()
                if note.bxi_source == 'ai' and not note.bxi_approved:
                    note.action_bxi_approve()
                if note.bxi_visible_to_students:
                    self._announce(note)
            elif payload.get('publish') is False:
                note.action_unpublish()
            return True

        _result, error = transaction(write)
        if error:
            return error
        return api_response(dict(_note_dict(note, detail=True), **note_extra(note)))

    @http.route('/api/v1/notes/<int:note_id>/delete', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def delete_note(self, note_id, **kwargs):
        note, error = self._note(note_id, for_edit=True)
        if error:
            return error
        note.active = False
        return api_response({'id': note_id, 'deleted': True})

    @staticmethod
    def _announce(note):
        """Tell the class (or its chosen sections) a note was published."""
        domain = [('course_id', '=', note.course_id.id), ('state', '=', 'running')]
        if note.batch_ids:
            domain.append(('batch_id', 'in', note.batch_ids.ids))
        students = request.env['op.student.course'].sudo().search(domain).student_id
        request.env['bxi.notification'].sudo()._notify(
            students._bxi_family_users(), _('New notes: %s', note.name),
            '%s - %s' % (note.subject_id.name, note.faculty_id.name), category='note', record=note)
