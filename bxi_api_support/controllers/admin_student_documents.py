# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""Admin app - the office's review queue for the papers families upload:
list them by state or class, open one with its automatic checks, then
verify it, ask for a better copy, reject it, or put it back in the queue.
The family is notified of each decision (models/student_requests.py)."""
from odoo import http
from odoo.fields import Domain
from odoo.http import request

from odoo.addons.bxi_api.controllers.auth import api_error, api_response, require_auth
from odoo.addons.bxi_people_management.models.student_document import STATES, STUDENT_DOCUMENT_TYPES

from .common import atomic, json_body, parse_pagination, ref, resolve_record, running_enrollment
from .dashboard import _allowed
from .student_documents import OFFICE_GROUPS, _card, _detail, _option

BASE = '/api/v1/admin/student-documents'
# Waiting for a person first, then the oldest upload.
QUEUE_ORDER = {'needs_review': 0, 'processing': 1, 'rejected': 2, 'verified': 3}
MAX_NOTE = 2000


def _office():
    if not _allowed(request.env.user, OFFICE_GROUPS):
        return api_error('Only the school office can review student documents.', status=403, code='forbidden')
    return None


def _find(document_id):
    """(document, error): 403 for others, 404 for an unknown id."""
    error = _office()
    if error:
        return None, error
    document = request.env['bxi.student.document'].sudo().browse(document_id).exists()
    if not document:
        return None, api_error('Document not found.', status=404, code='not_found')
    return document, None


def _admin_row(document):
    student = document.student_id
    enrollment = running_enrollment(student)
    return dict(_card(document), **{
        'student': {'id': student.id, 'name': student.name, 'student_number': student.gr_no or None},
        'class': ref(enrollment.course_id),
        'section': ref(enrollment.batch_id),
        'review_note': document.review_note or None,
        'reviewed_by': ref(document.reviewed_by),
        'warnings': len(document.check_ids.filtered(lambda c: c.result == 'warn')),
        'actions': _actions(document),
    })


def _actions(document):
    state = document.state
    return {
        'can_verify': state != 'verified',
        'can_ask_better': state in ('processing', 'needs_review'),
        'can_reject': state != 'rejected',
        'can_reopen': state in ('verified', 'rejected', 'needs_review'),
    }


class BxiApiSupportAdminStudentDocumentsController(http.Controller):

    @http.route(BASE, type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def queue(self, state=None, class_id=None, section_id=None, student_id=None, doc_type=None, search=None,
              **kwargs):
        """The review queue: documents waiting for a person first, then the
        oldest upload. Filters: `state` (default: processing + needs_review;
        `all` for everything), `class_id`, `section_id`, `student_id`,
        `doc_type`, `search` (file or student name)."""
        error = _office()
        if error:
            return error
        limit, offset, error = parse_pagination(kwargs)
        if error:
            return error
        env = request.env(su=True)
        domain = Domain.TRUE
        if state in (None, ''):
            domain &= Domain('state', 'in', ['processing', 'needs_review'])
        elif state != 'all':
            if state not in dict(STATES):
                return api_error('state must be all or one of %s.' % ', '.join(dict(STATES)), status=400,
                                 code='invalid_state')
            domain &= Domain('state', '=', state)
        if doc_type:
            if doc_type not in dict(STUDENT_DOCUMENT_TYPES):
                return api_error('Unknown doc_type.', status=400, code='invalid_doc_type')
            domain &= Domain('doc_type', '=', doc_type)
        for value, model, field, key in ((class_id, 'op.course', 'course_id', 'class_id'),
                                         (section_id, 'op.batch', 'batch_id', 'section_id')):
            record, error = resolve_record(env, model, value, key)
            if error:
                return error
            if record:
                domain &= Domain('student_id.course_detail_ids', 'any', [
                    (field, '=', record.id), ('state', '=', 'running')])
        student, error = resolve_record(env, 'op.student', student_id, 'student_id')
        if error:
            return error
        if student:
            domain &= Domain('student_id', '=', student.id)
        if search:
            domain &= Domain('name', 'ilike', search) | Domain('student_id.name', 'ilike', search)
        documents = env['bxi.student.document'].search(domain, order='uploaded_at, id')
        documents = documents.sorted(lambda d: QUEUE_ORDER.get(d.state, 9))
        totals = env['bxi.student.document']._read_group([], ['state'], ['__count'])
        counts = {key: 0 for key, _label in STATES}
        counts.update({key: count for key, count in totals})
        return api_response({
            'summary': dict(counts, waiting=counts['processing'] + counts['needs_review']),
            'documents': [_admin_row(d) for d in documents[offset:offset + limit]],
            'states': [_option(STATES, key) for key, _label in STATES],
            'doc_types': [_option(STUDENT_DOCUMENT_TYPES, key) for key, _label in STUDENT_DOCUMENT_TYPES],
        }, meta={'total': len(documents), 'limit': limit, 'offset': offset})

    @http.route(BASE + '/<int:document_id>', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def details(self, document_id, **kwargs):
        """One document with its checks, what the school knows of the
        student, and view_url / download_url for the file."""
        document, error = _find(document_id)
        if error:
            return error
        data = _detail(document)
        data.update({k: v for k, v in _admin_row(document).items()
                     if k in ('student', 'class', 'section', 'review_note', 'reviewed_by', 'warnings', 'actions')})
        return api_response(data)

    def _decide(self, document_id, action, note_required=False):
        document, error = _find(document_id)
        if error:
            return error
        note = json_body().get('note') or ''
        if not isinstance(note, str):
            return api_error('note must be text.', status=400, code='invalid_note')
        note = note.strip()
        if note_required and not note:
            return api_error('Write a note to the family: what is wrong with the document?', status=400,
                             code='note_required')
        if len(note) > MAX_NOTE:
            return api_error('note is at most %d characters.' % MAX_NOTE, status=400, code='invalid_note')
        if not _actions(document)['can_' + action]:
            return api_error('This document is already %s.' % dict(STATES)[document.state].lower(), status=400,
                             code='invalid_state')
        # A row lock: the family may be replacing the file at this moment.
        request.env.cr.execute('SELECT 1 FROM bxi_student_document WHERE id = %s FOR UPDATE', [document.id])
        document = document.with_user(request.env.user).sudo()

        def apply():
            if note:
                document.review_note = note
            {'verify': document.action_verify, 'ask_better': document.action_ask_better,
             'reject': document.action_reject, 'reopen': document.action_reopen}[action]()
        _result, error = atomic(apply)
        if error:
            return error
        document.invalidate_recordset()
        return api_response(_admin_row(document))

    @http.route(BASE + '/<int:document_id>/verify', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def verify(self, document_id, **kwargs):
        """{"note"?}: the document is genuine and readable."""
        return self._decide(document_id, 'verify')

    @http.route(BASE + '/<int:document_id>/ask-better', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def ask_better(self, document_id, **kwargs):
        """{"note"} (required): what the family should upload instead."""
        return self._decide(document_id, 'ask_better', note_required=True)

    @http.route(BASE + '/<int:document_id>/reject', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def reject(self, document_id, **kwargs):
        """{"note"} (required): why the school does not accept it."""
        return self._decide(document_id, 'reject', note_required=True)

    @http.route(BASE + '/<int:document_id>/reopen', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def reopen(self, document_id, **kwargs):
        """Back to "processing", to decide again."""
        return self._decide(document_id, 'reopen')
