# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""The office adds, renames and deletes the relationships a parent can have
with a student. Everybody reads them with GET /masters/relationships."""
from odoo import http
from odoo.http import request

from odoo.addons.bxi_api.controllers.auth import api_error, api_response, require_auth
from odoo.addons.bxi_student_onboarding.models.student_onboarding import PARENT_SIDES

from ..models.people_service import is_manager
from .common import atomic, json_body

MAX_NAME = 64
# The admission form finds these by name.
PROTECTED = {name.lower() for name, _gender in PARENT_SIDES.values()}


def _forbidden():
    return api_error('Only the office can change relationships.', status=403, code='forbidden')


def _relationship(relationship_id):
    record = request.env['op.parent.relationship'].sudo().browse(relationship_id).exists()
    if not record:
        return None, api_error('Relationship not found.', status=404, code='not_found')
    return record, None


def _is_protected(record):
    return record.name.strip().lower() in PROTECTED


def _read_name(record=None):
    """(name, error): the name sent, when no other relationship has it."""
    payload = json_body()
    if not isinstance(payload, dict):
        return None, api_error('Send a JSON object.', status=400, code='invalid_body')
    name = payload.get('name')
    if name is None or name == '':
        return None, api_error('name is required.', status=400, code='missing_name')
    if not isinstance(name, str):
        return None, api_error('name must be text.', status=400, code='invalid_name')
    name = ' '.join(name.replace('\x00', '').split())
    if not name:
        return None, api_error('name is required.', status=400, code='missing_name')
    if len(name) > MAX_NAME:
        return None, api_error('name can have at most %s characters.' % MAX_NAME, status=400, code='invalid_name')
    for other in request.env['op.parent.relationship'].sudo().search([]):
        if other != record and other.name.strip().lower() == name.lower():
            return None, request.make_json_response({'success': False, 'error': {
                'message': 'The relationship %s already exists.' % other.name,
                'code': 'relationship_exists', 'existing_id': other.id}}, status=409)
    return name, None


def _parents_using(record):
    """Parents with this relationship, to all or to one of their children.
    Archived parents and drafts count too."""
    env = request.env
    parents = env['op.parent'].sudo().with_context(active_test=False).search([('relationship_id', '=', record.id)])
    links = env['bxi.parent.student.link'].sudo().with_context(active_test=False).search(
        [('relationship_id', '=', record.id)])
    return parents | links.parent_id


def _dict(record):
    return {'id': record.id, 'name': record.name}


class BxiApiSupportRelationshipsController(http.Controller):

    @http.route('/api/v1/masters/relationships', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def create_relationship(self, **kwargs):
        """{"name"}: add a relationship (office). 409 relationship_exists,
        with existing_id, when there is one with this name (big or small
        letters alike)."""
        if not is_manager(request.env.user):
            return _forbidden()
        name, error = _read_name()
        if error:
            return error
        record, error = atomic(lambda: request.env['op.parent.relationship'].sudo().create({'name': name}))
        if error:
            return error
        return api_response(_dict(record), status=201)

    @http.route('/api/v1/masters/relationships/<int:relationship_id>/update', type='http', auth='public',
                methods=['POST'], csrf=False)
    @require_auth
    def update_relationship(self, relationship_id, **kwargs):
        """{"name"}: rename a relationship (office), also for the parents
        who have it. 409 relationship_protected for Father, Mother and
        Other."""
        if not is_manager(request.env.user):
            return _forbidden()
        record, error = _relationship(relationship_id)
        if error:
            return error
        name, error = _read_name(record)
        if error:
            return error
        if _is_protected(record) and name.lower() != record.name.strip().lower():
            return self._protected_error(record)
        _result, error = atomic(lambda: record.write({'name': name}))
        if error:
            return error
        return api_response(_dict(record))

    @http.route('/api/v1/masters/relationships/<int:relationship_id>/delete', type='http', auth='public',
                methods=['POST'], csrf=False)
    @require_auth
    def delete_relationship(self, relationship_id, **kwargs):
        """Delete a relationship nobody has (office). 409
        relationship_in_use, with parent_count, when parents or admission
        applications have it; 409 relationship_protected for Father, Mother
        and Other."""
        if not is_manager(request.env.user):
            return _forbidden()
        record, error = _relationship(relationship_id)
        if error:
            return error
        if _is_protected(record):
            return self._protected_error(record)
        count = len(_parents_using(record))
        if count:
            return request.make_json_response({'success': False, 'error': {
                'message': '%s is used by %s parent(s): change their relationship first.' % (record.name, count),
                'code': 'relationship_in_use', 'parent_count': count}}, status=409)
        applications = request.env['bxi.student.onboarding'].sudo().search_count(
            [('other_relationship_id', '=', record.id)])
        if applications:
            return request.make_json_response({'success': False, 'error': {
                'message': '%s is used by %s admission application(s): change their relationship first.' % (
                    record.name, applications),
                'code': 'relationship_in_use', 'parent_count': 0, 'application_count': applications}}, status=409)
        _result, error = atomic(record.unlink)
        if error:
            return error
        return api_response({'id': relationship_id, 'deleted': True})

    @staticmethod
    def _protected_error(record):
        return api_error('%s is needed by the admission form and cannot be renamed or deleted.' % record.name,
                         status=409, code='relationship_protected')
