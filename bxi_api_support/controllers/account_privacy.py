# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""Settings > Privacy & Security: Download My Data and Delete Account, and
the office's review of deletion requests."""
from datetime import timedelta

from odoo import fields, http
from odoo.exceptions import AccessDenied, UserError
from odoo.http import request
from odoo.tools.misc import consteq

from odoo.addons.bxi_api.controllers.auth import api_error, api_response, json_body, rate_limit, require_auth

from ..models.account_privacy import OFFICE_GROUPS
from .common import date_str, parse_pagination
from .file_links import send_attachment

EXPORT_EVERY_HOURS = 24
MAX_REASON = 1000
DELETION_STATES = ('pending', 'approved', 'rejected', 'cancelled')


def _export_dict(export):
    if not export:
        return None
    ready = export.state == 'ready' and export.expires_at > fields.Datetime.now()
    url = '%sapi/v1/me/data-export/file?token=%s' % (
        request.httprequest.url_root, export.sudo().access_token) if ready else None
    return {
        'id': export.id,
        'state': 'expired' if export.state == 'ready' and not ready else export.state,
        'requested_at': date_str(export.create_date),
        'ready_at': date_str(export.ready_at),
        'expires_at': date_str(export.expires_at),
        'download_url': url,
        'size': export.attachment_id.file_size if ready else None,
    }


def _deletion_dict(deletion, staff=False):
    if not deletion:
        return None
    row = {
        'id': deletion.id,
        'state': deletion.state,
        'reason': deletion.reason or None,
        'requested_at': date_str(deletion.create_date),
        'decided_at': date_str(deletion.decided_at),
        'decision_note': deletion.decision_note or None,
    }
    if staff:
        row.update(user={'id': deletion.user_id.id, 'name': deletion.user_id.name, 'login': deletion.user_id.login,
                         'active': deletion.user_id.active},
                   roles=deletion.roles or None,
                   decided_by={'id': deletion.decided_by_id.id, 'name': deletion.decided_by_id.name}
                   if deletion.decided_by_id else None)
    return row


def _is_office(user):
    return any(user.has_group(xmlid) for xmlid in OFFICE_GROUPS)


class BxiApiSupportAccountPrivacyController(http.Controller):

    # -- Download My Data -------------------------------------------------------

    @http.route([
        '/api/v1/me/data-export',
        '/api/v1/student/settings/data-export',
    ], type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def get_data_export(self, **kwargs):
        """The caller's latest Download My Data request, or null. state:
        requested (being built) / ready (download_url, valid until
        expires_at) / failed / expired."""
        export = request.env['bxi.data.export.request'].sudo().search(
            [('user_id', '=', request.env.uid)], limit=1)
        return api_response({'export': _export_dict(export)})

    @http.route([
        '/api/v1/me/data-export',
        '/api/v1/student/settings/data-export',
    ], type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def request_data_export(self, **kwargs):
        """Request Data: a ZIP of the caller's personal data (and, for a
        parent, their children's) is built in the background; a push
        notification (category data_export) says when it is ready. While one
        is being built or can be downloaded it is returned again; a new one
        at most once a day."""
        Export = request.env['bxi.data.export.request'].sudo()
        user = request.env.user
        latest = Export.search([('user_id', '=', user.id)], limit=1)
        if latest and latest._bxi_is_active():
            return api_response({'export': _export_dict(latest)})
        if latest and latest.state != 'failed' and \
                latest.create_date > fields.Datetime.now() - timedelta(hours=EXPORT_EVERY_HOURS):
            return api_error('You can request your data once a day.', status=429, code='too_soon')
        return api_response({'export': _export_dict(Export._bxi_request(user))}, status=201)

    @http.route([
        '/api/v1/me/data-export/file',
        '/api/v1/student/settings/data-export/file',
    ], type='http', auth='public', methods=['GET'], csrf=False)
    def data_export_file(self, token=None, **kwargs):
        """The ZIP, opened from download_url (no login header: the token is
        the proof)."""
        invalid = api_error('This link is not valid.', status=403, code='invalid_link')
        if not token or len(token) > 100:
            return invalid
        export = request.env['bxi.data.export.request'].sudo().search(
            [('access_token', '=', token), ('state', '=', 'ready')], limit=1)
        if not export or not consteq(export.access_token, token) or not export.user_id.active:
            return invalid
        if export.expires_at < fields.Datetime.now():
            return api_error('This link has expired: request your data again.', status=403, code='link_expired')
        return send_attachment(export.attachment_id, '1')

    # -- Delete Account -----------------------------------------------------------

    @http.route([
        '/api/v1/me/account/deletion-request',
        '/api/v1/student/settings/account/deletion-request',
    ], type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def get_deletion_request(self, **kwargs):
        deletion = request.env['bxi.account.deletion.request'].sudo().search(
            [('user_id', '=', request.env.uid)], limit=1)
        return api_response({'request': _deletion_dict(deletion)})

    @http.route([
        '/api/v1/me/account/deletion-request',
        '/api/v1/student/settings/account/deletion-request',
    ], type='http', auth='public', methods=['POST'], csrf=False)
    @rate_limit('account_deletion', limit=5, key=lambda: str(request.httprequest.headers.get('Authorization')))
    @require_auth
    def request_deletion(self, **kwargs):
        """Delete Account: {"password", "reason"}. The school office
        decides; on approval the login is closed and the app's personal
        data erased, while school records (marks, attendance, fees) are
        kept as the law requires."""
        payload = json_body()
        password = payload.get('password')
        reason = payload.get('reason')
        if not isinstance(password, str) or not password:
            return api_error('password is required.', status=400, code='missing_password')
        if reason is not None and not isinstance(reason, str):
            return api_error('reason must be text.', status=400, code='invalid_reason')
        reason = (reason or '').strip()
        if len(reason) > MAX_REASON:
            return api_error('reason is too long (%s characters at most).' % MAX_REASON, status=400,
                             code='invalid_reason')
        user = request.env.user
        if user.has_group('base.group_system'):
            return api_error('An administrator account is closed from the Odoo settings.', status=403,
                             code='forbidden')
        try:
            user._check_credentials({'type': 'password', 'password': password}, {'interactive': True})
        except AccessDenied:
            return api_error('The password is not correct.', status=400, code='invalid_password')
        Deletion = request.env['bxi.account.deletion.request'].sudo()
        pending = Deletion.search([('user_id', '=', user.id), ('state', '=', 'pending')], limit=1)
        if pending:
            return api_error('Your request is already with the school office.', status=409,
                             code='already_requested')
        return api_response({'request': _deletion_dict(Deletion._bxi_request(user, reason))}, status=201)

    @http.route([
        '/api/v1/me/account/deletion-request/cancel',
        '/api/v1/student/settings/account/deletion-request/cancel',
    ], type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def cancel_deletion(self, **kwargs):
        deletion = request.env['bxi.account.deletion.request'].sudo().search(
            [('user_id', '=', request.env.uid), ('state', '=', 'pending')], limit=1)
        if not deletion:
            return api_error('There is no request waiting.', status=404, code='not_found')
        deletion.action_cancel()
        return api_response({'request': _deletion_dict(deletion)})

    # -- the office ---------------------------------------------------------------

    @http.route('/api/v1/admin/account-deletion-requests', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def list_deletion_requests(self, state=None, **kwargs):
        """Newest first; ?state= pending / approved / rejected / cancelled."""
        if not _is_office(request.env.user):
            return api_error('Only the school office can see these requests.', status=403, code='forbidden')
        limit, offset, error = parse_pagination(kwargs)
        if error:
            return error
        domain = []
        if state:
            if state not in DELETION_STATES:
                return api_error('state must be one of: %s.' % ', '.join(DELETION_STATES), status=400,
                                 code='invalid_state')
            domain.append(('state', '=', state))
        Deletion = request.env['bxi.account.deletion.request'].sudo()
        return api_response(
            {'requests': [_deletion_dict(d, staff=True) for d in Deletion.search(domain, limit=limit, offset=offset)]},
            meta={'total': Deletion.search_count(domain), 'limit': limit, 'offset': offset})

    @http.route('/api/v1/admin/account-deletion-requests/<int:request_id>/approve', type='http', auth='public',
                methods=['POST'], csrf=False)
    @require_auth
    def approve_deletion(self, request_id, **kwargs):
        """Archives the login and erases its app data; {"note"} optional."""
        return self._decide_deletion(request_id, 'approve')

    @http.route('/api/v1/admin/account-deletion-requests/<int:request_id>/reject', type='http', auth='public',
                methods=['POST'], csrf=False)
    @require_auth
    def reject_deletion(self, request_id, **kwargs):
        """{"note"}: told to the account holder."""
        return self._decide_deletion(request_id, 'reject')

    def _decide_deletion(self, request_id, decision):
        if not _is_office(request.env.user):
            return api_error('Only the school office can decide these requests.', status=403, code='forbidden')
        payload = json_body()
        note = payload.get('note')
        if note is not None and not isinstance(note, str):
            return api_error('note must be text.', status=400, code='invalid_note')
        deletion = request.env['bxi.account.deletion.request'].sudo().browse(request_id).exists()
        if not deletion:
            return api_error('Request not found.', status=404, code='not_found')
        if deletion.state != 'pending':
            return api_error('This request was already decided.', status=409, code='already_decided')
        if deletion.user_id == request.env.user:
            return api_error('Someone else must decide your own request.', status=403, code='forbidden')
        try:
            getattr(deletion.with_user(request.env.user).sudo(), 'action_%s' % decision)((note or '').strip())
        except UserError as exc:
            return api_error(str(exc), status=400, code='not_allowed')
        return api_response({'request': _deletion_dict(deletion, staff=True)})
