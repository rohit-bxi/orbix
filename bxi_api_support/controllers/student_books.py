# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""A student's class books and their files: which books a student may
see, one book's details with links to its PDFs, the route those links
open, and staff uploading PDFs to a Smart Book.

A file link carries its own proof (who asked, for which student, until
when, signed), so a PDF viewer opens it without a login header. The
student's and the caller's access is checked again when it is opened."""
import time
from datetime import datetime, timezone

from odoo import fields, http
from odoo.http import request
from odoo.tools.mimetypes import guess_mimetype
from odoo.tools.misc import consteq, hmac

from odoo.addons.bxi_api.controllers.auth import api_error, api_response, parse_request, require_auth

from .academic import _is_coordinator_or_manager, _smart_book_dict
from .common import (
    STUDENT_STAFF_GROUPS, atomic, can_view_student, date_str, get_app_student, ref, running_enrollment, school_context,
)
from .library import _is_library_staff

LINK_TTL = 60 * 60
LINK_SCOPE = 'bxi_api_support.book_file'
PDF = 'application/pdf'
# Shown in the browser / viewer; any other type is always a download.
INLINE_MIMETYPES = (PDF, 'image/png', 'image/jpeg', 'image/gif', 'image/webp')
# Textbooks are larger than the 10 MB other uploads allow.
MAX_BOOK_BYTES = 50 * 1024 * 1024


# -- which books ------------------------------------------------------------------


def student_books_domain(student):
    """The books of the student's class: Smart Books of an approved
    curriculum, and class books that belong to no curriculum."""
    course = running_enrollment(student).course_id
    return [('course_ids', 'in', course.ids or [0]),
            '|', ('curriculum_id', '=', False), ('curriculum_id.approval_status', '=', 'approved')]


def can_read_book(env, media):
    """Whether the caller may open the files of `media`. A book without a
    curriculum is an ordinary library book: any signed-in user. A Smart
    Book: office, library and academic staff, the teachers of its classes,
    and the families it is meant for."""
    if not media.curriculum_id:
        return True
    user = env.user
    if _is_library_staff(user) or any(user.has_group(group) for group in STUDENT_STAFF_GROUPS):
        return True
    context = school_context(env)
    if context['faculty']:
        mapped = env['bxi.subject.mapping'].sudo().search([('teacher_id', '=', context['faculty'].id)]).class_id
        if media.course_ids & (context['teaching_courses'] | mapped):
            return True
    Media = env['op.media'].sudo()
    return any(Media.search_count(student_books_domain(student) + [('id', '=', media.id)], limit=1)
               for student in context['students'])


# -- files and links --------------------------------------------------------------


def is_pdf(attachment):
    return attachment.mimetype == PDF or (attachment.name or '').lower().endswith('.pdf')


def book_files(media):
    """The book's attachments (sudo), PDFs first."""
    return media.sudo().attachment_ids.sorted(lambda a: (not is_pdf(a), a.id))


def pdf_count(media):
    return len([a for a in media.sudo().attachment_ids if is_pdf(a)])


def _sign(env, uid, student_id, media_id, attachment_id, expires):
    return hmac(env(su=True), LINK_SCOPE, (uid, student_id, media_id, attachment_id, expires))


def _file_dict(media, attachment, student):
    if attachment.type == 'url':
        # A link staff attached: it is opened where it lives.
        return {'id': attachment.id, 'name': attachment.name, 'kind': 'link', 'mimetype': None, 'size': None,
                'view_url': attachment.url, 'download_url': attachment.url, 'expires_at': None}
    uid, expires = request.env.uid, int(time.time()) + LINK_TTL
    token = '%s.%s.%s.%s' % (uid, student.id, expires,
                             _sign(request.env, uid, student.id, media.id, attachment.id, expires))
    url = '%sapi/v1/student/books/%s/files/%s?token=%s' % (
        request.httprequest.url_root, media.id, attachment.id, token)
    return {
        'id': attachment.id,
        'name': attachment.name,
        'kind': 'pdf' if is_pdf(attachment) else 'file',
        'mimetype': attachment.mimetype or None,
        'size': attachment.file_size,
        'view_url': url,
        'download_url': url + '&download=1',
        'expires_at': date_str(datetime.fromtimestamp(expires, timezone.utc).replace(tzinfo=None)),
    }


def progress_dict(progress):
    return {
        'percent': round(progress.percent, 1), 'current_page': progress.current_page or None,
        'total_pages': progress.total_pages or None, 'chapter': progress.chapter or None,
        'last_read': date_str(progress.last_read), 'completed': progress.completed,
    } if progress else None


def book_row(media, progress=None):
    """One book of the student's list (and the top of its details)."""
    return {
        'id': media.id,
        'title': media.name,
        'subjects': [ref(s) for s in media.subject_ids],
        'classes': [ref(c) for c in media.course_ids],
        'curriculum': ref(media.curriculum_id),
        'authors': [a.name for a in media.author_ids],
        'description': media.description or None,
        'language': media.language or None,
        'pages': media.number_of_pages or None,
        'has_file': bool(media.sudo().attachment_ids),
        'pdf_count': pdf_count(media),
        'details_url': '/api/v1/student/books/%s' % media.id,
        'progress': progress_dict(progress),
    }


class BxiApiSupportStudentBooksController(http.Controller):

    @http.route('/api/v1/student/books/<int:book_id>', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def book_details(self, book_id, student_id=None, **kwargs):
        """One of the student's class books with its files. Each file has a
        `view_url` (opens in a PDF viewer) and a `download_url`; both work
        without a login header until `expires_at` (1 hour) - ask again for
        fresh links. 404 for a book that is not the student's."""
        env = request.env
        student, error = get_app_student(env, student_id)
        if error:
            return error
        media = env['op.media'].sudo().search(student_books_domain(student) + [('id', '=', book_id)], limit=1)
        if not media:
            return api_error('Book not found.', status=404, code='not_found')
        progress = env['bxi.reading.progress'].sudo().search(
            [('student_id', '=', student.id), ('media_id', '=', media.id)], limit=1)
        return api_response(dict(
            book_row(media, progress),
            student={'id': student.id, 'name': student.name},
            publishers=[p.name for p in media.publisher_ids],
            edition=media.edition or None,
            publish_year=media.publish_year or None,
            files=[_file_dict(media, attachment, student) for attachment in book_files(media)],
        ))

    @http.route('/api/v1/student/books/<int:book_id>/files/<int:file_id>', type='http', auth='public',
                methods=['GET'], csrf=False)
    def book_file(self, book_id, file_id, token=None, download=None, **kwargs):
        """The file behind a link from the book details (no login header).
        Sent in parts when the viewer asks (Range). 403 link_expired after
        an hour, 403 invalid_link when the link was changed, 404 once the
        caller, the student or the file no longer has access."""
        invalid = api_error('This link is not valid.', status=403, code='invalid_link')
        try:
            uid, student_id, expires, signature = (token or '').split('.')
            uid, student_id, expires = int(uid), int(student_id), int(expires)
        except ValueError:
            return invalid
        if not consteq(signature, _sign(request.env, uid, student_id, book_id, file_id, expires)):
            return invalid
        if expires < time.time():
            return api_error('This link has expired: open the book again.', status=403, code='link_expired')
        gone = api_error('Book not found.', status=404, code='not_found')
        user = request.env['res.users'].sudo().browse(uid).exists()
        student = request.env['op.student'].sudo().browse(student_id).exists()
        if not user.active or not student:
            return gone
        env = request.env(user=uid, su=False)
        media = env['op.media'].sudo().search(student_books_domain(student) + [('id', '=', book_id)], limit=1)
        attachment = media.attachment_ids.filtered(lambda a: a.id == file_id and a.type == 'binary')
        if not attachment or not can_view_student(env, student):
            return gone
        inline = attachment.mimetype in INLINE_MIMETYPES and download not in ('1', 'true', 'True')
        stream = request.env['ir.binary'].sudo()._get_stream_from(attachment)
        response = stream.get_response(as_attachment=not inline)
        # A personal link: not to be kept by shared caches.
        response.headers['Cache-Control'] = 'private, max-age=0'
        return response

    @http.route('/api/v1/academic/smart-books/<int:book_id>/files', type='http', auth='public', methods=['POST'],
                csrf=False)
    @require_auth
    def upload_files(self, book_id, **kwargs):
        """Add PDFs to a Smart Book (academic coordinators and managers):
        multipart/form-data with one or more files, or JSON {"attachments":
        [{"name", "data" (base64)}]}. PDF only, 50 MB each. 409
        smart_book_locked while the book is locked."""
        env = request.env
        if not _is_coordinator_or_manager(env.user):
            return api_error('Not authorized to manage smart books.', status=403, code='forbidden')
        book = env['op.media'].sudo().browse(book_id).exists()
        if not book or not book.curriculum_id:
            return api_error('Smart book not found.', status=404, code='not_found')
        if book.bxi_locked:
            return api_error('This smart book is locked: unlock it first.', status=409, code='smart_book_locked')
        _payload, files, error = parse_request(max_bytes=MAX_BOOK_BYTES)
        if error:
            return error
        if not files:
            return api_error('Send at least one PDF.', status=400, code='missing_files')
        for file in files:
            if not file['content']:
                return api_error('%s is empty.' % file['name'], status=400, code='empty_file')
            if guess_mimetype(file['content']) != PDF:
                return api_error('%s is not a PDF.' % file['name'], status=400, code='invalid_file_type')

        def add():
            attachments = env['ir.attachment'].sudo().create([{
                'name': file['name'] if file['name'].lower().endswith('.pdf') else file['name'] + '.pdf',
                'raw': file['content'], 'mimetype': PDF, 'res_model': 'op.media', 'res_id': book.id,
            } for file in files])
            book.write({'attachment_ids': [(4, attachment.id) for attachment in attachments]})
            return attachments

        added, error = atomic(add)
        if error:
            return error
        return api_response(dict(
            _smart_book_dict(book),
            pdf_count=pdf_count(book),
            added=added.ids,
            files=[{'id': a.id, 'name': a.name, 'mimetype': a.mimetype or None, 'size': a.file_size,
                    'uploaded_at': fields.Datetime.to_string(a.create_date)} for a in book_files(book)],
        ), status=201)
