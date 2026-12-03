# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""The student app's Upload Document and Document Details screens.

Private papers: only the student, their parents and the office see them.
Only the family uploads here. The automatic checks sort a file (clear,
readable, the student's name on it); the office alone verifies it, in Odoo."""
import base64
import hashlib

import psycopg2

from odoo import _, http
from odoo.exceptions import UserError
from odoo.http import request
from odoo.tools import mute_logger, plaintext2html

from odoo.addons.bxi_api.controllers.auth import (
    api_error, api_file_response, api_response, model_error, parse_int, parse_request, rate_limit, require_auth,
)
from odoo.addons.bxi_people_management.models.document_checks import ALLOWED_MIMETYPES
from odoo.addons.bxi_people_management.models.student_document import STATES, STUDENT_DOCUMENT_TYPES
from odoo.addons.bxi_teacher_support.controllers.main import ROLE_TAG_XMLIDS, _resolve_role

from .common import date_str, get_app_student, json_body, parse_pagination, ref, running_enrollment, school_context
from .file_links import open_link, send_stream, signed_link
from .people_account import _checked_file

BASE = '/api/v1/student/documents'
LINK_SCOPE = 'bxi_api_support.student_document'
OFFICE_GROUPS = ('openeducat_core.group_op_back_office_admin', 'base.group_system')
MAX_BYTES = 10 * 1024 * 1024
MAX_FILES = 5
MAX_DOCUMENTS = 50
MAX_SHARE_DAYS = 30
MAX_ISSUE = 2000
FORMATS = {
    'application/pdf': 'PDF', 'image/jpeg': 'JPG', 'image/png': 'PNG',
    'application/vnd.openxmlformats-officedocument.wordprocessingml.document': 'DOCX',
}
CHECK_RESULTS = {'pass': 'Passed', 'warn': 'Needs a look', 'skip': 'Not checked'}


# -- access -----------------------------------------------------------------------


def can_see_documents(env, student):
    return student in school_context(env)['students'] or any(env.user.has_group(g) for g in OFFICE_GROUPS)


def _document(document_id, own=False, open_=False):
    """(document, None) or (None, error). Another family's: 404. `own`:
    the family only; `open_`: not verified yet."""
    document = request.env['bxi.student.document'].sudo().browse(document_id).exists()
    if not document or not can_see_documents(request.env, document.student_id):
        return None, api_error('Document not found.', status=404, code='not_found')
    if own and document.student_id not in school_context(request.env)['students']:
        return None, api_error('Only the student or a parent can do this.', status=403, code='forbidden')
    if open_:
        # The office may be verifying it this very moment.
        request.env.cr.execute('SELECT 1 FROM bxi_student_document WHERE id = %s FOR UPDATE', [document.id])
        document.invalidate_recordset(['state'])
        if document.state == 'verified':
            return None, api_error('This document is verified and cannot be changed.', status=400,
                                   code='already_verified')
    return document, None


# -- response shapes --------------------------------------------------------------


def _option(selection, key):
    return {'key': key, 'label': dict(selection)[key]}


def _links(document):
    return signed_link(LINK_SCOPE, '%s/%s/file' % (BASE[1:], document.id), document.student_id, 'file', document.id)


def _message(document):
    """What the family is told on the card."""
    if document.state == 'verified':
        return _('The school checked this document.')
    if document.review_note and document.state in ('needs_review', 'rejected'):
        return document.review_note
    if document.state == 'needs_review':
        return document.check_ids.filtered(lambda c: c.result == 'warn')[:1].detail
    if document.state == 'rejected':
        return _('The school did not accept this document.')
    return _('Waiting for the school to check it.')


def _process(document):
    """The Verification Process steps."""
    state = document.state
    final = {'verified': ('done', _('Verified')), 'rejected': ('failed', _('Not accepted')),
             'needs_review': ('current', _('A person has to look at it'))}.get(
        state, ('current', _('Waiting for the school')))
    rows = [
        ('upload', _('Document Upload'), 'done', _('File received')),
        ('type', _('Document Type'), 'done', dict(STUDENT_DOCUMENT_TYPES)[document.doc_type]),
        ('checks', _('Automatic Checks'), 'done',
         _('Something needs a look') if document.check_ids.filtered(lambda c: c.result == 'warn') else _('No problem found')),
        ('text', _('Text Check'), 'done' if document.text_found else 'skipped',
         _('Text read') if document.text_found else _('The text cannot be read by the system')),
        ('final', _('Final Verification'), final[0], final[1]),
    ]
    return [{'step': index, 'key': key, 'name': name, 'status': status, 'detail': detail}
            for index, (key, name, status, detail) in enumerate(rows, 1)]


def _card(document):
    return dict({
        'id': document.id,
        'name': document.name,
        'doc_type': _option(STUDENT_DOCUMENT_TYPES, document.doc_type),
        'format': FORMATS.get(document.mimetype),
        'size': document.file_size,
        'pages': document.page_count or None,
        'status': _option(STATES, document.state),
        'message': _message(document),
        'uploaded_at': date_str(document.uploaded_at),
        'uploaded_by': document.uploaded_by.name or None,
        'verified_at': date_str(document.reviewed_at) if document.state == 'verified' else None,
        'can_replace': document.state != 'verified',
        'can_delete': document.state != 'verified',
        'process': _process(document),
    }, **_links(document))


def _detail(document):
    student = document.student_id
    enrollment = running_enrollment(student)
    verified = document.state == 'verified'
    data = _card(document)
    data.update({
        'tags': [tag for tag in (
            _('Verified') if verified else None,
            dict(STUDENT_DOCUMENT_TYPES)[document.doc_type],
            _('Type found automatically') if document.type_detected else None) if tag],
        # From the school's records, not read from the file.
        'student_information': {
            'name': student.name, 'student_number': student.gr_no or None, 'birth_date': date_str(student.birth_date),
            'class': ref(enrollment.course_id), 'section': ref(enrollment.batch_id),
        },
        'found_in_document': {'text_readable': document.text_found, 'name': document.name_found,
                              'birth_date': document.birth_date_found},
        'checks': [{'code': c.code, 'name': c.name, 'result': {'key': c.result, 'label': CHECK_RESULTS[c.result]},
                    'detail': c.detail or None} for c in document.check_ids],
        'reviewed_at': date_str(document.reviewed_at),
        'can_share': verified and student in school_context(request.env)['students'],
        'certificate_url': '%s/%s/certificate' % (BASE, document.id) if verified else None,
        'help': {'contact_url': '/api/v1/support/contact', 'faq_url': '/api/v1/support/faqs'},
    })
    return data


def _doc_type(value):
    """(key or None, error)"""
    if not value:
        return None, None
    if value not in dict(STUDENT_DOCUMENT_TYPES):
        return None, api_error('doc_type must be one of %s.' % ', '.join(dict(STUDENT_DOCUMENT_TYPES)), status=400,
                               code='invalid_doc_type')
    return value, None


def _read_files(files):
    """(checked files, error): the type is read from the content, never
    from the name."""
    if not files:
        return None, api_error('Send at least one file.', status=400, code='missing_files')
    checked = []
    for index, file in enumerate(files):
        file, error = _checked_file(file, 'document', index, word=True)
        if error:
            return None, error
        if file['mimetype'] not in ALLOWED_MIMETYPES:
            return None, api_error('Send a PDF, JPG, PNG or DOCX file.', status=400, code='invalid_file_type')
        checked.append(file)
    return checked, None


DUPLICATE = ('This file was already uploaded.', 409, 'duplicate_document')


def _save(func):
    """(result, error): a file the student already has is a 409."""
    try:
        with mute_logger('odoo.sql_db'), request.env.cr.savepoint():
            return func(), None
    except psycopg2.errors.UniqueViolation:
        return None, api_error(DUPLICATE[0], status=DUPLICATE[1], code=DUPLICATE[2])
    except UserError as exc:
        return None, model_error(exc)


class BxiApiSupportStudentDocumentsController(http.Controller):

    @http.route(BASE, type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def documents(self, student_id=None, status=None, doc_type=None, **kwargs):
        """The Upload Document screen: totals and the uploads, newest
        first. Filters: `status`, `doc_type`."""
        student, error = get_app_student(request.env, student_id, allow=can_see_documents)
        if error:
            return error
        limit, offset, error = parse_pagination(kwargs)
        if error:
            return error
        if status and status not in dict(STATES):
            return api_error('status must be one of %s.' % ', '.join(dict(STATES)), status=400, code='invalid_status')
        doc_type, error = _doc_type(doc_type)
        if error:
            return error
        everything = request.env['bxi.student.document'].sudo().search([('student_id', '=', student.id)])
        rows = everything.filtered(lambda d: (not status or d.state == status)
                                   and (not doc_type or d.doc_type == doc_type))
        return api_response({
            'student': {'id': student.id, 'name': student.name},
            'summary': dict({'total': len(everything)}, **{
                key: len(everything.filtered(lambda d, k=key: d.state == k)) for key, _label in STATES}),
            'documents': [_card(d) for d in rows[offset:offset + limit]],
            'can_upload': student in school_context(request.env)['students'] and len(everything) < MAX_DOCUMENTS,
            'limits': {'max_size_mb': MAX_BYTES // (1024 * 1024), 'max_files': MAX_FILES,
                       'max_documents': MAX_DOCUMENTS, 'formats': list(FORMATS.values())},
            'doc_types': [_option(STUDENT_DOCUMENT_TYPES, key) for key, _label in STUDENT_DOCUMENT_TYPES],
            'help': {'contact_url': '/api/v1/support/contact', 'faq_url': '/api/v1/support/faqs'},
        }, meta={'total': len(rows), 'limit': limit, 'offset': offset})

    @http.route(BASE, type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def upload(self, **kwargs):
        """Upload files (family): multipart/form-data, or JSON
        {"attachments": [{"name", "data" (base64)}]}, with "student_id" (a
        parent of several children) and "doc_type" (left out: found from
        the file when possible). PDF, JPG, PNG or DOCX, 10 MB each, at most
        5 at a time. 409 duplicate_document for a file sent before."""
        payload, files, error = parse_request(max_bytes=MAX_BYTES)
        if error:
            return error
        student, error = get_app_student(request.env, payload.get('student_id') or None, allow=can_see_documents)
        if error:
            return error
        if student not in school_context(request.env)['students']:
            return api_error('Only the student or a parent can upload.', status=403, code='forbidden')
        doc_type, error = _doc_type(payload.get('doc_type'))
        if error:
            return error
        if len(files) > MAX_FILES:
            return api_error('At most %s files at a time.' % MAX_FILES, status=400, code='too_many_files')
        checked, error = _read_files(files)
        if error:
            return error
        Document = request.env['bxi.student.document'].sudo()
        if Document.search_count([('student_id', '=', student.id)]) + len(checked) > MAX_DOCUMENTS:
            return api_error('At most %s documents for one student.' % MAX_DOCUMENTS, status=400,
                             code='too_many_documents')

        def add():
            return Document.create([dict({
                'student_id': student.id, 'name': file['name'], 'file': base64.b64encode(file['content']),
                'uploaded_by': request.env.user.id, 'company_id': request.env.company.id,
            }, **({'doc_type': doc_type} if doc_type else {})) for file in checked])

        documents, error = _save(add)
        if error:
            return error
        return api_response({'documents': [_card(d) for d in documents]}, status=201)

    @http.route(BASE + '/<int:document_id>', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def details(self, document_id, **kwargs):
        """The Document Details screen."""
        document, error = _document(document_id)
        if error:
            return error
        return api_response(_detail(document))

    @http.route(BASE + '/<int:document_id>/file', type='http', auth='public', methods=['GET'], csrf=False)
    def open_file(self, document_id, token=None, download=None, **kwargs):
        """The file behind a view_url / download_url (no login header):
        403 invalid_link or link_expired, 404 once access is gone."""
        gone = api_error('File not found.', status=404, code='not_found')
        student, error = open_link(LINK_SCOPE, token, 'file', document_id, gone, allow=can_see_documents)
        if error:
            return error
        document = request.env['bxi.student.document'].sudo().search([
            ('id', '=', document_id), ('student_id', '=', student.id)], limit=1)
        return self._send(document, download) if document else gone

    def _send(self, document, download):
        stream = request.env['ir.binary'].sudo()._get_stream_from(document, 'file', filename=document.name)
        return send_stream(stream, download)

    @http.route(BASE + '/<int:document_id>/replace', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def replace(self, document_id, **kwargs):
        """"Upload Better Quality": one file, as in the upload. The old
        file is gone and the checks run again. Not once verified."""
        document, error = _document(document_id, own=True, open_=True)
        if error:
            return error
        _payload, files, error = parse_request(max_bytes=MAX_BYTES)
        if error:
            return error
        if len(files) > 1:
            return api_error('Send one file.', status=400, code='too_many_files')
        checked, error = _read_files(files)
        if error:
            return error
        file = checked[0]
        if hashlib.sha256(file['content']).hexdigest() == document.checksum:
            return api_error(DUPLICATE[0], status=DUPLICATE[1], code=DUPLICATE[2])
        _done, error = _save(lambda: document.write({
            'file': base64.b64encode(file['content']), 'name': file['name']}))
        if error:
            return error
        return api_response(_detail(document))

    @http.route(BASE + '/<int:document_id>/delete', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def delete(self, document_id, **kwargs):
        """Remove a document that is not verified (family)."""
        document, error = _document(document_id, own=True, open_=True)
        if error:
            return error
        document.unlink()
        return api_response({'id': document_id, 'deleted': True})

    # -- Document Details actions -------------------------------------------------

    @http.route(BASE + '/<int:document_id>/share', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def share(self, document_id, **kwargs):
        """"Share Document" (family, verified only): {"days"? (1-30,
        default 7)} gives a link anyone can open until then; {"revoke":
        true} closes every link of the document."""
        document, error = _document(document_id, own=True)
        if error:
            return error
        payload = json_body()
        if not isinstance(payload, dict):
            return api_error('Send a JSON object.', status=400, code='invalid_payload')
        if payload.get('revoke') is True:
            count = len(document.share_ids)
            document.share_ids.unlink()
            return api_response({'revoked': count})
        if document.state != 'verified':
            return api_error('Only a verified document can be shared.', status=400, code='not_verified')
        days, error = parse_int(payload.get('days') or 7, 'days')
        if error:
            return error
        if not 1 <= days <= MAX_SHARE_DAYS:
            return api_error('days must be between 1 and %s.' % MAX_SHARE_DAYS, status=400, code='invalid_days')
        token, share = document._share(days)
        return api_response({
            'url': '%s%s/shared/%s' % (request.httprequest.url_root, BASE[1:], token),
            'expires_at': date_str(share.expires_at),
        }, status=201)

    @http.route(BASE + '/shared/<string:token>', type='http', auth='public', methods=['GET'], csrf=False)
    @rate_limit('student_document_shared', limit=30)
    def shared(self, token, download=None, **kwargs):
        """The file behind a share link, without a login."""
        document = request.env['bxi.student.document'].sudo()._from_share(token)
        if not document:
            return api_error('This link is not valid or has expired.', status=404, code='not_found')
        response = self._send(document, download)
        response.headers['X-Robots-Tag'] = 'noindex'
        response.headers['Referrer-Policy'] = 'no-referrer'
        return response

    @http.route(BASE + '/<int:document_id>/certificate', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def certificate(self, document_id, **kwargs):
        """"Generate Certificate": a letter (PDF) saying that the school
        checked this document. Verified documents only."""
        document, error = _document(document_id)
        if error:
            return error
        if document.state != 'verified':
            return api_error('This document is not verified.', status=404, code='not_verified')
        pdf, _type = request.env['ir.actions.report'].sudo()._render_qweb_pdf(
            'bxi_people_management.action_report_student_document', document.ids)
        return api_file_response(pdf, 'Verification - %s.pdf' % document.id)

    @http.route(BASE + '/<int:document_id>/report-issue', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    @rate_limit('student_document_issue', limit=10)
    def report_issue(self, document_id, **kwargs):
        """"Report Issue" (family): {"message"} opens a support ticket."""
        document, error = _document(document_id, own=True)
        if error:
            return error
        payload = json_body()
        message = payload.get('message') if isinstance(payload, dict) else None
        if not isinstance(message, str) or not message.strip():
            return api_error('message is required.', status=400, code='missing_message')
        if len(message) > MAX_ISSUE:
            return api_error('The message is limited to %s characters.' % MAX_ISSUE, status=400,
                             code='message_too_long')
        env = request.env
        role, partner = _resolve_role(env, env.user)
        team = env.ref('bxi_teacher_support.helpdesk_team_teacher_support', raise_if_not_found=False)
        tag = env.ref(ROLE_TAG_XMLIDS[role], raise_if_not_found=False) if role else None
        ticket = env['helpdesk.ticket'].sudo().create({
            'name': _('Document issue: %s', document.name),
            'description': plaintext2html('%s\n\n%s (#%s), %s' % (
                message.strip(), document.name, document.id, document.student_id.name)),
            'partner_id': partner.id,
            'team_id': team.id if team else False,
            'tag_ids': [(6, 0, tag.ids)] if tag else False,
        })
        return api_response({'ticket': {'id': ticket.id, 'name': ticket.name, 'stage': ticket.stage_id.display_name},
                             'ticket_url': '/api/v1/support/tickets/%s' % ticket.id}, status=201)
