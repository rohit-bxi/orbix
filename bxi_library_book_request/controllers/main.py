# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""Request Book Access: the form's choices, sending a request, its
timeline and the access it grants, and the librarian's review."""
from odoo import fields, http
from odoo.exceptions import UserError
from odoo.http import request

from odoo.addons.bxi_api.controllers.auth import api_error, api_response, json_body, parse_int, require_auth

from ..models.book_request import ACCESS_DAYS, DEFAULT_ACCESS_DAYS, FORMATS, PURPOSES


LIBRARIAN_GROUP = 'bxi_library_book_request.group_book_request_librarian'
PROCESSING_TIME_PARAM = 'bxi_library_book_request.processing_time'
DEFAULT_PROCESSING_TIME = '12-24 hours'
DURATION_NOTES = {15: 'Short term', 30: 'Standard', 90: 'Full term'}
MAX_NOTES = 2000
MAX_LIMIT = 100
IMPORTANT_INFO = (
    'Requests are reviewed within the expected processing time.',
    'You will get a notification when your request is approved or declined.',
    'Books can be read in the app until the access ends.',
    'Access is for your own study or teaching only; do not share or copy the book.',
)
TERMS = ('I agree to the digital library terms and conditions, and understand that misuse of library '
         'resources may result in access suspension.')


def _book_formats(media):
    """The digital formats a book's files come in: pdf, epub (sorted)."""
    found = set()
    for attachment in media.sudo().attachment_ids:
        name = (attachment.name or '').lower()
        if attachment.mimetype == 'application/pdf' or name.endswith('.pdf'):
            found.add('pdf')
        elif attachment.mimetype == 'application/epub+zip' or name.endswith('.epub'):
            found.add('epub')
    return sorted(found)


def _ref(record):
    return {'id': record.id, 'name': record.display_name} if record else None


def _is_librarian(user):
    return user.has_group(LIBRARIAN_GROUP)


def _processing_time(env):
    return env['ir.config_parameter'].sudo().get_param(PROCESSING_TIME_PARAM) or DEFAULT_PROCESSING_TIME


def _iso(value):
    return value.isoformat() if value else None


def _timeline(r):
    """Submit Request -> Under Review -> Approval Notification -> Access
    Granted; each step done, current, upcoming or skipped."""
    reviewed = r.status in ('approved', 'rejected')
    steps = [
        {'key': 'submitted', 'label': 'Request Submitted', 'state': 'done', 'at': _iso(r.create_date)},
        {'key': 'under_review', 'label': 'Under Review', 'state': 'done' if reviewed else 'current',
         'at': _iso(r.reviewed_at) if reviewed else None},
    ]
    if r.status == 'rejected':
        steps.append({'key': 'rejected', 'label': 'Request Declined', 'state': 'done', 'at': _iso(r.reviewed_at)})
        steps.append({'key': 'access_granted', 'label': 'Access Granted', 'state': 'skipped', 'at': None})
        return steps
    steps.append({'key': 'approved', 'label': 'Approval Notification',
                  'state': 'done' if reviewed else 'upcoming', 'at': _iso(r.reviewed_at)})
    steps.append({'key': 'access_granted', 'label': 'Access Granted',
                  'state': 'done' if r.access_start else 'upcoming', 'at': _iso(r.access_start)})
    if r.access_end and not r._bxi_access_active():
        steps.append({'key': 'access_ended', 'label': 'Access Ended', 'state': 'done', 'at': _iso(r.access_end)})
    return steps


def _access(r):
    active = r._bxi_access_active()
    days_left = None
    if active:
        days_left = max((r.access_end.date() - fields.Date.context_today(r)).days, 0)
    return {
        'active': active,
        'start': _iso(r.access_start),
        'end': _iso(r.access_end),
        'days_left': days_left,
        'file_url': '/api/v1/library/catalog/%s/file' % r.media_id.id
        if active and r.media_id.sudo().attachment_ids else None,
    }


def _summary(r):
    purposes = dict(PURPOSES)
    return {
        'id': r.id,
        'name': r.name,
        'number': r.name,
        'media': r.media_id.display_name,
        'book': {'id': r.media_id.id, 'name': r.media_id.name,
                 'authors': r.media_id.author_ids.mapped('name')},
        'status': r.status,
        'status_label': dict(r._fields['status'].selection).get(r.status),
        'book_format': r.book_format or None,
        'access_days': r.access_days or None,
        'purpose': {'key': r.purpose, 'label': purposes[r.purpose]} if r.purpose else None,
        'reason': r.reason or None,
        'review_notes': r.review_notes or None,
        'access_end': _iso(r.access_end),
        'create_date': r.create_date.isoformat(),
    }


def _detail(r):
    return dict(
        _summary(r),
        media={'id': r.media_id.id, 'name': r.media_id.display_name},
        notes=r.notes or None,
        terms_accepted=r.terms_accepted,
        course=_ref(r.course_id),
        subject=_ref(r.subject_id),
        requested_by={'id': r.requester_user_id.id, 'name': r.requester_user_id.name},
        teacher={'id': r.teacher_id.id, 'name': r.teacher_id.name} if r.teacher_id else None,
        student=_ref(r.student_id),
        reviewed_by={'id': r.reviewed_by.id, 'name': r.reviewed_by.name} if r.reviewed_by else None,
        reviewed_at=_iso(r.reviewed_at),
        access=_access(r),
        timeline=_timeline(r),
        processing_time=_processing_time(r.env),
    )


def _requester(env, user):
    """Who is asking: (student, teacher) records of the login, sudo."""
    student = env['op.student'].sudo().search([('user_id', '=', user.id)], limit=1)
    teacher = env['op.faculty'].sudo().search([('user_id', '=', user.id)], limit=1)
    return student, teacher


def _student_class(student):
    line = student.course_detail_ids.filtered(lambda d: d.state == 'running')[:1] or student.course_detail_ids[:1]
    return line.course_id, line.batch_id


class BxiLibraryBookRequestController(http.Controller):

    @http.route('/api/v1/library/book-requests/options', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def options(self, **kwargs):
        """The Request Book Access form: formats, access durations, purposes,
        classes and subjects, the caller's own details to pre-fill, the
        important information, the terms and the expected processing
        time (setting bxi_library_book_request.processing_time)."""
        env = request.env
        user = env.user
        student, teacher = _requester(env, user)
        course, batch = _student_class(student) if student else (env['op.course'], env['op.batch'])
        if student:
            subjects = course.subject_ids
            person_id, id_label = student.gr_no or None, 'Student ID'
        else:
            subjects = teacher.faculty_subject_ids
            employee = teacher.emp_id if teacher else env['hr.employee']
            person_id = (employee.barcode or employee.identification_id or None) if employee else None
            id_label = 'Employee ID'
        return api_response({
            'formats': [{'key': key, 'label': label} for key, label in FORMATS],
            'default_format': 'pdf',
            'access_durations': [{'days': days, 'label': '%s Days' % days, 'note': DURATION_NOTES.get(days)}
                                 for days in ACCESS_DAYS],
            'default_access_days': DEFAULT_ACCESS_DAYS,
            'purposes': [{'key': key, 'label': label} for key, label in PURPOSES],
            'classes': [_ref(c) for c in env['op.course'].sudo().search([])],
            'subjects': [_ref(s) for s in env['op.subject'].sudo().search([])],
            'requester': {
                'name': (student or teacher).name if (student or teacher) else user.name,
                'id_label': id_label,
                'id': person_id,
                'email': user.email or None,
                'role': 'student' if student else 'teacher' if teacher else 'staff',
                'class': _ref(course),
                'section': _ref(batch),
                'subjects': [_ref(s) for s in subjects],
            },
            'important_info': list(IMPORTANT_INFO),
            'terms': TERMS,
            'processing_time': _processing_time(env),
        })

    @http.route('/api/v1/library/book-requests', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def list_requests(self, status=None, limit=None, **kwargs):
        """The caller's requests (a librarian: everyone's), newest first:
        ?status=pending|approved|rejected, ?limit= (My Recent Requests)."""
        user = request.env.user
        domain = [] if _is_librarian(user) else [('requester_user_id', '=', user.id)]
        statuses = dict(request.env['bxi.library.book.request']._fields['status'].selection)
        if status:
            if status not in statuses:
                return api_error('status must be one of: %s.' % ', '.join(statuses), status=400,
                                 code='invalid_status')
            domain.append(('status', '=', status))
        page_limit = None
        if limit not in (None, ''):
            page_limit, error = parse_int(limit, 'limit')
            if error:
                return error
            if page_limit < 1:
                return api_error('limit must be 1 or more.', status=400, code='invalid_limit')
            page_limit = min(page_limit, MAX_LIMIT)
        Request = request.env['bxi.library.book.request'].sudo()
        requests = Request.search(domain, order='create_date desc, id desc', limit=page_limit)
        return api_response({'requests': [_summary(r) for r in requests]},
                            meta={'total': Request.search_count(domain)})

    @http.route('/api/v1/library/book-requests', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def create_request(self, **kwargs):
        """{"media_id", "book_format": pdf|epub|both, "access_days": 15|30|90,
        "purpose", "course_id", "subject_id", "notes", "terms_accepted":
        true, "reason"?}. Only media_id is required; terms_accepted, when
        sent, must be true. One open request per book: a pending one, or an
        approved one whose access has not ended, answers 409."""
        env = request.env
        payload = json_body()
        media_id = payload.get('media_id')
        if not media_id:
            return api_error('media_id is required.', status=400, code='missing_media_id')
        media_id, error = parse_int(media_id, 'media_id')
        if error:
            return error
        media = env['op.media'].sudo().browse(media_id)
        if not media.exists():
            return api_error('Book/resource not found.', status=404, code='not_found')

        vals, error = self._form_values(env, payload)
        if error:
            return error
        formats = _book_formats(media)
        if not formats:
            return api_error('%s has no digital copy to read. Borrow the printed book from the library.' % media.name,
                             status=400, code='no_digital_copy')
        wanted = {'both': {'pdf', 'epub'}}.get(vals.get('book_format'), {vals.get('book_format')})
        if not wanted <= set(formats):
            return api_error('%s is available as %s only.' % (media.name, ' and '.join(f.upper() for f in formats)),
                             status=400, code='format_unavailable')
        user = env.user
        Request = env['bxi.library.book.request'].sudo()
        open_request = Request.search([
            ('requester_user_id', '=', user.id), ('media_id', '=', media.id), '|', ('status', '=', 'pending'),
            '&', ('status', '=', 'approved'), ('access_end', '>', fields.Datetime.now())], limit=1)
        if open_request:
            return api_error('You already have an open request for this book (%s).' % open_request.name,
                             status=409, code='duplicate_request')

        student, teacher = _requester(env, user)
        if student and not vals.get('course_id'):
            course, _batch = _student_class(student)
            vals['course_id'] = course.id or False
        book_request = Request.create(dict(vals, **{
            'requester_user_id': user.id,
            'teacher_id': teacher.id or False,
            'student_id': student.id or False,
            'media_id': media.id,
        }))
        return api_response(_detail(book_request))

    def _form_values(self, env, payload):
        vals = {}
        reason = payload.get('reason')
        if reason is not None and not isinstance(reason, str):
            return None, api_error('reason must be text.', status=400, code='invalid_reason')
        vals['reason'] = reason or False
        book_format = payload.get('book_format') or 'pdf'
        if book_format not in dict(FORMATS):
            return None, api_error('book_format must be one of: %s.' % ', '.join(dict(FORMATS)), status=400,
                                   code='invalid_book_format')
        vals['book_format'] = book_format
        access_days = payload.get('access_days', DEFAULT_ACCESS_DAYS)
        if isinstance(access_days, bool) or not isinstance(access_days, (int, str)) \
                or str(access_days).strip() not in {str(d) for d in ACCESS_DAYS}:
            return None, api_error('access_days must be one of: %s.' % ', '.join(map(str, ACCESS_DAYS)),
                                   status=400, code='invalid_access_days')
        vals['access_days'] = int(access_days)
        purpose = payload.get('purpose')
        if purpose not in (None, ''):
            if purpose not in dict(PURPOSES):
                return None, api_error('purpose must be one of: %s.' % ', '.join(dict(PURPOSES)), status=400,
                                       code='invalid_purpose')
            vals['purpose'] = purpose
        notes = payload.get('notes')
        if notes is not None and not isinstance(notes, str):
            return None, api_error('notes must be text.', status=400, code='invalid_notes')
        if notes and len(notes) > MAX_NOTES:
            return None, api_error('notes is too long (%s characters at most).' % MAX_NOTES, status=400,
                                   code='invalid_notes')
        vals['notes'] = (notes or '').strip() or False
        for key, model in (('course_id', 'op.course'), ('subject_id', 'op.subject')):
            value = payload.get(key)
            if value in (None, ''):
                continue
            value, error = parse_int(value, key)
            if error:
                return None, error
            if not env[model].sudo().browse(value).exists():
                return None, api_error('Unknown %s.' % key, status=400, code='invalid_%s' % key)
            vals[key] = value
        if 'terms_accepted' in payload:
            if payload['terms_accepted'] is not True:
                return None, api_error('Accept the terms and conditions to send the request.', status=400,
                                       code='terms_required')
            vals['terms_accepted'] = True
        return vals, None

    @http.route('/api/v1/library/book-requests/<int:request_id>', type='http', auth='public', methods=['GET'],
                csrf=False)
    @require_auth
    def get_request(self, request_id, **kwargs):
        """One request: librarians any, others their own. With the timeline,
        the access window (and the book's file while it lasts) and the
        expected processing time."""
        user = request.env.user
        book_request = request.env['bxi.library.book.request'].sudo().browse(request_id).exists()
        if not book_request or not (_is_librarian(user) or book_request.requester_user_id == user):
            return api_error('Request not found.', status=404, code='not_found')
        return api_response(_detail(book_request))

    @http.route('/api/v1/library/book-requests/<int:request_id>/approve', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def approve_request(self, request_id, **kwargs):
        return self._review(request_id, 'approve')

    @http.route('/api/v1/library/book-requests/<int:request_id>/reject', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def reject_request(self, request_id, **kwargs):
        return self._review(request_id, 'reject')

    def _review(self, request_id, action):
        user = request.env.user
        if not _is_librarian(user):
            return api_error('Not authorized to review book requests.', status=403, code='forbidden')

        book_request = request.env['bxi.library.book.request'].sudo().browse(int(request_id))
        if not book_request.exists():
            return api_error('Request not found.', status=404, code='not_found')

        notes = json_body().get('notes')
        if notes is not None and not isinstance(notes, str):
            return api_error('notes must be text.', status=400, code='invalid_notes')
        try:
            if action == 'approve':
                book_request.action_approve(notes=notes)
            else:
                book_request.action_reject(notes=notes)
        except UserError as exc:
            return api_error(str(exc), status=400, code='invalid_transition')
        return api_response(dict(_detail(book_request), id=book_request.id, status=book_request.status))
