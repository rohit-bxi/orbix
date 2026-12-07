# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""The student app's Scholarship Tracking and Scholarship Details screens:
the student's applications, the programs they may apply for, and applying.

Money data: only the student, their parents and the scholarship staff see
it - not the section's teachers. Only the family applies. A family never
sets an amount, a discount or a status; the office does, in Odoo."""
from datetime import timedelta

import psycopg2

from odoo import _, fields, http
from odoo.exceptions import UserError
from odoo.fields import Domain
from odoo.http import request
from odoo.tools import mute_logger

from odoo.addons.bxi_api.controllers.auth import (
    api_error, api_file_response, api_response, model_error, parse_int, parse_request, require_auth,
)
from odoo.addons.bxi_school_scholarship.models.application_form import accepted_types
from odoo.addons.bxi_school_scholarship.models.scholarship_program import CATEGORIES
from odoo.addons.bxi_school_scholarship.models.student_scholarship_application import DOCUMENT_TYPES

from .common import atomic, date_str, get_app_student, json_body, parse_pagination, ref, running_enrollment, school_context
from .file_links import open_link, send_attachment, send_stream, signed_link
from .people_account import _checked_file
from .scholarship import _is_scholarship_staff
from .scholarship_form import (
    BASE, LINK_SCOPE, MB, apply_form, check_upload, document_dict, form_dict, form_preview, parse_form,
)
# App status -> (approval status in Odoo, label).
STATUSES = {
    'in_progress': ('draft', 'In Progress'),
    'pending': ('pending', 'Pending'),
    'approved': ('approved', 'Approved'),
    'rejected': ('rejected', 'Rejected'),
}
STATUS_OF = {odoo: key for key, (odoo, _label) in STATUSES.items()}
SORTS = ('deadline', 'amount', 'recent', 'name')
MAX_ESSAY = 10000
MAX_DOCUMENT_BYTES = 5 * 1024 * 1024
MAX_DOCUMENTS = 10
DEADLINE_LIMIT = 5


# -- access -----------------------------------------------------------------------


def can_see_scholarships(env, student):
    return student in school_context(env)['students'] or _is_scholarship_staff(env.user)


def _student(student_id):
    return get_app_student(request.env, student_id, allow=can_see_scholarships)


def _own_student(student_id):
    """Applying is for the family only."""
    student, error = _student(student_id)
    if not error and student not in school_context(request.env)['students']:
        return None, api_error('Only the student or a parent can apply.', status=403, code='forbidden')
    return student, error


def _visible_domain(student):
    Scholarship = request.env['bxi.student.scholarship']
    return Domain('student_id', '=', student.id) & Domain(Scholarship._family_domain())


def _application(scholarship_id, own=False, draft=False):
    """(scholarship, None) or (None, error). Another family's: 404."""
    scholarship = request.env['bxi.student.scholarship'].sudo().search([
        ('id', '=', scholarship_id)] + request.env['bxi.student.scholarship']._family_domain(), limit=1)
    if not scholarship or not can_see_scholarships(request.env, scholarship.student_id):
        return None, api_error('Scholarship not found.', status=404, code='not_found')
    if own and scholarship.student_id not in school_context(request.env)['students']:
        return None, api_error('Only the student or a parent can change an application.', status=403,
                               code='forbidden')
    if draft:
        # Two taps on Submit, or a save racing it: one at a time.
        request.env.cr.execute('SELECT 1 FROM bxi_student_scholarship WHERE id = %s FOR UPDATE', [scholarship.id])
        scholarship.invalidate_recordset(['approval_status'])
        if scholarship.approval_status != 'draft':
            return None, api_error('This application was already submitted.', status=400, code='already_submitted')
    return scholarship, None


def _today():
    return fields.Date.context_today(request.env['bxi.student.scholarship'])


# -- response shapes --------------------------------------------------------------


def _currency(currency):
    return {'code': currency.name, 'symbol': currency.symbol, 'position': currency.position} if currency else None


def _option(selection, key):
    return {'key': key, 'label': dict(selection)[key]} if key else None


def _type(record):
    return _option(record._fields['scholarship_type'].selection, record.scholarship_type)


def _urgency(days_left):
    return 'high' if days_left <= 7 else 'medium' if days_left <= 14 else 'low'


def _deadline(program, status):
    """The card's Deadline: over once decided."""
    if status in ('approved', 'rejected'):
        return {'date': date_str(program.deadline_date), 'days_left': None, 'completed': True}
    left = (program.deadline_date - _today()).days if program.deadline_date else None
    return {'date': date_str(program.deadline_date), 'days_left': left if left is None or left >= 0 else 0,
            'completed': False}


def _card(scholarship):
    program = scholarship.program_id
    status = STATUS_OF[scholarship.approval_status]
    missing = scholarship._missing_items() if status == 'in_progress' else []
    next_step = None
    if status == 'in_progress':
        key, label = missing[0] if missing else ('submit', _('Submit application'))
        next_step = {'key': key, 'label': label}
    return {
        'id': scholarship.id,
        'reference': scholarship.name,
        'program_id': program.id or None,
        'name': program.name or _type(scholarship)['label'],
        'subtitle': program.subtitle or None,
        'category': _option(CATEGORIES, program.category),
        'scholarship_type': _type(scholarship),
        'status': status,
        'status_label': STATUSES[status][1],
        'award_amount': scholarship.award_amount,
        'coverage_percentage': scholarship.coverage_percentage if scholarship.coverage_type == 'percentage' else None,
        'award_period': _option(program._fields['award_period'].selection, program.award_period),
        'currency': _currency(scholarship.currency_id),
        'progress': scholarship.progress,
        'next_step': next_step,
        'started_date': date_str(fields.Datetime.context_timestamp(scholarship, scholarship.create_date).date()),
        'submitted_date': date_str(scholarship.submitted_date),
        'decision_date': date_str(scholarship.decision_date or scholarship.approval_date),
        'expected_decision': date_str(program.decision_date) if status in ('in_progress', 'pending') else None,
        'deadline': _deadline(program, status),
        'award_letter_url': '%s/%s/award-letter' % (BASE, scholarship.id) if status == 'approved' else None,
    }


def _eligibility(program):
    return {kind: [line.name for line in program.eligibility_ids if line.kind == kind]
            for kind in ('academic', 'additional')}


def _requirements(program):
    return {'essay': program.requires_essay,
            'documents': [{'doc_type': key, 'label': DOCUMENT_TYPES[key][0]}
                          for key in program._required_document_types()]}


def _program_dict(program, student, detail=False):
    course = running_enrollment(student).course_id
    refused = program._apply_error(student, course)
    live = program._active_application(student)
    # An office draft must not give itself away.
    live = live.filtered_domain(live._family_domain())
    left = (program.deadline_date - _today()).days if program.deadline_date else None
    data = {
        'id': program.id,
        'name': program.name,
        'subtitle': program.subtitle or None,
        'category': _option(CATEGORIES, program.category),
        'scholarship_type': _type(program),
        'award_amount': program.award_amount,
        'award_period': _option(program._fields['award_period'].selection, program.award_period),
        'currency': _currency(program.currency_id),
        'open_date': date_str(program.open_date),
        'deadline': {'date': date_str(program.deadline_date), 'days_left': max(left, 0) if left is not None else None},
        'can_apply': not refused,
        'cannot_apply_reason': {'code': refused[0], 'message': refused[1]} if refused else None,
        'application_id': live.id or None,
    }
    if detail:
        data.update(_about(program, program.award_amount, program.currency_id))
        data['process'] = [{'id': step.id, 'name': step.name, 'description': step.description or None,
                            'kind': step.kind} for step in program.step_ids]
        data['form'] = form_preview(program)
    return data


def _about(program, amount, currency):
    return {
        'about': program.description or None,
        'eligibility': _eligibility(program),
        'requirements': _requirements(program) if program else {'essay': False, 'documents': []},
        'classes': [ref(c) for c in program.course_ids],
        'details': {
            'award_amount': amount,
            'award_period': _option(program._fields['award_period'].selection, program.award_period),
            'duration_years': program.duration_years if program else None,
            'total_value': program._total_value(amount) if program else amount,
            'renewable': program.renewable,
            'application_fee': program.application_fee,
            'currency': _currency(currency),
        },
        'expected_decision': date_str(program.decision_date),
        'award_applied_on': date_str(program.disbursement_date),
    }


def _important_dates(scholarship):
    program = scholarship.program_id
    today = _today()
    applied_on = scholarship.disbursement_date or program.disbursement_date
    rows = [
        ('submitted', _('Application Submitted'), scholarship.submitted_date),
        ('interview', _('Interview'), scholarship.interview_date),
        ('decision', _('Award Notification'),
         scholarship.decision_date or scholarship.approval_date or program.decision_date),
    ]
    if scholarship.approval_status != 'rejected':
        rows.append(('award_applied', _('Award Applied'), applied_on))
    return [{'key': key, 'label': label, 'date': date_str(value), 'done': value <= today}
            for key, label, value in rows if value]


def _detail(scholarship):
    program = scholarship.program_id
    data = _card(scholarship)
    data.update(_about(program, scholarship.award_amount, scholarship.currency_id))
    approved = scholarship.approval_status == 'approved'
    certificate = scholarship.certificate_id.filtered(lambda c: c.state == 'issued' and c.attachment_id)
    applied_on = scholarship.disbursement_date or program.disbursement_date
    missing = scholarship._missing_items()
    refused = program._apply_error(scholarship.student_id, running_enrollment(scholarship.student_id).course_id,
                                   submitting=True) if program else None
    draft = scholarship.approval_status == 'draft'
    data.update({
        'student': {'id': scholarship.student_id.id, 'name': scholarship.student_id.name,
                    'class': ref(scholarship.class_id), 'section': ref(scholarship.section_id)},
        'academic_year': ref(scholarship.academic_year_id),
        'valid_from': date_str(scholarship.valid_from),
        'valid_until': date_str(scholarship.valid_until),
        'award': {
            'approved_on': date_str(scholarship.approval_date),
            'award_applied_on': date_str(applied_on),
            'award_letter_url': data['award_letter_url'],
            'certificate': {'id': certificate.id, 'pdf_url': '/api/v1/certificates/%s/pdf' % certificate.id}
            if certificate else None,
        } if approved else None,
        'steps': [{
            'id': row['step'].id, 'name': row['step'].name, 'description': row['step'].description or None,
            'kind': row['step'].kind, 'done': row['done'], 'date': date_str(row['date']),
            'status_label': (_('Awarded') if row['step'].kind == 'decision' and approved else _('Completed'))
            if row['done'] else _('Pending'),
        } for row in scholarship._application_steps()],
        'important_dates': _important_dates(scholarship),
        'essay': scholarship.essay or None,
        'documents': [document_dict(d) for d in scholarship.application_document_ids],
        'application_url': '%s/%s/application' % (BASE, scholarship.id),
        'missing': [{'key': key, 'label': label} for key, label in missing] if draft else [],
        'can_submit': draft and not missing and not refused,
        'cannot_submit_reason': {'code': refused[0], 'message': refused[1]} if draft and refused else None,
        'contact_url': '/api/v1/support/contact',
    })
    return data


def _tips():
    return [_('Start applications at least 2 months before the deadline'),
            _("Tailor your essay to each scholarship's mission"),
            _('Request recommendation letters early'),
            _('Proofread all materials multiple times')]


def _open_programs(student):
    """Published programs for the student's class, soonest deadline first."""
    course = running_enrollment(student).course_id
    programs = request.env['bxi.scholarship.program'].sudo().search([
        ('is_published', '=', True), ('company_id', 'in', [False, request.env.company.id]),
        '|', ('course_ids', '=', False), ('course_ids', 'in', course.ids)])
    return programs.sorted(lambda p: (not p.deadline_date, p.deadline_date or _today(), p.name))


def _upcoming_deadlines(student, programs):
    """Programs still open that the student has not handed in."""
    today, rows = _today(), []
    for program in programs:
        if not program.deadline_date or program.deadline_date < today or (program.open_date and program.open_date > today):
            continue
        live = program._active_application(student)
        if live and (live.origin == 'office' or live.approval_status != 'draft'):
            continue
        left = (program.deadline_date - today).days
        rows.append({'program_id': program.id, 'application_id': live.id or None, 'name': program.name,
                     'due_date': date_str(program.deadline_date), 'days_left': left, 'urgency': _urgency(left)})
    return rows[:DEADLINE_LIMIT]


def _essay(payload):
    """({'essay': ...} or {}, error)"""
    if 'essay' not in payload:
        return {}, None
    essay = payload['essay']
    if essay is not None and not isinstance(essay, str):
        return None, api_error('essay must be text.', status=400, code='invalid_essay')
    essay = (essay or '').strip()
    if len(essay) > MAX_ESSAY:
        return None, api_error('The essay is limited to %s characters.' % MAX_ESSAY, status=400, code='essay_too_long')
    return {'essay': essay or False}, None


class BxiApiSupportStudentScholarshipsController(http.Controller):

    # -- Scholarship Tracking ---------------------------------------------------

    @http.route(BASE, type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def tracker(self, student_id=None, q=None, category=None, status=None, sort='deadline', **kwargs):
        """The Scholarship Tracking screen: totals, the student's
        applications, upcoming deadlines and tips. Filters on the list: `q`
        (name), `category`, `status` (in_progress, pending, approved,
        rejected); `sort`: deadline (default), amount, recent or name.
        total_amount adds approved and pending applications, a yearly award
        counted once."""
        student, error = _student(student_id)
        if error:
            return error
        limit, offset, error = parse_pagination(kwargs)
        if error:
            return error
        if category and category not in dict(CATEGORIES):
            return api_error('category must be one of %s.' % ', '.join(dict(CATEGORIES)), status=400,
                             code='invalid_category')
        if status and status not in STATUSES:
            return api_error('status must be one of %s.' % ', '.join(STATUSES), status=400, code='invalid_status')
        if sort not in SORTS:
            return api_error('sort must be one of %s.' % ', '.join(SORTS), status=400, code='invalid_sort')
        everything = request.env['bxi.student.scholarship'].sudo().search(_visible_domain(student), order='id desc')
        currency = request.env.company.sudo().currency_id
        today = _today()

        def in_company_currency(scholarship):
            return (scholarship.currency_id or currency)._convert(
                scholarship.award_amount, currency, scholarship.company_id or request.env.company, today)

        counted = everything.filtered(lambda s: s.approval_status in ('approved', 'pending'))
        rows = everything
        if q and q.strip():
            text = q.strip().lower()
            rows = rows.filtered(lambda s: any(text in (value or '').lower() for value in (
                s.program_id.name or _type(s)['label'], s.program_id.subtitle, s.name)))
        if category:
            rows = rows.filtered(lambda s: s.program_id.category == category)
        if status:
            rows = rows.filtered(lambda s: s.approval_status == STATUSES[status][0])
        keys = {
            # Open ones first, soonest deadline on top.
            'deadline': lambda s: (s.approval_status in ('approved', 'rejected'), not s.program_id.deadline_date,
                                   s.program_id.deadline_date or today, -s.id),
            'amount': lambda s: (-in_company_currency(s), -s.id),
            'recent': lambda s: -s.id,
            'name': lambda s: ((s.program_id.name or _type(s)['label']).lower(), -s.id),
        }
        rows = rows.sorted(keys[sort])
        enrollment = running_enrollment(student)
        return api_response({
            'student': {'id': student.id, 'name': student.name, 'class': ref(enrollment.course_id),
                        'section': ref(enrollment.batch_id)},
            'summary': {
                'total_applications': len(everything),
                'approved': len(everything.filtered(lambda s: s.approval_status == 'approved')),
                'in_progress': len(everything.filtered(lambda s: s.approval_status in ('draft', 'pending'))),
                'rejected': len(everything.filtered(lambda s: s.approval_status == 'rejected')),
                'total_amount': sum(in_company_currency(s) for s in counted),
                'currency': _currency(currency),
            },
            'scholarships': [_card(s) for s in rows[offset:offset + limit]],
            'upcoming_deadlines': _upcoming_deadlines(student, _open_programs(student)),
            'tips': _tips(),
            'filters': {
                'categories': [{'key': key, 'label': label} for key, label in CATEGORIES],
                'statuses': [{'key': key, 'label': label} for key, (_odoo, label) in STATUSES.items()],
                'sorts': list(SORTS),
            },
            'export_url': '%s/export' % BASE if everything else None,
        }, meta={'total': len(rows), 'limit': limit, 'offset': offset})

    @http.route(BASE + '/export', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def export(self, student_id=None, **kwargs):
        """"Export Report": the student's applications as a PDF."""
        student, error = _student(student_id)
        if error:
            return error
        scholarships = request.env['bxi.student.scholarship'].sudo().search(_visible_domain(student), order='id desc')
        if not scholarships:
            return api_error('There are no scholarship applications yet.', status=404, code='no_applications')
        pdf, _type_ = request.env['ir.actions.report'].sudo()._render_qweb_pdf(
            'bxi_school_scholarship.action_report_scholarship_tracker', scholarships.ids)
        return api_file_response(pdf, 'Scholarships - %s.pdf' % student.name)

    # -- programs and resources -------------------------------------------------

    @http.route(BASE + '/programs', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def programs(self, student_id=None, q=None, category=None, can_apply=None, **kwargs):
        """"Find New Scholarships": the programs for the student's class.
        `can_apply=1` keeps the ones they can start now; `q`, `category`."""
        student, error = _student(student_id)
        if error:
            return error
        limit, offset, error = parse_pagination(kwargs)
        if error:
            return error
        if category and category not in dict(CATEGORIES):
            return api_error('category must be one of %s.' % ', '.join(dict(CATEGORIES)), status=400,
                             code='invalid_category')
        programs = _open_programs(student)
        if q and q.strip():
            text = q.strip().lower()
            programs = programs.filtered(
                lambda p: any(text in (value or '').lower() for value in (p.name, p.subtitle, p.description)))
        if category:
            programs = programs.filtered(lambda p: p.category == category)
        rows = [_program_dict(p, student) for p in programs]
        if can_apply in ('1', 'true', 'True'):
            rows = [row for row in rows if row['can_apply']]
        return api_response({'programs': rows[offset:offset + limit]},
                            meta={'total': len(rows), 'limit': limit, 'offset': offset})

    @http.route(BASE + '/programs/<int:program_id>', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def program(self, program_id, student_id=None, **kwargs):
        """"View Requirements": a program of the student's class, or one
        they already applied for."""
        student, error = _student(student_id)
        if error:
            return error
        program = _open_programs(student).filtered(lambda p: p.id == program_id)
        if not program:
            program = request.env['bxi.student.scholarship'].sudo().search(
                _visible_domain(student) & Domain('program_id', '=', program_id), limit=1).program_id
        if not program:
            return api_error('Scholarship program not found.', status=404, code='not_found')
        return api_response(dict(_program_dict(program, student, detail=True),
                                 resources=self._resources(student, program)))

    @http.route(BASE + '/resources', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def resources(self, student_id=None, **kwargs):
        """"View Resources": guides and links, general ones and those of
        the student's programs. A file opens without a login for an hour."""
        student, error = _student(student_id)
        if error:
            return error
        return api_response({'resources': self._resources(student)})

    def _resource_domain(self, student):
        programs = _open_programs(student) | request.env['bxi.student.scholarship'].sudo().search(
            _visible_domain(student)).program_id
        return [('company_id', 'in', [False, request.env.company.id]),
                '|', ('program_id', '=', False), ('program_id', 'in', programs.ids)]

    def _resources(self, student, program=None):
        domain = self._resource_domain(student)
        if program:
            domain = [('program_id', 'in', [False, program.id])] + domain
        result = []
        for resource in request.env['bxi.scholarship.resource'].sudo().search(domain):
            row = {'id': resource.id, 'name': resource.name, 'description': resource.description or None,
                   'program': ref(resource.program_id), 'url': resource.url or None, 'file': None}
            if resource.file:
                row['file'] = dict({'name': resource.file_name or resource.name}, **signed_link(
                    LINK_SCOPE, '%s/files/resource/%s' % (BASE[1:], resource.id), student, 'resource', resource.id))
            result.append(row)
        return result

    # -- Scholarship Details ----------------------------------------------------

    @http.route(BASE + '/<int:scholarship_id>', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def details(self, scholarship_id, **kwargs):
        """The Scholarship Details screen (View Details, View Application,
        Check Status, Continue Application)."""
        scholarship, error = _application(scholarship_id)
        if error:
            return error
        return api_response(_detail(scholarship))

    @http.route(BASE + '/<int:scholarship_id>/award-letter', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def award_letter(self, scholarship_id, **kwargs):
        """"Download Award Letter" (PDF), once approved."""
        scholarship, error = _application(scholarship_id)
        if error:
            return error
        if scholarship.approval_status != 'approved':
            return api_error('There is no award letter: this scholarship is not approved.', status=404,
                             code='not_approved')
        pdf, _type_ = request.env['ir.actions.report'].sudo()._render_qweb_pdf(
            'bxi_school_scholarship.action_report_award_letter', scholarship.ids)
        return api_file_response(pdf, 'Award Letter - %s.pdf' % scholarship.name.replace('/', '-'))

    @http.route(BASE + '/files/<any("document", "resource", "answer"):kind>/<int:file_id>', type='http', auth='public',
                methods=['GET'], csrf=False)
    def open_file(self, kind, file_id, token=None, download=None, **kwargs):
        """The file behind a view_url / download_url (no login header):
        403 invalid_link or link_expired, 404 once access is gone."""
        gone = api_error('File not found.', status=404, code='not_found')
        student, error = open_link(LINK_SCOPE, token, kind, file_id, gone, allow=can_see_scholarships)
        if error:
            return error
        if kind == 'document':
            document = request.env['bxi.student.scholarship.document'].sudo().search([
                ('id', '=', file_id), ('scholarship_id.student_id', '=', student.id)], limit=1)
            return send_attachment(document.attachment_id, download) if document else gone
        if kind == 'answer':
            answer = request.env['bxi.student.scholarship.answer'].sudo().search([
                ('attachment_ids', 'in', [file_id]), ('scholarship_id.student_id', '=', student.id)], limit=1)
            attachment = answer.attachment_ids.filtered(lambda a: a.id == file_id)
            return send_attachment(attachment, download) if attachment else gone
        resource = request.env['bxi.scholarship.resource'].sudo().search(
            [('id', '=', file_id)] + self._resource_domain(student), limit=1)
        if not resource.file:
            return gone
        stream = request.env['ir.binary'].sudo()._get_stream_from(
            resource, 'file', filename=resource.file_name or resource.name)
        return send_stream(stream, download)

    # -- applying (the family) --------------------------------------------------

    @http.route(BASE, type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def start(self, **kwargs):
        """Start an application: {"program_id", "student_id" (a parent of
        several children), "essay"?}. It stays a draft until submitted."""
        payload = json_body()
        if not isinstance(payload, dict):
            return api_error('Send a JSON object.', status=400, code='invalid_payload')
        student, error = _own_student(payload.get('student_id'))
        if error:
            return error
        if not payload.get('program_id'):
            return api_error('program_id is required.', status=400, code='missing_program_id')
        program_id, error = parse_int(payload['program_id'], 'program_id')
        if error:
            return error
        vals, error = _essay(payload)
        if error:
            return error
        env = request.env
        program = env['bxi.scholarship.program'].sudo().search([
            ('id', '=', program_id), ('is_published', '=', True),
            ('company_id', 'in', [False, env.company.id])], limit=1)
        if not program:
            return api_error('Scholarship program not found.', status=404, code='not_found')
        refused = program._apply_error(student, running_enrollment(student).course_id)
        if refused:
            return api_error(refused[1], status=409 if refused[0] == 'already_applied' else 400, code=refused[0])
        today, year = _today(), program._application_year()
        # Amounts and the validity come from the program and the school
        # year; the office settles them when it approves.
        vals.update({
            'student_id': student.id, 'program_id': program.id, 'scholarship_type': program.scholarship_type,
            'academic_year_id': year.id, 'origin': 'family', 'applicant_user_id': env.user.id,
            'coverage_type': program.default_coverage_type or 'percentage',
            'coverage_percentage': program.default_coverage_percentage,
            'fixed_amount': program.default_fixed_amount,
            'max_amount_limit': program.default_max_amount_limit,
            'valid_from': today, 'valid_until': max(year.end_date, today + timedelta(days=1)),
            'company_id': program.company_id.id or env.company.id,
            'currency_id': program.currency_id.id or env.company.currency_id.id,
        })
        try:
            with mute_logger('odoo.sql_db'), env.cr.savepoint():
                scholarship = env['bxi.student.scholarship'].sudo().create(vals)
                scholarship._bxi_prefill_form()
        except psycopg2.errors.UniqueViolation:
            # A second tap on Apply, a moment after the first.
            return api_error('There is already an application for this scholarship.', status=409,
                             code='already_applied')
        except UserError as exc:
            return model_error(exc)
        return api_response(_detail(scholarship), status=201)

    @http.route(BASE + '/<int:scholarship_id>/update', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def update(self, scholarship_id, **kwargs):
        """Continue Application: save the essay, {"essay"}. Drafts only."""
        payload = json_body()
        if not isinstance(payload, dict):
            return api_error('Send a JSON object.', status=400, code='invalid_payload')
        scholarship, error = _application(scholarship_id, own=True, draft=True)
        if error:
            return error
        vals, error = _essay(payload)
        if error:
            return error
        if vals:
            _done, error = atomic(lambda: scholarship.write(vals))
            if error:
                return error
        return api_response(_detail(scholarship))

    @http.route(BASE + '/<int:scholarship_id>/documents', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def add_documents(self, scholarship_id, **kwargs):
        """Upload files to a draft: multipart/form-data, or JSON
        {"attachments": [{"name", "data" (base64)}]}, with "requirement_id"
        (a document slot of the form: its file types, size and number of
        files apply) or, for older apps, "doc_type" (income_certificate,
        marksheet, recommendation or other: images and PDFs, 5 MB each, at
        most 10 on one application)."""
        scholarship, error = _application(scholarship_id, own=True, draft=True)
        if error:
            return error
        slots = scholarship.program_id.document_requirement_ids
        payload, files, error = parse_request(max_bytes=max(slots.mapped('max_mb') + [5]) * MB)
        if error:
            return error
        slot, doc_type, error = self._slot_of(scholarship, payload)
        if error:
            return error
        if not files:
            return api_error('Send at least one file.', status=400, code='missing_files')
        checked, error = self._checked_uploads(scholarship, slot, doc_type, files)
        if error:
            return error

        def add():
            attachments = request.env['ir.attachment'].sudo().create([{
                'name': file['name'], 'raw': file['content'], 'mimetype': file['mimetype']} for file in checked])
            request.env['bxi.student.scholarship.document'].sudo().create([{
                'scholarship_id': scholarship.id, 'doc_type': doc_type, 'attachment_id': attachment.id,
                'requirement_id': slot.id or False} for attachment in attachments])

        _done, error = atomic(add)
        if error:
            return error
        return api_response(_detail(scholarship), status=201)

    def _slot_of(self, scholarship, payload):
        """(slot, doc_type, error) of an upload."""
        slots = scholarship.program_id.document_requirement_ids
        Slot = request.env['bxi.scholarship.document.requirement']
        if payload.get('requirement_id'):
            requirement_id, error = parse_int(payload['requirement_id'], 'requirement_id')
            if error:
                return None, None, error
            slot = slots.filtered(lambda s: s.id == requirement_id)
            if not slot:
                return None, None, api_error('This document is not asked by the application.', status=400,
                                             code='invalid_requirement_id')
            return slot, slot.legacy_doc_type or 'other', None
        doc_type = payload.get('doc_type') or 'other'
        if doc_type not in DOCUMENT_TYPES:
            return None, None, api_error('doc_type must be one of %s.' % ', '.join(DOCUMENT_TYPES), status=400,
                                         code='invalid_doc_type')
        slot = slots.filtered(lambda s: s.legacy_doc_type == doc_type)[:1] if doc_type != 'other' else Slot
        return slot, doc_type, None

    def _checked_uploads(self, scholarship, slot, doc_type, files, replacing=None):
        documents = scholarship.application_document_ids - (replacing or scholarship.application_document_ids.browse())
        if slot:
            if len(documents.filtered(lambda d: d.requirement_id == slot)) + len(files) > slot.max_files:
                return None, api_error('%s takes %s file(s) at most.' % (slot.name, slot.max_files), status=400,
                                       code='too_many_files')
        elif len(documents) + len(files) > MAX_DOCUMENTS:
            return None, api_error('At most %s files on one application.' % MAX_DOCUMENTS, status=400,
                                   code='too_many_files')
        checked = []
        for index, file in enumerate(files):
            if slot:
                file, error = check_upload(file, accepted_types(slot.file_types), slot.max_mb, slot.name, index)
            else:
                # The type is read from the content, never from the name.
                if len(file['content']) > MAX_DOCUMENT_BYTES:
                    return None, api_error('Each file must be 5 MB or smaller.', status=413, code='file_too_large')
                file, error = _checked_file(file, doc_type, index)
            if error:
                return None, error
            checked.append(file)
        return checked, None

    @http.route(BASE + '/<int:scholarship_id>/documents/<int:document_id>/replace', type='http', auth='public',
                methods=['POST'], csrf=False)
    @require_auth
    def replace_document(self, scholarship_id, document_id, **kwargs):
        """The pencil of an uploaded file: one new file in its place, with
        the same rules as its slot."""
        scholarship, error = _application(scholarship_id, own=True, draft=True)
        if error:
            return error
        document = scholarship.application_document_ids.filtered(lambda d: d.id == document_id)
        if not document:
            return api_error('Document not found.', status=404, code='not_found')
        slot = document.requirement_id
        payload, files, error = parse_request(max_bytes=(slot.max_mb if slot else 5) * MB)
        if error:
            return error
        if len(files) != 1:
            return api_error('Send exactly one file.', status=400, code='missing_files')
        checked, error = self._checked_uploads(scholarship, slot, document.doc_type, files, replacing=document)
        if error:
            return error

        def replace():
            old = document.attachment_id
            new = request.env['ir.attachment'].sudo().create({
                'name': checked[0]['name'], 'raw': checked[0]['content'], 'mimetype': checked[0]['mimetype'],
                'res_model': document._name, 'res_id': document.id})
            document.sudo().attachment_id = new
            old.sudo().unlink()

        _done, error = atomic(replace)
        if error:
            return error
        return api_response(self._form(scholarship))

    # -- Continue Application: the form ---------------------------------------------

    def _form(self, scholarship):
        data = form_dict(scholarship)
        program, student = scholarship.program_id, scholarship.student_id
        status = STATUS_OF[scholarship.approval_status]
        draft = status == 'in_progress'
        refused = program._apply_error(student, running_enrollment(student).course_id, submitting=True) \
            if program and draft else None
        data.update({
            'status': status,
            'status_label': STATUSES[status][1],
            'deadline': _deadline(program, status),
            'editable': draft and student in school_context(request.env)['students'],
            'can_submit': draft and not data['missing'] and not refused,
            'cannot_submit_reason': {'code': refused[0], 'message': refused[1]} if refused else None,
        })
        return data

    @http.route(BASE + '/<int:scholarship_id>/application', type='http', auth='public', methods=['GET'],
                csrf=False)
    @require_auth
    def application_form(self, scholarship_id, **kwargs):
        """Continue Application: the whole form - progress and the status of
        each section, personal and academic details (pre-filled when the
        application started), document slots, the essay and the program's
        questions with what was answered, what is still missing and whether
        it can be submitted."""
        scholarship, error = _application(scholarship_id)
        if error:
            return error
        return api_response(self._form(scholarship))

    @http.route(BASE + '/<int:scholarship_id>/application', type='http', auth='public', methods=['POST'],
                csrf=False)
    @require_auth
    def save_application(self, scholarship_id, **kwargs):
        """Save as Draft / Save & Continue: any of {"personal": {first_name,
        last_name, email, phone, birth_date, address}, "academic": {school,
        stream, class, passing_year, result, result_scale, test_score,
        achievements}, "answers": {"<question_id>": value}, "essay"}. Keys
        not sent keep their value; null or "" clears one. A draft may be
        half done: maximum words are checked now, minimum words on submit.
        A choice is sent as its option id, an amount as a number."""
        payload = json_body()
        if not isinstance(payload, dict):
            return api_error('Send a JSON object.', status=400, code='invalid_payload')
        scholarship, error = _application(scholarship_id, own=True, draft=True)
        if error:
            return error
        essay, error = _essay(payload)
        if error:
            return error
        vals, answers, error = parse_form(scholarship, {k: v for k, v in payload.items() if k != 'essay'})
        if error:
            return error
        vals.update(essay)
        _done, error = atomic(lambda: apply_form(scholarship, vals, answers))
        if error:
            return error
        return api_response(self._form(scholarship))

    def _file_question(self, scholarship, question_id):
        question = scholarship.program_id.question_ids.filtered(
            lambda q: q.id == question_id and q.active and q.question_type == 'file')
        if not question:
            return None, api_error('Question not found.', status=404, code='not_found')
        return question, None

    @http.route(BASE + '/<int:scholarship_id>/answers/<int:question_id>/files', type='http', auth='public',
                methods=['POST'], csrf=False)
    @require_auth
    def add_answer_files(self, scholarship_id, question_id, **kwargs):
        """Files for a file question (e.g. Supporting Materials): multipart
        or JSON "attachments", in its file types and size."""
        scholarship, error = _application(scholarship_id, own=True, draft=True)
        if error:
            return error
        question, error = self._file_question(scholarship, question_id)
        if error:
            return error
        _payload, files, error = parse_request(max_bytes=question.max_mb * MB)
        if error:
            return error
        if not files:
            return api_error('Send at least one file.', status=400, code='missing_files')
        answer = scholarship.answer_ids.filtered(lambda a: a.question_id == question)
        if len(answer.attachment_ids) + len(files) > question.max_files:
            return api_error('%s takes %s file(s) at most.' % (question.name, question.max_files), status=400,
                             code='too_many_files')
        checked = []
        for index, file in enumerate(files):
            file, error = check_upload(file, accepted_types(question.file_types), question.max_mb, question.name,
                                       index)
            if error:
                return error
            checked.append(file)

        def add():
            row = answer or request.env['bxi.student.scholarship.answer'].sudo().create(
                {'scholarship_id': scholarship.id, 'question_id': question.id})
            attachments = request.env['ir.attachment'].sudo().create([{
                'name': file['name'], 'raw': file['content'], 'mimetype': file['mimetype'],
                'res_model': row._name, 'res_id': row.id} for file in checked])
            row.attachment_ids = [(4, attachment.id) for attachment in attachments]

        _done, error = atomic(add)
        if error:
            return error
        return api_response(self._form(scholarship), status=201)

    @http.route(BASE + '/<int:scholarship_id>/answers/<int:question_id>/files/<int:file_id>/delete', type='http',
                auth='public', methods=['POST'], csrf=False)
    @require_auth
    def delete_answer_file(self, scholarship_id, question_id, file_id, **kwargs):
        scholarship, error = _application(scholarship_id, own=True, draft=True)
        if error:
            return error
        question, error = self._file_question(scholarship, question_id)
        if error:
            return error
        answer = scholarship.answer_ids.filtered(lambda a: a.question_id == question)
        attachment = answer.attachment_ids.filtered(lambda a: a.id == file_id)
        if not attachment:
            return api_error('File not found.', status=404, code='not_found')

        def remove():
            answer.attachment_ids = [(3, attachment.id)]
            attachment.sudo().unlink()
            if not answer.attachment_ids:
                answer.unlink()

        _done, error = atomic(remove)
        if error:
            return error
        return api_response(self._form(scholarship))

    @http.route(BASE + '/<int:scholarship_id>/documents/<int:document_id>/delete', type='http', auth='public',
                methods=['POST'], csrf=False)
    @require_auth
    def delete_document(self, scholarship_id, document_id, **kwargs):
        scholarship, error = _application(scholarship_id, own=True, draft=True)
        if error:
            return error
        document = scholarship.application_document_ids.filtered(lambda d: d.id == document_id)
        if not document:
            return api_error('Document not found.', status=404, code='not_found')
        document.unlink()
        return api_response(_detail(scholarship))

    @http.route(BASE + '/<int:scholarship_id>/submit', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def submit(self, scholarship_id, **kwargs):
        """Hand the application in: everything required present, before the
        deadline. It cannot be changed afterwards."""
        scholarship, error = _application(scholarship_id, own=True, draft=True)
        if error:
            return error
        missing = form_dict(scholarship)['missing']
        if missing:
            return request.make_json_response({'success': False, 'error': {
                'message': 'Complete all required sections before submitting.', 'code': 'incomplete',
                'missing': missing}}, status=400)
        student = scholarship.student_id
        refused = scholarship.program_id._apply_error(student, running_enrollment(student).course_id, submitting=True)
        if refused:
            return api_error(refused[1], status=400, code=refused[0])
        _done, error = atomic(scholarship.action_submit)
        if error:
            return error
        return api_response(_detail(scholarship))
