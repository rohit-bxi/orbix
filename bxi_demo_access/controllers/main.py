# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""Demo registration API.

Public (no login): the form's options, an email code, the registration
itself and its status. Office (Bearer token of a back-office admin):
the review queue, approve / reject / extend / end, and the settings."""
import re

from odoo import fields, http
from odoo.exceptions import UserError
from odoo.http import request

from odoo.addons.bxi_api.controllers.auth import (
    api_error, api_response, json_body, json_field, parse_int, rate_limit, require_auth,
)
from odoo.addons.bxi_api_support.controllers.common import parse_pagination
from odoo.addons.bxi_api_support.models.people_service import is_manager

from ..models.demo_guards import DEFAULT_AI_CALLS
from ..models.demo_registration import (
    DEFAULT_MAX_ACTIVE, DEFAULT_MAX_PER_DAY, DEFAULT_PURGE_DAYS, MAX_DAYS, OPEN_STATES, ROLES, STATES, get_param,
    int_param, plain,
)

EMAIL_RE = re.compile(r'^[^@\s,;]+@[^@\s,;]+\.[^@\s,;]+$')
PHONE_RE = re.compile(r'^\+?[0-9 ()-]{7,20}$')
USERNAME_RE = re.compile(r'^[A-Za-z0-9._@+-]{3,80}$')
TEXT_FIELDS = {  # field: longest
    'name': 100, 'phone': 20, 'organisation': 120, 'city': 80, 'designation': 80,
    'child_name': 100, 'child_class': 40, 'message': 1000,
}
REQUIRED = {
    'student': ('name', 'email'),
    'teacher': ('name', 'email'),
    'parent': ('name', 'email'),
}
ADMIN = '/api/v1/admin/demo-registrations'


def _email(value):
    email = str(value or '').strip().lower()
    return email if EMAIL_RE.match(email) and len(email) <= 120 else None


def _days(payload, key='days'):
    """Optional days in the body: (days or None, error)."""
    if payload.get(key) in (None, ''):
        return None, None
    days, error = parse_int(payload[key], key)
    if error:
        return None, error
    if not 1 <= days <= MAX_DAYS:
        return None, api_error(f'{key} must be between 1 and {MAX_DAYS}.', status=400, code='invalid_days')
    return days, None


def _closed():
    """Public registration is off until the office opens it in Settings."""
    if str(get_param(request.env, 'open') or '').lower() not in ('1', 'true'):
        return api_error('Demo registration is not open.', status=404, code='demo_closed')
    return None


def _office():
    if not is_manager(request.env.user):
        return api_error('Only the school office can review demo registrations.', status=403, code='forbidden')
    return None


class BxiDemoAccessController(http.Controller):

    # -- public -------------------------------------------------------------------------

    @http.route('/api/v1/demo/options', type='http', auth='public', methods=['GET'], csrf=False)
    @rate_limit('demo_options', limit=60)
    def options(self, **kwargs):
        """What the registration form needs."""
        closed = _closed()
        if closed:
            return closed
        env = request.env
        days = env['bxi.demo.registration'].sudo()._bxi_days()
        return api_response({
            'roles': [{'value': value, 'label': label} for value, label in ROLES],
            'demo_days': days,
            'fields': {
                'common': [
                    {'name': 'name', 'label': 'Full Name', 'required': True},
                    {'name': 'email', 'label': 'Email', 'required': True},
                    {'name': 'phone', 'label': 'Mobile', 'required': False},
                    {'name': 'organisation', 'label': 'School / Organisation', 'required': False},
                    {'name': 'city', 'label': 'City', 'required': False},
                    {'name': 'message', 'label': 'Why do you want the demo?', 'required': False},
                ],
                'teacher': [{'name': 'designation', 'label': 'Subject / Role', 'required': False}],
                'parent': [
                    {'name': 'child_name', 'label': "Child's Name", 'required': False},
                    {'name': 'child_class', 'label': "Child's Class", 'required': False},
                ],
            },
            'email_code_required': True,
            'terms': (f'This is a demo of Orbix with sample data. Your login works for {days} days after '
                      'the school office approves it; the sample data copied for you is deleted afterwards.'),
        })

    @http.route('/api/v1/demo/otp-request', type='http', auth='public', methods=['POST'], csrf=False)
    @rate_limit('demo_otp', limit=5, key=json_field('email'))
    def otp_request(self, **kwargs):
        """{email}: email a 6-digit code to prove the address."""
        closed = _closed()
        if closed:
            return closed
        email = _email(json_body().get('email'))
        if not email:
            return api_error('Enter a valid email address.', status=400, code='invalid_email')
        if request.env['bxi.demo.registration'].sudo()._bxi_open_for_email(email):
            return api_error('This email already has a demo registration. Check its status instead.',
                             status=409, code='already_registered')
        status = request.env['bxi.demo.email.code'].sudo()._bxi_request(email)
        if status == 'throttled':
            return api_error('A code was sent recently. Wait a minute, then ask again.', status=429,
                             code='otp_throttled')
        if status == 'failed':
            return api_error('The code email could not be sent. Try again later.', status=502,
                             code='email_failed')
        return api_response({'email': email, 'sent': True, 'expires_in_minutes': 10})

    @http.route('/api/v1/demo/registrations', type='http', auth='public', methods=['POST'], csrf=False)
    @rate_limit('demo_register', limit=5)
    def register(self, **kwargs):
        """{role, name, email, code, terms_accepted, phone?, organisation?,
        city?, designation?, child_name?, child_class?, message?}"""
        closed = _closed()
        if closed:
            return closed
        payload = json_body()
        role = payload.get('role')
        if role not in dict(ROLES):
            return api_error('role must be student, teacher or parent.', status=400, code='invalid_role')
        for field in REQUIRED[role]:
            if not str(payload.get(field) or '').strip():
                return api_error(f'{field} is required.', status=400, code=f'missing_{field}')
        email = _email(payload.get('email'))
        if not email:
            return api_error('Enter a valid email address.', status=400, code='invalid_email')
        vals = {'role': role, 'email': email}
        for field, longest in TEXT_FIELDS.items():
            value = payload.get(field)
            if value in (None, ''):
                continue
            if not isinstance(value, str) or len(value.strip()) > longest:
                return api_error(f'{field} must be text of at most {longest} characters.', status=400,
                                 code=f'invalid_{field}')
            vals[field] = value.strip()
        if vals.get('phone') and not PHONE_RE.match(vals['phone']):
            return api_error('Enter a valid mobile number.', status=400, code='invalid_phone')
        if payload.get('terms_accepted') is not True:
            return api_error('Accept the demo terms to register.', status=400, code='terms_not_accepted')
        if not str(payload.get('code') or '').strip():
            return api_error('Enter the code emailed to you.', status=400, code='missing_code')
        Reg = request.env['bxi.demo.registration'].sudo()
        if Reg._bxi_open_for_email(email):
            return api_error('This email already has a demo registration. Check its status instead.',
                             status=409, code='already_registered')
        if Reg._bxi_daily_limit_reached():
            return api_error('Too many demo registrations today. Please try again tomorrow.', status=429,
                             code='demo_busy')
        ok, reason = request.env['bxi.demo.email.code'].sudo()._bxi_verify(email, str(payload['code']).strip())
        if not ok:
            messages = {
                'not_found': 'Ask for a code first.',
                'expired': 'The code has expired. Ask for a new one.',
                'too_many_attempts': 'Too many wrong codes. Ask for a new one.',
                'invalid_code': 'The code is not correct.',
            }
            # An error response is still committed, so the attempt counts.
            return api_error(messages[reason], status=400, code=f'otp_{reason}')
        now = fields.Datetime.now()
        vals.update({'email_verified_at': now, 'terms_accepted_at': now,
                     'ip_address': request.httprequest.remote_addr})
        reg = Reg.create(vals)
        reg._bxi_notify_office()
        return api_response({
            'reference': reg.reference, 'state': reg.state, 'state_label': dict(STATES)[reg.state],
            'message': 'Thank you. The school office will review your registration and email you the login.',
        }, status=201)

    @http.route('/api/v1/demo/registrations/status', type='http', auth='public', methods=['POST'], csrf=False)
    @rate_limit('demo_status', limit=10)
    def status(self, **kwargs):
        """{reference, email}: both must match."""
        payload = json_body()
        reference = str(payload.get('reference') or '').strip().upper()
        email = _email(payload.get('email'))
        if not reference or not email:
            return api_error('reference and email are required.', status=400, code='missing_fields')
        reg = request.env['bxi.demo.registration'].sudo().search(
            [('reference', '=', reference), ('email', '=ilike', email)], limit=1)
        if not reg:
            return api_error('No registration matches this reference and email.', status=404, code='not_found')
        data = {
            'reference': reg.reference, 'role': reg.role, 'state': reg.state,
            'state_label': dict(STATES)[reg.state],
            'submitted_at': fields.Datetime.to_string(reg.create_date),
            'expires_at': fields.Datetime.to_string(reg.expires_at) if reg.expires_at else None,
            'days_left': reg.days_left if reg.state == 'approved' else None,
            'login': reg.user_id.login if reg.state == 'approved' else None,
            'rejection_reason': reg.rejection_reason if reg.state == 'rejected' else None,
        }
        return api_response(data)

    # -- office -------------------------------------------------------------------------

    @http.route(ADMIN, type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def admin_list(self, **kwargs):
        """?state=&role=&q=&limit=&offset= - newest first; meta.counts per state."""
        error = _office()
        if error:
            return error
        limit, offset, error = parse_pagination(kwargs)
        if error:
            return error
        domain = []
        if kwargs.get('state'):
            if kwargs['state'] not in dict(STATES):
                return api_error('Unknown state.', status=400, code='invalid_state')
            domain.append(('state', '=', kwargs['state']))
        if kwargs.get('role'):
            if kwargs['role'] not in dict(ROLES):
                return api_error('Unknown role.', status=400, code='invalid_role')
            domain.append(('role', '=', kwargs['role']))
        if kwargs.get('q'):
            q = kwargs['q'].strip()
            domain += ['|', '|', '|', ('name', 'ilike', q), ('email', 'ilike', q), ('reference', 'ilike', q),
                       ('organisation', 'ilike', q)]
        Reg = request.env['bxi.demo.registration'].sudo()
        records = Reg.search(domain, limit=limit, offset=offset)
        counts = dict.fromkeys(dict(STATES), 0)
        for state, count in Reg._read_group([], ['state'], ['__count']):
            counts[state] = count
        return api_response([r._bxi_api_dict() for r in records], meta={
            'total': Reg.search_count(domain), 'limit': limit, 'offset': offset, 'counts': counts})

    def _registration(self, registration_id):
        error = _office()
        if error:
            return None, error
        reg = plain(request.env['bxi.demo.registration'].sudo()).browse(registration_id).exists()
        if not reg:
            return None, api_error('Demo registration not found.', status=404, code='not_found')
        return reg, None

    def _act(self, registration_id, action):
        reg, error = self._registration(registration_id)
        if error:
            return error
        try:
            with request.env.cr.savepoint():
                # As the office user (the check and "approved by"), with sudo inside.
                action(reg.with_user(request.env.user).sudo(False))
        except UserError as exc:
            return api_error(str(exc.args[0]), status=400, code='not_allowed')
        return api_response(reg._bxi_api_dict(detail=True))

    @http.route(ADMIN + '/<int:registration_id>', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def admin_get(self, registration_id, **kwargs):
        reg, error = self._registration(registration_id)
        return error or api_response(reg._bxi_api_dict(detail=True))

    @http.route(ADMIN + '/<int:registration_id>/approve', type='http', auth='public', methods=['POST'],
                csrf=False)
    @require_auth
    def admin_approve(self, registration_id, **kwargs):
        """{days?, username?} - username defaults to the email."""
        payload = json_body()
        days, error = _days(payload)
        if error:
            return error
        username = str(payload.get('username') or '').strip()
        if username and not USERNAME_RE.match(username):
            return api_error('username may use letters, digits and . _ @ + - (3-80 characters).', status=400,
                             code='invalid_username')
        return self._act(registration_id, lambda reg: reg.action_approve(days=days, username=username or None))

    @http.route(ADMIN + '/<int:registration_id>/reject', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def admin_reject(self, registration_id, **kwargs):
        """{reason} - emailed to the person."""
        reason = str(json_body().get('reason') or '').strip()
        if not reason:
            return api_error('reason is required.', status=400, code='missing_reason')
        if len(reason) > 1000:
            return api_error('reason must be at most 1000 characters.', status=400, code='invalid_reason')
        return self._act(registration_id, lambda reg: reg.action_reject(reason=reason))

    @http.route(ADMIN + '/<int:registration_id>/extend', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def admin_extend(self, registration_id, **kwargs):
        """{days?} - default: the demo days setting."""
        days, error = _days(json_body())
        if error:
            return error
        return self._act(registration_id, lambda reg: reg.action_extend(days=days))

    @http.route(ADMIN + '/<int:registration_id>/revoke', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def admin_revoke(self, registration_id, **kwargs):
        """End an approved demo now."""
        return self._act(registration_id, lambda reg: reg.action_revoke())

    @http.route(ADMIN + '/end-all', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def admin_end_all(self, **kwargs):
        """Emergency stop: closes registration and ends every running demo."""
        error = _office()
        if error:
            return error
        ended = plain(request.env['bxi.demo.registration']).action_end_all()
        return api_response({'ended': ended, 'registration_open': False})

    # -- settings -----------------------------------------------------------------------

    def _settings(self):
        env = request.env
        student, faculty = plain(env['bxi.demo.registration'].sudo())._bxi_templates()
        return {
            'registration_open': str(get_param(env, 'open') or '').lower() in ('1', 'true'),
            'demo_days': env['bxi.demo.registration'].sudo()._bxi_days(),
            'purge_days': int_param(env, 'purge_days', DEFAULT_PURGE_DAYS),
            'notify_emails': [e.strip() for e in (get_param(env, 'notify_emails') or '').split(',') if e.strip()],
            'max_active': int_param(env, 'max_active', DEFAULT_MAX_ACTIVE),
            'max_per_day': int_param(env, 'max_per_day', DEFAULT_MAX_PER_DAY),
            'ai_calls_per_day': int_param(env, 'ai_calls_per_day', DEFAULT_AI_CALLS),
            'template_student': {'id': student.id, 'name': student.name} if student else None,
            'template_teacher': {'id': faculty.id, 'name': faculty.name} if faculty else None,
            'open_registrations': env['bxi.demo.registration'].sudo().search_count([('state', 'in', OPEN_STATES)]),
        }

    @http.route('/api/v1/admin/demo-settings', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def settings_get(self, **kwargs):
        return _office() or api_response(self._settings())

    @http.route('/api/v1/admin/demo-settings/update', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def settings_update(self, **kwargs):
        """{registration_open?, demo_days?, purge_days?, notify_emails? (list),
        template_student_id?, template_teacher_id?}"""
        error = _office()
        if error:
            return error
        payload = json_body()
        env = request.env
        params = {}
        if 'registration_open' in payload:
            if not isinstance(payload['registration_open'], bool):
                return api_error('registration_open must be true or false.', status=400,
                                 code='invalid_registration_open')
            params['open'] = 'True' if payload['registration_open'] else ''
        days, error = _days(payload, 'demo_days')
        if error:
            return error
        if days:
            params['days'] = days
        for key, low, high in (('purge_days', 1, 365), ('max_active', 1, 1000), ('max_per_day', 1, 1000),
                               ('ai_calls_per_day', 1, 100)):
            if payload.get(key) in (None, ''):
                continue
            number, error = parse_int(payload[key], key)
            if error:
                return error
            if not low <= number <= high:
                return api_error(f'{key} must be between {low} and {high}.', status=400, code=f'invalid_{key}')
            params[key] = number
        if 'notify_emails' in payload:
            emails = payload['notify_emails'] or []
            if isinstance(emails, str):
                emails = emails.split(',')
            if not isinstance(emails, list) or any(not _email(e) for e in emails if str(e).strip()):
                return api_error('notify_emails must be a list of email addresses.', status=400,
                                 code='invalid_notify_emails')
            params['notify_emails'] = ','.join(_email(e) for e in emails if str(e).strip())
        for key, model in (('template_student_id', 'op.student'), ('template_teacher_id', 'op.faculty')):
            if payload.get(key) in (None, ''):
                continue
            record_id, error = parse_int(payload[key], key)
            if error:
                return error
            record = plain(env[model].sudo()).browse(record_id).exists()
            if not record:
                return api_error(f'{key} does not exist.', status=400, code=f'invalid_{key}')
            if not record.is_demo or record.demo_owner:
                return api_error(f'{key} must be a made-up sample person of the demo class (a demo record), '
                                 'never a real student or teacher.', status=400, code=f'not_demo_{key}')
            params[key] = record_id
        Param = env['ir.config_parameter'].sudo()
        for key, value in params.items():
            Param.set_param('bxi_demo_access.%s' % key, value)
        return api_response(self._settings())
