# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).

from odoo import http
from odoo.exceptions import UserError
from odoo.http import request

from odoo.addons.bxi_api.controllers.auth import api_error, api_response, json_body, parse_int, require_auth


class BxiLibraryBookRequestController(http.Controller):

    @http.route('/api/v1/library/book-requests', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def list_requests(self, **kwargs):
        user = request.env.user
        domain = [] if user.has_group('bxi_library_book_request.group_book_request_librarian') \
            else [('requester_user_id', '=', user.id)]
        requests = request.env['bxi.library.book.request'].sudo().search(domain, order='create_date desc')
        return api_response({
            'requests': [{
                'id': r.id, 'name': r.name, 'media': r.media_id.display_name,
                'status': r.status, 'reason': r.reason, 'review_notes': r.review_notes,
                'create_date': r.create_date.isoformat(),
            } for r in requests],
        })

    @http.route('/api/v1/library/book-requests', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def create_request(self, **kwargs):
        payload = json_body()
        media_id = payload.get('media_id')
        if not media_id:
            return api_error('media_id is required.', status=400, code='missing_media_id')

        media_id, error = parse_int(media_id, 'media_id')
        if error:
            return error
        media = request.env['op.media'].sudo().browse(media_id)
        if not media.exists():
            return api_error('Book/resource not found.', status=404, code='not_found')

        teacher = request.env['op.faculty'].sudo().search([('user_id', '=', request.env.user.id)], limit=1)
        book_request = request.env['bxi.library.book.request'].sudo().create({
            'requester_user_id': request.env.user.id,
            'teacher_id': teacher.id if teacher else False,
            'media_id': media.id,
            'reason': payload.get('reason'),
        })
        return api_response({'id': book_request.id, 'name': book_request.name, 'status': book_request.status})

    @http.route('/api/v1/library/book-requests/<int:request_id>', type='http', auth='public', methods=['GET'],
                csrf=False)
    @require_auth
    def get_request(self, request_id, **kwargs):
        """One request: librarians any, others their own."""
        user = request.env.user
        book_request = request.env['bxi.library.book.request'].sudo().browse(request_id).exists()
        if not book_request or not (user.has_group('bxi_library_book_request.group_book_request_librarian')
                                    or book_request.requester_user_id == user):
            return api_error('Request not found.', status=404, code='not_found')
        r = book_request
        return api_response({
            'id': r.id, 'name': r.name, 'status': r.status, 'reason': r.reason or None,
            'media': {'id': r.media_id.id, 'name': r.media_id.display_name},
            'requested_by': {'id': r.requester_user_id.id, 'name': r.requester_user_id.name},
            'teacher': {'id': r.teacher_id.id, 'name': r.teacher_id.name} if r.teacher_id else None,
            'review_notes': r.review_notes or None,
            'reviewed_by': {'id': r.reviewed_by.id, 'name': r.reviewed_by.name} if r.reviewed_by else None,
            'reviewed_at': r.reviewed_at and r.reviewed_at.isoformat(),
            'create_date': r.create_date.isoformat(),
        })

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
        if not user.has_group('bxi_library_book_request.group_book_request_librarian'):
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
        return api_response({'id': book_request.id, 'status': book_request.status})
