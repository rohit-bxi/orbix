# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""The student app's Health Report: measurements, lab results, vaccinations
and medical history. Only the student, their parents and the health staff
see it - not teachers or other office staff. Clinic visits, checkup
remarks, insurance and the staff's medical notes are never part of it."""
from datetime import timedelta

from odoo import _, fields, http
from odoo.http import request

from odoo.addons.bxi_api.controllers.auth import api_error, api_file_response, api_response, require_auth

from .common import date_str, get_app_student, ref, running_enrollment, school_context
from .health import _is_health_staff

BASE = '/api/v1/student/health-report'
DUE_SOON_DAYS = 30
VACCINE_STATUS = {
    'up_to_date': 'Up to Date', 'due_soon': 'Due Soon', 'overdue': 'Overdue', 'scheduled': 'Scheduled',
}


def can_see_health(env, student):
    return student in school_context(env)['students'] or _is_health_staff(env.user)


def _option(record, field):
    value = record[field]
    return {'key': value, 'label': dict(record._fields[field]._description_selection(record.env))[value]} \
        if value else None


def _lines(text):
    return [line.strip() for line in (text or '').splitlines() if line.strip()]


def _vaccine_row(vaccine, records, today):
    """One card per vaccine: the last dose given and the next one due."""
    given = records.filtered(lambda r: r.state == 'completed').sorted(
        lambda r: (r.date_administered or fields.Date.to_date('1900-01-01'), r.dose_number, r.id))
    last = given[-1:]
    planned = records.filtered(lambda r: r.state in ('scheduled', 'missed') and (
        not last or r.dose_number > last.dose_number))
    due = min([d for d in [last.next_due_date] + [r.scheduled_date or r.next_due_date for r in planned] if d],
              default=None)
    missed = any(r.state == 'missed' for r in planned)
    if missed or (due and due < today):
        status = 'overdue'
    elif due and due <= today + timedelta(days=DUE_SOON_DAYS):
        status = 'due_soon'
    elif last:
        status = 'up_to_date'
    else:
        status = 'scheduled'
    return {
        'vaccine': {'id': vaccine.id, 'name': vaccine.name, 'description': vaccine.description or None},
        'doses_given': len(given), 'doses_required': vaccine.doses_required,
        'last_date': date_str(last.date_administered), 'next_due_date': date_str(due),
        'status': {'key': status, 'label': VACCINE_STATUS[status]},
    }


def _health_report(student):
    """The Health Report (screen and PDF). Figures the school has not
    recorded are null; a health score is only what the nurse or doctor
    gave."""
    today = fields.Date.context_today(student)
    checkups = student.checkup_ids.filtered(lambda c: c.state == 'completed').sorted(
        lambda c: (c.checkup_date, c.id), reverse=True)
    latest = checkups[:1]
    labs = student.lab_result_ids
    lab_date = max(labs.mapped('test_date'), default=None)
    vaccinations = student.vaccination_ids.filtered(lambda v: v.state != 'cancelled')
    allergies = [{'name': a.name, 'severity': _option(a, 'severity'), 'note': a.note or None}
                 for a in student.allergy_ids]
    if not allergies and student.is_allergy:
        # Recorded as plain text, before allergies had their own list.
        allergies = [{'name': name, 'severity': None, 'note': None}
                     for name in _lines(student.allergy) or [_('Allergy on record')]]
    medicines = student.medication_ids.filtered(
        lambda m: (not m.start_date or m.start_date <= today) and (not m.end_date or m.end_date >= today))
    dates = [d for d in checkups.mapped('checkup_date') + labs.mapped('test_date')
             + vaccinations.mapped('date_administered') if d]
    enrollment = running_enrollment(student)
    scored = checkups.filtered('health_score')[:1]
    assessed = checkups.filtered('fitness_status')[:1]
    return {
        'student': {'id': student.id, 'name': student.name, 'class': ref(enrollment.course_id),
                    'section': ref(enrollment.batch_id)},
        'last_updated': date_str(max(dates, default=None)),
        'summary': {
            'health_score': scored.health_score or None,
            'assessments': len(checkups) + len(set(labs.mapped('test_date'))),
            'health_status': _option(assessed, 'fitness_status') if assessed else None,
        },
        'measurements': {
            'date': date_str(latest.checkup_date),
            'height_cm': latest.height_cm or None, 'weight_kg': latest.weight_kg or None,
            'bmi': round(latest.bmi, 1) if latest.bmi else None,
            # Null for most children: adult limits do not fit them.
            'bmi_category': _option(latest, 'bmi_category'),
            'body_fat': latest.body_fat or None,
            'blood_pressure': latest.blood_pressure or None,
            'vision_left': latest.vision_left or None, 'vision_right': latest.vision_right or None,
            'dental_status': _option(latest, 'dental_status'),
        } if latest else None,
        'lab_results': {
            'date': date_str(lab_date),
            'results': [{
                'id': row.id, 'test': row.name, 'result': row.value,
                'reference_range': row.reference_range or None, 'status': _option(row, 'status'),
            } for row in labs.filtered(lambda r: r.test_date == lab_date)],
        } if labs else None,
        'vaccinations': [_vaccine_row(vaccine, vaccinations.filtered(lambda v, t=vaccine: v.vaccine_id == t), today)
                         for vaccine in vaccinations.vaccine_id.sorted('name')],
        'medical_history': {
            'blood_group': student.blood_group or None,
            'allergies': allergies,
            'medications': [{'name': m.name, 'dosage': m.dosage or None, 'since': date_str(m.start_date)}
                            for m in medicines],
            'conditions': _lines(student.chronic_conditions),
            'disabilities': _lines(student.disabilities),
            'dietary_restrictions': _lines(student.dietary_restrictions),
        },
    }


class BxiApiSupportStudentHealthController(http.Controller):

    @http.route(BASE, type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def health_report(self, student_id=None, **kwargs):
        """The Health Report screen; `pdf_url` downloads it."""
        student, error = get_app_student(request.env, student_id, allow=can_see_health)
        if error:
            return error
        data = _health_report(student)
        data['pdf_url'] = '%s/pdf?student_id=%s' % (BASE, student.id)
        return api_response(data)

    @http.route(BASE + '/pdf', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def health_report_pdf(self, student_id=None, **kwargs):
        """Download the Health Report as a PDF: the same people as the
        screen (the student, their parents and the health staff)."""
        env = request.env
        student, error = get_app_student(env, student_id, allow=can_see_health)
        if error:
            return error
        report = _health_report(student)
        if not report['last_updated'] and not any(report['medical_history'].values()):
            return api_error('The school has not recorded any health details yet.', status=404,
                             code='no_health_records')
        pdf, _type = env['ir.actions.report'].sudo()._render_qweb_pdf(
            'bxi_api_support.action_report_health_report', student.ids, data={'report': report})
        return api_file_response(pdf, 'Health Report - %s.pdf' % student.name)
