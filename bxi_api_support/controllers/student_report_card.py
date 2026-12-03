# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""The student app's Academic Report Card: the year's published results, its
PDF, the teachers' remarks and "Schedule Parent Teacher Meeting"."""
import psycopg2

from odoo import fields, http
from odoo.exceptions import UserError
from odoo.http import request
from odoo.tools import mute_logger

from odoo.addons.bxi_academic_management.models.student_remark import MAX_REMARK
from odoo.addons.bxi_api.controllers.auth import (
    api_error, api_file_response, api_response, model_error, require_auth,
)

from .common import (
    atomic, can_view_student, check_selection, date_str, get_app_student, json_body, parse_date, ref, resolve_record,
    running_enrollment, school_context, teacher_permission,
)

BASE = '/api/v1/student/report-card'
MAX_REASON = 1000
MEETING_STAFF_GROUPS = ('bxi_academic_management.group_academic_coordinator',
                        'bxi_academic_management.group_academic_manager', 'base.group_system')


def _current_year(env):
    today = fields.Date.context_today(env['op.academic.year'])
    return env['op.academic.year'].sudo().search(
        [('start_date', '<=', today), ('end_date', '>=', today), ('company_id', 'in', [False, env.company.id])],
        order='start_date desc', limit=1)


def _year(env, academic_year_id):
    """The year asked for, else the running one (empty when none)."""
    year, error = resolve_record(env, 'op.academic.year', academic_year_id, 'academic_year_id')
    return (None, error) if error else (year or _current_year(env), None)


def _header(student):
    enrollment = running_enrollment(student)
    return {'id': student.id, 'name': student.name, 'class': ref(enrollment.course_id),
            'section': ref(enrollment.batch_id), 'roll_number': enrollment.roll_number or None}


def _section_teachers(env, student):
    """{teacher: subjects} of the student's section, class teacher first."""
    batch = running_enrollment(student).batch_id
    result = {}
    if not batch:
        return result
    if batch.class_teacher_id:
        result[batch.class_teacher_id] = env['op.subject'].sudo()
    for line in env['bxi.timetable.line'].sudo().search([
            ('timetable_id.batch_id', '=', batch.id), ('teacher_id', '!=', False)]):
        result[line.teacher_id] = result.get(line.teacher_id, env['op.subject'].sudo()) | line.subject_id
    for teacher in env['op.faculty'].sudo().search([('assigned_batch_ids', 'in', batch.ids)]):
        result.setdefault(teacher, env['op.subject'].sudo())
    return result


def _teaches(env, faculty, student, subject):
    """Whether this teacher may write about the student - in `subject`, or
    in general when empty."""
    enrollment = running_enrollment(student)
    teachers = _section_teachers(env, student)
    if faculty not in teachers:
        return False
    if not subject or enrollment.batch_id.class_teacher_id == faculty:
        return True
    return subject in teachers[faculty] or subject in faculty.faculty_subject_ids or bool(
        env['bxi.subject.mapping'].sudo().search_count([
            ('teacher_id', '=', faculty.id), ('subject_id', '=', subject.id),
            ('class_id', '=', enrollment.course_id.id)], limit=1))


def _remark_dict(remark):
    return {'id': remark.id, 'remark': remark.remark, 'teacher': ref(remark.faculty_id),
            'subject': ref(remark.subject_id), 'academic_year': ref(remark.academic_year_id),
            'date': date_str(remark.remark_date)}


def _request_dict(meeting):
    def option(field):
        return {'key': meeting[field], 'label': dict(meeting._fields[field].selection)[meeting[field]]} \
            if meeting[field] else None
    return {
        'id': meeting.id, 'student': ref(meeting.student_id), 'teacher': ref(meeting.teacher_id),
        'subject': ref(meeting.subject_id), 'reason': meeting.reason or None,
        'preferred_date': date_str(meeting.preferred_date), 'preferred_time': option('preferred_time'),
        'status': option('state'), 'meeting_datetime': date_str(meeting.meeting_datetime),
        'venue': meeting.venue or None, 'reply': meeting.reply or None, 'requested_at': date_str(meeting.create_date),
    }


def _can_see_requests(env, student):
    return student in school_context(env)['students'] or any(env.user.has_group(g) for g in MEETING_STAFF_GROUPS)


class BxiApiSupportStudentReportCardController(http.Controller):

    @http.route(BASE, type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def report_card(self, student_id=None, academic_year_id=None, **kwargs):
        """The Academic Report Card screen of one school year
        (`academic_year_id`; default: the running one). Published results
        only. The class percentile is null for a section of fewer than 10
        students with results; GPA is null until the school sets grade
        points."""
        env = request.env
        student, error = get_app_student(env, student_id)
        if error:
            return error
        year, error = _year(env, academic_year_id)
        if error:
            return error
        data = student._bxi_report_card(year)
        data.update({
            'student': _header(student),
            'academic_year': ref(year),
            'academic_years': [ref(y) for y in env['op.academic.year'].sudo().search(
                [('company_id', 'in', [False, env.company.id])], order='start_date desc')],
            'pdf_url': '%s/pdf?student_id=%s%s' % (
                BASE, student.id, '&academic_year_id=%s' % year.id if year else ''),
            'can_request_meeting': student in school_context(env)['parent'].student_ids,
        })
        return api_response(data)

    @http.route(BASE + '/pdf', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def report_card_pdf(self, student_id=None, academic_year_id=None, **kwargs):
        """Download Report, Print Report and Export to PDF."""
        env = request.env
        student, error = get_app_student(env, student_id)
        if error:
            return error
        year, error = _year(env, academic_year_id)
        if error:
            return error
        card = student._bxi_report_card(year)
        if not card['subjects']:
            return api_error('There are no published results yet.', status=404, code='no_results')
        pdf, _type = env['ir.actions.report'].sudo()._render_qweb_pdf(
            'bxi_api_support.action_report_report_card', student.ids,
            data={'card': card, 'header': _header(student), 'year_name': year.name or ''})
        return api_file_response(pdf, 'Report Card - %s.pdf' % student.name)

    @http.route(BASE + '/remarks', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    @teacher_permission('reports')
    def write_remark(self, **kwargs):
        """A teacher's remark: {"student_id", "remark", "subject_id"? (empty
        = general), "academic_year_id"?}. Sending it again changes it; an
        empty remark removes it. Only teachers of the student's section, and
        only for a subject they teach (the class teacher: any)."""
        env = request.env
        payload = json_body()
        if not isinstance(payload, dict):
            return api_error('Send a JSON object.', status=400, code='invalid_payload')
        faculty = school_context(env)['faculty']
        if not faculty:
            return api_error('Only a teacher can write a remark.', status=403, code='forbidden')
        student, error = get_app_student(env, payload.get('student_id') or None, allow=can_view_student)
        if error:
            return error
        subject, error = resolve_record(env, 'op.subject', payload.get('subject_id'), 'subject_id')
        if error:
            return error
        if not _teaches(env, faculty, student, subject):
            return api_error('You do not teach this student%s.' % (' this subject' if subject else ''), status=403,
                             code='forbidden')
        year, error = _year(env, payload.get('academic_year_id'))
        if error:
            return error
        if not year:
            return api_error('The school has not set up the current academic year.', status=400,
                             code='no_academic_year')
        text = payload.get('remark')
        if text is not None and not isinstance(text, str):
            return api_error('remark must be text.', status=400, code='invalid_remark')
        text = (text or '').strip()
        if len(text) > MAX_REMARK:
            return api_error('A remark is limited to %s characters.' % MAX_REMARK, status=400, code='remark_too_long')
        Remark = env['bxi.student.remark'].sudo()
        remark = Remark.search([
            ('student_id', '=', student.id), ('faculty_id', '=', faculty.id),
            ('subject_id', '=', subject.id or False), ('academic_year_id', '=', year.id)], limit=1)
        if not text:
            if not remark:
                return api_error('remark is required.', status=400, code='missing_remark')
            remark_id = remark.id
            remark.unlink()
            return api_response({'id': remark_id, 'deleted': True})
        vals = {'remark': text, 'remark_date': fields.Date.context_today(Remark)}
        if remark:
            _done, error = atomic(lambda: remark.write(vals))
        else:
            remark, error = atomic(lambda: Remark.create(dict(
                vals, student_id=student.id, faculty_id=faculty.id, subject_id=subject.id or False,
                academic_year_id=year.id)))
        if error:
            return error
        return api_response(_remark_dict(remark), status=201)

    # -- Schedule Parent Teacher Meeting ------------------------------------------

    @http.route('/api/v1/student/meeting-requests', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def meeting_requests(self, student_id=None, **kwargs):
        """The student's meeting requests, and the teachers a parent may
        ask: the class teacher first."""
        env = request.env
        student, error = get_app_student(env, student_id, allow=_can_see_requests)
        if error:
            return error
        class_teacher = running_enrollment(student).batch_id.class_teacher_id
        return api_response({
            'requests': [_request_dict(m) for m in env['bxi.ptm.request'].sudo().search(
                [('student_id', '=', student.id)])],
            'teachers': [{
                'id': teacher.id, 'name': teacher.name, 'is_class_teacher': teacher == class_teacher,
                'subjects': [ref(s) for s in subjects],
            } for teacher, subjects in _section_teachers(env, student).items()],
            'can_request': student in school_context(env)['parent'].student_ids,
        })

    @http.route('/api/v1/student/meeting-requests', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def ask_meeting(self, **kwargs):
        """A parent asks for a meeting: {"student_id", "teacher_id"?
        (default: the class teacher), "subject_id"?, "reason"?,
        "preferred_date"?, "preferred_time"? (morning, afternoon or
        evening)}. The school confirms the time in Odoo."""
        env = request.env
        payload = json_body()
        if not isinstance(payload, dict):
            return api_error('Send a JSON object.', status=400, code='invalid_payload')
        student, error = get_app_student(env, payload.get('student_id') or None, allow=_can_see_requests)
        if error:
            return error
        parent = school_context(env)['parent']
        if student not in parent.student_ids:
            return api_error('Only a parent can ask for a meeting.', status=403, code='parents_only')
        teachers = _section_teachers(env, student)
        teacher, error = resolve_record(env, 'op.faculty', payload.get('teacher_id'), 'teacher_id')
        if error:
            return error
        teacher = teacher or running_enrollment(student).batch_id.class_teacher_id
        if not teacher:
            return api_error('teacher_id is required.', status=400, code='missing_teacher_id')
        if teacher not in teachers:
            return api_error('This teacher does not teach the student.', status=400, code='invalid_teacher_id')
        subject, error = resolve_record(env, 'op.subject', payload.get('subject_id'), 'subject_id')
        if error:
            return error
        if subject and subject not in teachers[teacher]:
            return api_error('This teacher does not teach the student that subject.', status=400,
                             code='invalid_subject_id')
        reason = payload.get('reason') or ''
        if not isinstance(reason, str) or len(reason) > MAX_REASON:
            return api_error('reason must be text of at most %s characters.' % MAX_REASON, status=400,
                             code='invalid_reason')
        date = None
        if payload.get('preferred_date'):
            date, error = parse_date(payload['preferred_date'], 'preferred_date')
            if error:
                return error
            if date < fields.Date.context_today(student):
                return api_error('preferred_date is in the past.', status=400, code='invalid_preferred_date')
        Meeting = env['bxi.ptm.request'].sudo()
        if payload.get('preferred_time'):
            error = check_selection(Meeting, 'preferred_time', payload['preferred_time'])
            if error:
                return error
        try:
            with mute_logger('odoo.sql_db'), env.cr.savepoint():
                meeting = Meeting.create({
                    'student_id': student.id, 'parent_id': parent.id, 'requested_by': env.user.id,
                    'teacher_id': teacher.id, 'subject_id': subject.id or False, 'reason': reason.strip() or False,
                    'preferred_date': date or False, 'preferred_time': payload.get('preferred_time') or False,
                    'company_id': env.company.id,
                })
        except psycopg2.errors.UniqueViolation:
            return api_error('There is already an open request for this teacher.', status=409,
                             code='already_requested')
        except UserError as exc:
            return model_error(exc)
        return api_response(_request_dict(meeting), status=201)
