# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""Student-wise subject notes: the study notes of a student's class, subject
by subject, one note with links to its files, and which notes the student
has read. The notes themselves are written with /notes (study_notes.py)."""
from datetime import datetime, time, timedelta

import pytz

from odoo import http
from odoo.fields import Domain
from odoo.http import request

from odoo.addons.bxi_api.controllers.auth import api_error, api_response, require_auth

from .common import (
    date_str, get_app_student, is_true, parse_date, parse_pagination, ref, resolve_record, running_enrollment,
    school_context,
)
from .file_links import open_link, private, send_attachment, signed_link
from .student_books import is_pdf
from .student_records import _student_header
from .study_notes import (
    PRIORITIES, _note_dict, family_note_access, note_pdf_response, pdf_not_offered, student_notes_domain,
)

LINK_SCOPE = 'bxi_api_support.note_file'
NOTE_PDF = 0  # in a link: the note itself, not one of its files


def _visible_note(student, note_id):
    return request.env['bxi.study.note'].sudo().search(
        student_notes_domain(request.env, student) & Domain('id', '=', note_id), limit=1)


def _reads(student, notes):
    """{note id: read row} of the student."""
    return {row.note_id.id: row for row in request.env['bxi.study.note.read'].sudo().search(
        [('student_id', '=', student.id), ('note_id', 'in', notes.ids)])}


def _row(note, reads):
    read = reads.get(note.id)
    return dict(_note_dict(note), read=bool(read), read_on=date_str(read.read_on) if read else None,
                details_url='/api/v1/student/notes/%s' % note.id)


def _file_dict(note, attachment, student):
    if attachment.type == 'url':
        return {'id': attachment.id, 'name': attachment.name, 'kind': 'link', 'mimetype': None, 'size': None,
                'view_url': attachment.url, 'download_url': attachment.url, 'expires_at': None}
    return dict({
        'id': attachment.id, 'name': attachment.name, 'kind': 'pdf' if is_pdf(attachment) else 'file',
        'mimetype': attachment.mimetype or None, 'size': attachment.file_size,
    }, **signed_link(LINK_SCOPE, 'api/v1/student/notes/%s/files/%s' % (note.id, attachment.id), student, note.id,
                     attachment.id))


def _date_domain(date_from, date_to):
    """(domain, error): published between two days of the caller's time zone."""
    domain = Domain.TRUE
    for key, value, operator, shift in (('date_from', date_from, '>=', 0), ('date_to', date_to, '<', 1)):
        if not value:
            continue
        day, error = parse_date(value, key)
        if error or not 1970 <= day.year <= 2100:
            return None, api_error('%s must be a date, YYYY-MM-DD.' % key, status=400, code='invalid_%s' % key)
        local = request.env.tz.localize(datetime.combine(day + timedelta(days=shift), time.min))
        domain &= Domain('publish_date', operator, local.astimezone(pytz.utc).replace(tzinfo=None))
    return domain, None


def _filters(student, params):
    """(domain or None when nothing is narrowed, error) of the filters other
    than the subject."""
    env = request.env
    domain, error = _date_domain(params.get('date_from'), params.get('date_to'))
    if error:
        return None, error
    for key, field in (('chapter', 'chapter'), ('tag', 'tag_ids.name')):
        text = (params.get(key) or '').replace('\x00', '').strip()
        if text:
            domain &= Domain(field, 'ilike', text)
    if params.get('priority'):
        if params['priority'] not in PRIORITIES:
            return None, api_error('priority must be normal or high.', status=400, code='invalid_priority')
        domain &= Domain('priority', '=', params['priority'])
    teacher, error = resolve_record(env, 'op.faculty', params.get('teacher_id'), 'teacher_id')
    if error:
        return None, error
    if teacher:
        domain &= Domain('faculty_id', '=', teacher.id)
    q = (params.get('q') or '').replace('\x00', '').strip()
    if q:
        domain &= Domain.OR([Domain(field, 'ilike', q) for field in ('name', 'summary', 'chapter')])
    if is_true(params.get('bookmarked')):
        domain &= Domain('bookmark_user_ids', 'in', env.user.ids)
    if is_true(params.get('unread')):
        read = env['bxi.study.note.read'].sudo().search([('student_id', '=', student.id)]).note_id
        domain &= Domain('id', 'not in', read.ids)
    return (None if domain.is_true() else domain), None


class BxiApiSupportStudentNotesController(http.Controller):

    @http.route('/api/v1/student/notes', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def notes(self, student_id=None, subject_id=None, **kwargs):
        """The student's notes, subject by subject and newest first. Every
        subject of the student is listed, also without notes (not when the
        notes are filtered). Filters: subject_id, chapter, tag, priority
        (normal / high), teacher_id, date_from and date_to (published), q
        (title, summary, chapter), bookmarked=1, unread=1. limit / offset
        page the notes (all of them when left out); the counts stay those of
        all that match. ?view=recent (the Notes screen's "Recent Notes" and
        "Load More"): one `notes` list, newest first across subjects, and
        `subjects` without their notes (the subject chips)."""
        env = request.env
        student, error = get_app_student(env, student_id)
        if error:
            return error
        view = kwargs.get('view') or 'subjects'
        if view not in ('subjects', 'recent'):
            return api_error('view must be subjects or recent.', status=400, code='invalid_view')
        limit, offset, error = parse_pagination(kwargs)
        if error:
            return error
        subject, error = resolve_record(env, 'op.subject', subject_id, 'subject_id')
        if error:
            return error
        filters, error = _filters(student, kwargs)
        if error:
            return error

        domain = student_notes_domain(env, student) & (Domain.TRUE if filters is None else filters)
        if subject:
            domain &= Domain('subject_id', '=', subject.id)
        found = env['bxi.study.note'].sudo().search(domain)
        subjects = found.subject_id
        if filters is None:
            enrollment = running_enrollment(student)
            own = enrollment.subject_ids or enrollment.course_id.subject_ids
            subjects |= (own & subject) if subject else own
        subjects = subjects.sorted(lambda s: ((s.name or '').lower(), s.id))
        reads = _reads(student, found)
        by_subject = {s: found.filtered(lambda n, s=s: n.subject_id == s) for s in subjects}
        ordered = env['bxi.study.note'].sudo().concat(*by_subject.values())
        paged = kwargs.get('limit') is not None
        page = ordered[offset:offset + limit] if paged else ordered[offset:]

        def unread(notes):
            return len([note for note in notes if note.id not in reads])

        if view == 'recent':
            recent = found.sorted(lambda n: (n.publish_date or n.create_date, n.id), reverse=True)
            page = recent[offset:offset + limit] if paged else recent[offset:]
            return api_response({
                'student': _student_header(student),
                'total_notes': len(found),
                'unread': unread(found),
                'subjects': [{'id': s.id, 'name': s.name, 'code': s.code or None, 'note_count': len(notes),
                              'unread': unread(notes)} for s, notes in by_subject.items()],
                'notes': [_row(note, reads) for note in page],
            }, meta={'total': len(found), 'limit': limit if paged else None, 'offset': offset})

        return api_response({
            'student': _student_header(student),
            'total_notes': len(found),
            'unread': unread(found),
            'subjects': [{
                'id': s.id,
                'name': s.name,
                'code': s.code or None,
                'note_count': len(notes),
                'unread': unread(notes),
                'notes': [_row(note, reads) for note in notes if note in page],
            } for s, notes in by_subject.items()],
        }, meta={'total': len(found), 'limit': limit if paged else None, 'offset': offset})

    @http.route('/api/v1/student/notes/<int:note_id>', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def note_details(self, note_id, student_id=None, **kwargs):
        """One of the student's notes: content, key points, related notes,
        `files`, and `pdf` (the note itself as a PDF). The links work
        without a login header until `expires_at` (1 hour). 404 for a note
        that is not the student's. Reading does not mark it as read."""
        student, error = get_app_student(request.env, student_id)
        if error:
            return error
        note = _visible_note(student, note_id)
        if not note:
            return api_error('Note not found.', status=404, code='not_found')
        data = _note_dict(note, detail=True, related_domain=student_notes_domain(request.env, student))
        # Replaced by `files`, which also has the links.
        data.pop('attachments')
        access = family_note_access(note, data)
        return api_response(dict(
            data, **{key: value for key, value in _row(note, _reads(student, note)).items() if key not in data},
            student=ref(student),
            files=[_file_dict(note, attachment, student)
                   for attachment in note.attachment_ids.sorted(lambda a: (not is_pdf(a), a.id))],
            pdf=signed_link(LINK_SCOPE, 'api/v1/student/notes/%s/pdf' % note.id, student, note.id, NOTE_PDF)
            if access['can_download_pdf'] else None))

    @http.route('/api/v1/student/notes/<int:note_id>/read', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def mark_read(self, note_id, **kwargs):
        """The student has read this note. Only the student's own login (a
        parent or teacher opening it does not count). Calling it again
        changes nothing: `read_on` stays the first time."""
        student = school_context(request.env)['student']
        if not student:
            return api_error('Only the student can mark a note as read.', status=403, code='forbidden')
        note = _visible_note(student, note_id)
        if not note:
            return api_error('Note not found.', status=404, code='not_found')
        row = request.env['bxi.study.note.read']._bxi_mark(student, note)
        return api_response({'id': note.id, 'read': True, 'read_on': date_str(row.read_on)})

    # -- links (no login header) --------------------------------------------------

    def _linked_note(self, note_id, file_id, token):
        gone = api_error('Note not found.', status=404, code='not_found')
        student, error = open_link(LINK_SCOPE, token, note_id, file_id, gone)
        if error:
            return None, error
        note = _visible_note(student, note_id)
        return (note, None) if note else (None, gone)

    @http.route('/api/v1/student/notes/<int:note_id>/files/<int:file_id>', type='http', auth='public',
                methods=['GET'], csrf=False)
    def note_file(self, note_id, file_id, token=None, download=None, **kwargs):
        """The file behind a link from the note's details. 403 link_expired
        after an hour, 403 invalid_link when the link was changed, 404 once
        the caller, the student or the file no longer has access."""
        note, error = self._linked_note(note_id, file_id, token)
        if error:
            return error
        attachment = note.attachment_ids.filtered(lambda a: a.id == file_id and a.type == 'binary')
        if not attachment:
            return api_error('File not found.', status=404, code='not_found')
        return send_attachment(attachment, download)

    @http.route('/api/v1/student/notes/<int:note_id>/pdf', type='http', auth='public', methods=['GET'], csrf=False)
    def note_pdf(self, note_id, token=None, download=None, **kwargs):
        """The note itself as a PDF, behind the `pdf` link of its details."""
        note, error = self._linked_note(note_id, NOTE_PDF, token)
        if error:
            return error
        if not family_note_access(note)['can_download_pdf']:
            return pdf_not_offered()
        response = private(note_pdf_response(note))
        if not is_true(download):
            # Same file name, shown in the viewer.
            response.headers['Content-Disposition'] = response.headers['Content-Disposition'].replace(
                'attachment', 'inline', 1)
        return response
