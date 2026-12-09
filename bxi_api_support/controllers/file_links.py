# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""Links that open a file without a login header, for PDF viewers. A link
carries its own proof (who asked, for which student, until when, signed);
the route that opens it checks the caller's and student's access again."""
import time
from datetime import datetime, timezone

from odoo.http import request
from odoo.tools.misc import consteq, hmac

from odoo.addons.bxi_api.controllers.auth import api_error

from .common import can_view_student, date_str

LINK_TTL = 60 * 60
PDF = 'application/pdf'
# Shown in the browser / viewer; any other type is always a download.
INLINE_MIMETYPES = (PDF, 'image/png', 'image/jpeg', 'image/gif', 'image/webp')


def _sign(scope, *parts):
    return hmac(request.env(su=True), scope, parts)


def signed_link(scope, path, student, record_id, file_id):
    """{view_url, download_url, expires_at} of `path` (no leading slash)
    for the caller. `scope` tells one kind of link from another."""
    uid, expires = request.env.uid, int(time.time()) + LINK_TTL
    token = '%s.%s.%s.%s' % (uid, student.id, expires,
                             _sign(scope, uid, student.id, record_id, file_id, expires))
    url = '%s%s?token=%s' % (request.httprequest.url_root, path, token)
    return {
        'view_url': url,
        'download_url': url + '&download=1',
        'expires_at': date_str(datetime.fromtimestamp(expires, timezone.utc).replace(tzinfo=None)),
    }


def signed_file_link(scope, path, file_id):
    """signed_link for files whose access is not about one student (a
    homework's worksheet, a hand-in): the link carries the caller, and the
    route that opens it checks that login's access to the file again."""
    uid, expires = request.env.uid, int(time.time()) + LINK_TTL
    token = '%s.%s.%s' % (uid, expires, _sign(scope, uid, file_id, expires))
    url = '%s%s?token=%s' % (request.httprequest.url_root, path, token)
    return {
        'view_url': url,
        'download_url': url + '&download=1',
        'expires_at': date_str(datetime.fromtimestamp(expires, timezone.utc).replace(tzinfo=None)),
    }


def open_file_link(scope, token, file_id):
    """(user, None) for a valid signed_file_link token, or (None, error):
    403 invalid_link / link_expired, 401 when that login is gone."""
    invalid = api_error('This link is not valid.', status=403, code='invalid_link')
    try:
        uid, expires, signature = (token or '').split('.')
        uid, expires = int(uid), int(expires)
    except ValueError:
        return None, invalid
    if not consteq(signature, _sign(scope, uid, file_id, expires)):
        return None, invalid
    if expires < time.time():
        return None, api_error('This link has expired: ask for a new one.', status=403, code='link_expired')
    user = request.env['res.users'].sudo().browse(uid).exists()
    if not user.active:
        return None, api_error('This login is no longer active.', status=401, code='unauthorized')
    return user, None


def open_link(scope, token, record_id, file_id, gone, allow=None):
    """(student, None), or (None, error); `allow(env, student)` replaces
    can_view_student for records fewer people may see:
    403 invalid_link / link_expired, or `gone` when that login or its
    access to the student is no more."""
    invalid = api_error('This link is not valid.', status=403, code='invalid_link')
    try:
        uid, student_id, expires, signature = (token or '').split('.')
        uid, student_id, expires = int(uid), int(student_id), int(expires)
    except ValueError:
        return None, invalid
    if not consteq(signature, _sign(scope, uid, student_id, record_id, file_id, expires)):
        return None, invalid
    if expires < time.time():
        return None, api_error('This link has expired: ask for a new one.', status=403, code='link_expired')
    user = request.env['res.users'].sudo().browse(uid).exists()
    student = request.env['op.student'].sudo().browse(student_id).exists()
    if not user.active or not student:
        return None, gone
    if not (allow or can_view_student)(request.env(user=uid, su=False), student):
        return None, gone
    return student, None


def private(response):
    """A personal link: not to be kept by shared caches."""
    response.headers['Cache-Control'] = 'private, max-age=0'
    return response


def send_attachment(attachment, download):
    """The file, in parts when the viewer asks (Range)."""
    return send_stream(request.env['ir.binary'].sudo()._get_stream_from(attachment), download)


def send_stream(stream, download):
    inline = stream.mimetype in INLINE_MIMETYPES and download not in ('1', 'true', 'True')
    return private(stream.get_response(as_attachment=not inline))
