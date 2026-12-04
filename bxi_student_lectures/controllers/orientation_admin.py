# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""Admin app - orientation programs: add and edit a program (who it is
for, the banner), publish it, and save its whole in-person schedule - days
and sessions, what to bring, contacts - in one call.

The school office and eLearning managers manage every program; an
eLearning officer the ones they are responsible for. The video modules
stay in the back office (eLearning)."""
import re

from odoo import http
from odoo.http import request
from odoo.tools import plaintext2html

from odoo.addons.bxi_api.controllers.auth import api_error, api_response, json_body, require_auth
from odoo.addons.bxi_api_support.controllers.academic_admin import _school_tz
from odoo.addons.bxi_api_support.controllers.common import atomic, date_str, parse_date, parse_ids, ref

from .common import text_of
from .orientation import contacts_of, date_range_label, schedule_of, what_to_bring

BASE = '/api/v1/admin/orientation-programs'
OFFICE = 'openeducat_core.group_op_back_office_admin'
MANAGER = 'website_slides.group_website_slides_manager'
OFFICER = 'website_slides.group_website_slides_officer'
TIME_RE = re.compile(r'^([01]?\d|2[0-3]):([0-5]\d)$')
MAX_DAYS = 14
MAX_SESSIONS = 20
MAX_ROWS = 30


def _sees_all(user):
    return user.has_group('base.group_system') or user.has_group(MANAGER) or user.has_group(OFFICE)


def _domain():
    user = request.env.user
    if _sees_all(user):
        return [('bxi_kind', '=', 'orientation')]
    if user.has_group(OFFICER):
        return [('bxi_kind', '=', 'orientation'), ('user_id', '=', user.id)]
    return None


def _forbidden():
    return api_error('Only the school office and eLearning staff manage orientation programs.', status=403,
                     code='forbidden')


def _program(program_id):
    domain = _domain()
    if domain is None:
        return None, _forbidden()
    program = request.env['slide.channel'].sudo().search(domain + [('id', '=', program_id)])
    if not program:
        return None, api_error('Program not found.', status=404, code='not_found')
    return program, None


def _row(program):
    return {
        'id': program.id, 'title': program.name, 'subtitle': text_of(program.description_short),
        'classes': [ref(c) for c in program.bxi_class_ids], 'sections': [ref(s) for s in program.bxi_section_ids],
        'whole_school': not program.bxi_class_ids, 'published': program.is_published,
        'badge': program.bxi_badge_text or None, 'venue': program.bxi_venue or None,
        'expected_students': program.bxi_expected_students or None, 'students': program._bxi_audience_count(),
        'start_date': date_str(program.bxi_start_date), 'end_date': date_str(program.bxi_end_date),
        'date_label': date_range_label(program.bxi_start_date, program.bxi_end_date),
        'days': len(program.bxi_orientation_day_ids),
        'modules': len(program._bxi_lessons()),
        'responsible': ref(program.user_id),
    }


def _detail(program):
    tz = _school_tz(request.env(su=True))
    return dict(_row(program), **{
        'description': text_of(program.description),
        'schedule': schedule_of(program, tz),
        'what_to_bring': what_to_bring(program),
        # The program's own; empty means the app shows the school's Help & Support.
        'contacts': [{'id': c.id, 'name': c.name, 'phone': c.phone or None, 'email': c.email or None,
                      'note': c.note or None} for c in program.bxi_orientation_contact_ids],
        'contacts_shown': contacts_of(program),
    })


def _text(payload, key, required=False, limit=200):
    value = payload.get(key)
    if value is None or value == '':
        if required:
            return None, api_error('%s is required.' % key, status=400, code='missing_%s' % key)
        return False, None
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        return None, api_error('%s must be text of at most %d characters.' % (key, limit), status=400,
                               code='invalid_%s' % key)
    return value.strip(), None


def _program_vals(payload, create):
    env = request.env(su=True)
    vals = {}
    if create or 'title' in payload:
        vals['name'], error = _text(payload, 'title', required=True)
        if error:
            return None, error
    for key, field, limit in (('badge', 'bxi_badge_text', 60), ('venue', 'bxi_venue', 200)):
        if key in payload:
            vals[field], error = _text(payload, key, limit=limit)
            if error:
                return None, error
    for key, field in (('subtitle', 'description_short'), ('description', 'description')):
        if key in payload:
            value, error = _text(payload, key, limit=20000)
            if error:
                return None, error
            vals[field] = plaintext2html(value) if value else False
    if 'expected_students' in payload:
        value = payload['expected_students']
        if value is not None and (isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 100000):
            return None, api_error('expected_students must be a whole number.', status=400,
                                   code='invalid_expected_students')
        vals['bxi_expected_students'] = value or 0
    for key, model, field in (('class_ids', 'op.course', 'bxi_class_ids'), ('section_ids', 'op.batch',
                                                                            'bxi_section_ids')):
        if key in payload:
            ids, error = parse_ids(payload[key] or [], key)
            if error:
                return None, error
            records = env[model].browse(ids).exists()
            if len(records) != len(set(ids)):
                return None, api_error('%s has an unknown id.' % key, status=400, code='invalid_%s' % key)
            vals[field] = [(6, 0, records.ids)]
    if 'published' in payload:
        if not isinstance(payload['published'], bool):
            return None, api_error('published must be true or false.', status=400, code='invalid_published')
        vals['is_published'] = payload['published']
    return vals, None


def _hours(value, key):
    """"09:30" -> 9.5"""
    match = TIME_RE.match(value) if isinstance(value, str) else None
    if not match:
        return None, api_error('%s must be HH:MM (24-hour, school time).' % key, status=400,
                               code='invalid_%s' % key)
    return int(match[1]) + int(match[2]) / 60, None


def _list(payload, key, limit):
    rows = payload.get(key)
    if rows is None:
        rows = []
    if not isinstance(rows, list) or len(rows) > limit or not all(isinstance(r, dict) for r in rows):
        return None, api_error('%s must be a list of at most %d objects.' % (key, limit), status=400,
                               code='invalid_%s' % key)
    return rows, None


def _session_vals(row, number):
    key = 'days[%d].sessions' % number
    vals = {}
    vals['name'], error = _text(row, 'title', required=True)
    if error:
        return None, api_error('%s: each session needs a title.' % key, status=400, code='invalid_sessions')
    vals['start_time'], error = _hours(row.get('start_time'), 'start_time')
    if error:
        return None, error
    if row.get('end_time') not in (None, ''):
        end, error = _hours(row['end_time'], 'end_time')
        if error:
            return None, error
        vals['duration'] = end - vals['start_time']
    else:
        minutes = row.get('duration_minutes')
        if isinstance(minutes, bool) or not isinstance(minutes, int) or not 0 < minutes <= 24 * 60:
            return None, api_error('Each session needs an end_time or duration_minutes.', status=400,
                                   code='invalid_duration')
        vals['duration'] = minutes / 60
    for field in ('description', 'venue'):
        vals[field], error = _text(row, field)
        if error:
            return None, error
    mandatory = row.get('mandatory', True)
    if not isinstance(mandatory, bool):
        return None, api_error('mandatory must be true or false.', status=400, code='invalid_mandatory')
    vals['mandatory'] = mandatory
    return vals, None


def _schedule_commands(payload):
    """(vals, error): the parts of the schedule in the payload, each one
    replacing what the program had."""
    vals = {}
    if 'days' in payload:
        days, error = _list(payload, 'days', MAX_DAYS)
        if error:
            return None, error
        commands, seen = [(5, 0, 0)], set()
        for number, day in enumerate(days, 1):
            date, error = parse_date(day.get('date'), 'date')
            if error or not date:
                return None, api_error('days[%d]: date must be YYYY-MM-DD.' % number, status=400,
                                       code='invalid_date')
            if date in seen:
                return None, api_error('%s is in the schedule twice.' % date, status=400, code='duplicate_date')
            seen.add(date)
            title, error = _text(day, 'title', required=True)
            if error:
                return None, api_error('days[%d]: title is required.' % number, status=400, code='missing_title')
            sessions, error = _list(day, 'sessions', MAX_SESSIONS)
            if error:
                return None, error
            session_commands = []
            for position, session in enumerate(sessions, 1):
                session_vals, error = _session_vals(session, number)
                if error:
                    return None, error
                session_commands.append((0, 0, dict(session_vals, sequence=position)))
            commands.append((0, 0, {'date': date, 'name': title, 'sequence': number,
                                    'session_ids': session_commands}))
        vals['bxi_orientation_day_ids'] = commands
    if 'what_to_bring' in payload:
        bring = payload['what_to_bring']
        if not isinstance(bring, dict):
            return None, api_error('what_to_bring must be {"required": [..], "recommended": [..]}.', status=400,
                                   code='invalid_what_to_bring')
        commands = [(5, 0, 0)]
        for kind in ('required', 'recommended'):
            names = bring.get(kind) or []
            if not isinstance(names, list) or len(names) > MAX_ROWS or not all(
                    isinstance(n, str) and n.strip() for n in names):
                return None, api_error('what_to_bring.%s must be a list of names.' % kind, status=400,
                                       code='invalid_what_to_bring')
            commands += [(0, 0, {'kind': kind, 'name': n.strip()[:200], 'sequence': i})
                         for i, n in enumerate(names, 1)]
        vals['bxi_orientation_item_ids'] = commands
    if 'contacts' in payload:
        contacts, error = _list(payload, 'contacts', MAX_ROWS)
        if error:
            return None, error
        commands = [(5, 0, 0)]
        for i, contact in enumerate(contacts, 1):
            row = {'sequence': i}
            for key, required in (('name', True), ('phone', False), ('email', False), ('note', False)):
                row[key], error = _text(contact, key, required=required)
                if error:
                    return None, error
            commands.append((0, 0, row))
        vals['bxi_orientation_contact_ids'] = commands
    return vals, None


class BxiOrientationAdminController(http.Controller):

    @http.route(BASE, type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def programs(self, published=None, **kwargs):
        """Every program the caller manages, the coming ones first.
        Filter: `published=1|0`."""
        domain = _domain()
        if domain is None:
            return _forbidden()
        if published in ('1', 'true', '0', 'false'):
            domain.append(('is_published', '=', published in ('1', 'true')))
        programs = request.env['slide.channel'].sudo().search(domain, order='bxi_start_date desc, id desc')
        return api_response({'programs': [_row(p) for p in programs]})

    @http.route(BASE, type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def create(self, **kwargs):
        """{"title", "subtitle"?, "description"?, "badge"?, "venue"?,
        "expected_students"?, "class_ids"? (none: the whole school),
        "section_ids"?, "published"? (default false), and optionally the
        schedule parts of POST .../schedule}."""
        if _domain() is None:
            return _forbidden()
        payload = json_body()
        vals, error = _program_vals(payload, create=True)
        if error:
            return error
        schedule, error = _schedule_commands(payload)
        if error:
            return error
        vals.update(schedule, bxi_kind='orientation', channel_type='training', publish_template_id=False,
                    user_id=request.env.uid)
        vals.setdefault('is_published', False)
        program, error = atomic(lambda: request.env['slide.channel'].sudo().create(vals))
        if error:
            return error
        return api_response(_detail(program), status=201)

    @http.route(BASE + '/<int:program_id>', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def program(self, program_id, **kwargs):
        program, error = _program(program_id)
        if error:
            return error
        return api_response(_detail(program))

    @http.route(BASE + '/<int:program_id>/update', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def update(self, program_id, **kwargs):
        """Any of the create fields but the schedule; send only what changes."""
        program, error = _program(program_id)
        if error:
            return error
        vals, error = _program_vals(json_body(), create=False)
        if error:
            return error
        if not vals:
            return api_error('Nothing to update.', status=400, code='nothing_to_update')
        _result, error = atomic(lambda: program.write(vals))
        if error:
            return error
        return api_response(_detail(program))

    @http.route(BASE + '/<int:program_id>/publish', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def publish(self, program_id, **kwargs):
        """{"published": true|false}"""
        program, error = _program(program_id)
        if error:
            return error
        published = json_body().get('published', True)
        if not isinstance(published, bool):
            return api_error('published must be true or false.', status=400, code='invalid_published')
        program.is_published = published
        return api_response(_detail(program))

    @http.route(BASE + '/<int:program_id>/schedule', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def save_schedule(self, program_id, **kwargs):
        """Save the whole in-person part in one call. Each key sent replaces
        that part; keys left out are kept.
        {"days": [{"date", "title", "sessions": [{"start_time": "09:30",
        "end_time": "10:30" or "duration_minutes": 60, "title",
        "description"?, "venue"?, "mandatory"? (default true)}]}],
        "what_to_bring": {"required": [names], "recommended": [names]},
        "contacts": [{"name", "phone"?, "email"?, "note"?}]}
        A contact needs a phone or an email. Times are school time."""
        program, error = _program(program_id)
        if error:
            return error
        vals, error = _schedule_commands(json_body())
        if error:
            return error
        if not vals:
            return api_error('Send days, what_to_bring or contacts.', status=400, code='nothing_to_update')
        _result, error = atomic(lambda: program.write(vals))
        if error:
            return error
        program.invalidate_recordset()
        return api_response(_detail(program))
