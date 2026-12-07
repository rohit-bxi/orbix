# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
from datetime import datetime, time

import pytz

from odoo import fields, http
from odoo.http import request

from odoo.addons.bxi_api.controllers.auth import api_error, api_response, call_action, parse_int, require_auth

from .academic_admin import _school_tz
from .common import (
    atomic, get_own_faculty, get_own_student_ids, parse_date, parse_ids, parse_pagination, resolve_record,
    resolve_teacher_for_create, safe_create, teacher_permission, json_body,
)
from .planner_fields import online_test_extra, online_test_vals

COORDINATOR_GROUP = 'bxi_academic_management.group_academic_coordinator'
MANAGER_GROUP = 'bxi_academic_management.group_academic_manager'


def _is_coordinator_or_manager(user):
    return user.has_group(COORDINATOR_GROUP) or user.has_group(MANAGER_GROUP)


def _can_view_session(env, session):
    """Coordinators/managers, the session's or the exam's teacher, and the
    family of a student sitting it - the same people the lists show it to."""
    user = env.user
    if _is_coordinator_or_manager(user) or user in (session.teacher_id.user_id | session.exam_id.teacher_id.user_id):
        return True
    return bool(set(session.student_ids.ids) & set(get_own_student_ids(env)))


def _can_view_exam(env, exam):
    user = env.user
    if _is_coordinator_or_manager(user) or exam.teacher_id.user_id == user:
        return True
    sessions = env['bxi.assessment.session'].sudo().search([('exam_id', '=', exam.id)])
    return any(_can_view_session(env, session) for session in sessions)


def _exam_dict(exam):
    return {
        'id': exam.id,
        'name': exam.name,
        'class': exam.class_id.display_name,
        'subject': exam.subject_id.display_name,
        'teacher': exam.teacher_id.display_name,
        'duration': exam.duration,
        'source': exam.source,
        'state': exam.state,
        'question_count': exam.question_count,
        'total_marks': exam.total_marks,
        **online_test_extra(exam),
    }


def _session_dict(session):
    return {
        'id': session.id,
        'name': session.name,
        'exam_id': session.exam_id.id,
        'class': session.class_id.display_name,
        'teacher': session.teacher_id.display_name,
        'exam_date': session.exam_date and session.exam_date.isoformat(),
        'exam_time': session.exam_time,
        'total_marks': session.total_marks,
        'state': session.state,
        'submission_count': session.submission_count,
        'student_ids': session.student_ids.ids,
    }


def _submission_dict(submission):
    return {
        'id': submission.id,
        'name': submission.name,
        'session_id': submission.session_id.id,
        'exam_id': submission.exam_id.id,
        'student_id': submission.student_id.id,
        'status': submission.status,
        'submitted_at': submission.submitted_at and submission.submitted_at.isoformat(),
        'max_score': submission.max_score,
        'computed_score': submission.computed_score,
        'manual_adjustment': submission.manual_adjustment,
        'total_score': submission.total_score,
        'answers': [{
            'id': a.id, 'question_id': a.question_id.id, 'question_text': a.question_id.question_text,
            'question_type': a.question_type, 'marks': a.marks,
            'student_answer_text': a.student_answer_text,
            'selected_option_id': a.selected_option_id.id or None,
            'awarded_marks': a.awarded_marks,
        } for a in submission.answer_ids],
    }


def _session_started(session):
    """True once the test's start time (school time) has passed."""
    tz = _school_tz(request.env(su=True))
    whole, minutes = divmod(int(round((session.exam_time or 0) * 60)), 60)
    start = tz.localize(datetime.combine(session.exam_date, time(min(whole, 23), minutes % 60)))
    return start.astimezone(pytz.utc).replace(tzinfo=None) <= fields.Datetime.now()


class BxiApiSupportAssessmentController(http.Controller):

    # -- Exams ---------------------------------------------------------------

    @http.route('/api/v1/assessments/exams', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def list_exams(self, **kwargs):
        user = request.env.user
        limit, offset, error = parse_pagination(kwargs)
        if error:
            return error
        if _is_coordinator_or_manager(user):
            domain = []
        else:
            faculty = get_own_faculty(request.env)
            domain = [('teacher_id', '=', faculty.id)] if faculty else [('id', '=', 0)]
        Exam = request.env['bxi.exam'].sudo()
        total = Exam.search_count(domain)
        exams = Exam.search(domain, limit=limit, offset=offset, order='id desc')
        return api_response(
            {'exams': [_exam_dict(e) for e in exams]}, meta={'total': total, 'limit': limit, 'offset': offset})

    @http.route('/api/v1/assessments/exams/<int:exam_id>', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def get_exam(self, exam_id, **kwargs):
        exam = request.env['bxi.exam'].sudo().browse(exam_id)
        if not exam.exists():
            return api_error('Exam not found.', status=404, code='not_found')
        if not _can_view_exam(request.env, exam):
            return api_error('Not authorized for this exam.', status=403, code='forbidden')
        return api_response(_exam_dict(exam))

    @http.route('/api/v1/assessments/exams', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def create_exam(self, **kwargs):
        payload = json_body() or {}
        if not payload.get('name'):
            return api_error('name is required.', status=400, code='missing_name')
        if not payload.get('class_id'):
            return api_error('class_id is required.', status=400, code='missing_class_id')
        if not payload.get('subject_id'):
            return api_error('subject_id is required.', status=400, code='missing_subject_id')

        faculty = get_own_faculty(request.env)
        teacher_id = faculty.id if faculty else None
        course, error = resolve_record(request.env, 'op.course', payload['class_id'], 'class_id')
        if error:
            return error
        subject, error = resolve_record(request.env, 'op.subject', payload['subject_id'], 'subject_id')
        if error:
            return error
        vals = {
            'name': payload['name'], 'class_id': course.id, 'subject_id': subject.id,
            'duration': payload.get('duration', 60),
        }
        if teacher_id:
            vals['teacher_id'] = teacher_id
        # "chapter_ids": the chapters the test covers (Assessment Planning).
        planner, error = online_test_vals(request.env, payload, course.id, subject.id)
        if error:
            return error
        vals.update(planner)
        exam, error = atomic(lambda: request.env['bxi.exam'].sudo().create(vals))
        if error:
            return error
        return api_response(_exam_dict(exam), status=201)

    @http.route('/api/v1/assessments/exams/<int:exam_id>/update', type='http', auth='public', methods=['POST'],
                csrf=False)
    @require_auth
    def update_exam(self, exam_id, **kwargs):
        """Edit a draft online test: name, class_id, subject_id, duration
        (minutes). A published one goes back to draft first."""
        exam = request.env['bxi.exam'].sudo().browse(exam_id)
        if not exam.exists():
            return api_error('Exam not found.', status=404, code='not_found')
        if not _is_coordinator_or_manager(request.env.user) and exam.teacher_id.user_id != request.env.user:
            return api_error('Not authorized for this exam.', status=403, code='forbidden')
        if exam.state != 'draft':
            return api_error('Only a draft test can be edited: reset it to draft first.', status=400,
                             code='not_editable')
        payload = json_body() or {}
        vals = {}
        if 'name' in payload:
            if not isinstance(payload['name'], str) or not payload['name'].strip():
                return api_error('name cannot be empty.', status=400, code='missing_name')
            vals['name'] = payload['name'].strip()
        for key, model, field in (('class_id', 'op.course', 'class_id'), ('subject_id', 'op.subject', 'subject_id')):
            if key in payload:
                record, error = resolve_record(request.env, model, payload[key], key)
                if error:
                    return error
                if not record:
                    return api_error('%s is required.' % key, status=400, code='missing_%s' % key)
                vals[field] = record.id
        if 'duration' in payload:
            duration, error = parse_int(payload['duration'], 'duration')
            if error:
                return error
            if not 1 <= duration <= 600:
                return api_error('duration must be 1 to 600 minutes.', status=400, code='invalid_duration')
            vals['duration'] = duration
        planner, error = online_test_vals(request.env, payload, vals.get('class_id', exam.class_id.id),
                                          vals.get('subject_id', exam.subject_id.id))
        if error:
            return error
        vals.update(planner)
        _, error = atomic(lambda: exam.write(vals))
        if error:
            return error
        return api_response(_exam_dict(exam))

    @http.route('/api/v1/assessments/exams/<int:exam_id>/publish', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def publish_exam(self, exam_id, **kwargs):
        return self._transition_exam(exam_id, 'action_publish')

    @http.route('/api/v1/assessments/exams/<int:exam_id>/reset-to-draft', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def reset_exam(self, exam_id, **kwargs):
        return self._transition_exam(exam_id, 'action_reset_to_draft')

    def _transition_exam(self, exam_id, method_name):
        exam = request.env['bxi.exam'].sudo().browse(exam_id)
        if not exam.exists():
            return api_error('Exam not found.', status=404, code='not_found')
        if not _is_coordinator_or_manager(request.env.user) and exam.teacher_id.user_id.id != request.env.user.id:
            return api_error('Not authorized for this exam.', status=403, code='forbidden')
        _, error = call_action(exam, method_name)
        if error:
            return error
        return api_response(_exam_dict(exam))

    # -- Sessions --------------------------------------------------------------

    @http.route('/api/v1/assessments/sessions', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def list_sessions(self, **kwargs):
        user = request.env.user
        limit, offset, error = parse_pagination(kwargs)
        if error:
            return error
        if _is_coordinator_or_manager(user):
            domain = []
        else:
            faculty = get_own_faculty(request.env)
            domain = [('teacher_id', '=', faculty.id)] if faculty else [('id', '=', 0)]
        Session = request.env['bxi.assessment.session'].sudo()
        total = Session.search_count(domain)
        sessions = Session.search(domain, limit=limit, offset=offset, order='id desc')
        return api_response(
            {'sessions': [_session_dict(s) for s in sessions]}, meta={'total': total, 'limit': limit, 'offset': offset})

    @http.route('/api/v1/assessments/sessions/<int:session_id>', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def get_session(self, session_id, **kwargs):
        session = request.env['bxi.assessment.session'].sudo().browse(session_id)
        if not session.exists():
            return api_error('Session not found.', status=404, code='not_found')
        if not _can_view_session(request.env, session):
            return api_error('Not authorized for this session.', status=403, code='forbidden')
        return api_response(_session_dict(session))

    @http.route('/api/v1/assessments/sessions', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def create_session(self, **kwargs):
        payload = json_body() or {}
        if not payload.get('exam_id'):
            return api_error('exam_id is required.', status=400, code='missing_exam_id')
        if not payload.get('class_id'):
            return api_error('class_id is required.', status=400, code='missing_class_id')
        if not payload.get('student_ids'):
            return api_error('student_ids is required.', status=400, code='missing_student_ids')

        teacher, error = resolve_teacher_for_create(
            request.env, payload, _is_coordinator_or_manager(request.env.user))
        if error:
            return error
        vals = {
            'exam_id': payload['exam_id'], 'class_id': payload['class_id'],
            'student_ids': [(6, 0, payload['student_ids'])],
            'teacher_id': teacher.id,
        }
        if payload.get('exam_date'):
            vals['exam_date'] = payload['exam_date']
        if payload.get('exam_time') is not None:
            vals['exam_time'] = payload['exam_time']
        session, error = safe_create(request.env['bxi.assessment.session'].sudo(), vals)
        if error:
            return error
        return api_response(_session_dict(session), status=201)

    @http.route('/api/v1/assessments/sessions/<int:session_id>/update', type='http', auth='public', methods=['POST'],
                csrf=False)
    @require_auth
    def update_session(self, session_id, **kwargs):
        """Reschedule or change who sits a test before it starts:
        exam_date (YYYY-MM-DD), exam_time (hours, 9.5 = 09:30, school time),
        student_ids, teacher_id (coordinators). A new date or time tells
        the families of the students sitting it."""
        session = request.env['bxi.assessment.session'].sudo().browse(session_id)
        if not session.exists():
            return api_error('Session not found.', status=404, code='not_found')
        is_lead = _is_coordinator_or_manager(request.env.user)
        if not is_lead and session.teacher_id.user_id != request.env.user:
            return api_error('Not authorized for this session.', status=403, code='forbidden')
        if session.state != 'scheduled' or _session_started(session):
            return api_error('Only a scheduled test that has not started can be changed.', status=400,
                             code='not_editable')
        # Every student gets an empty submission when the session is made;
        # only one handed in counts.
        if session.submission_ids.filtered(lambda s: s.status != 'not_submitted'):
            return api_error('Students have handed it in: it cannot be changed.', status=400, code='has_submissions')
        payload = json_body() or {}
        vals = {}
        if 'exam_date' in payload:
            day, error = parse_date(payload['exam_date'], 'exam_date')
            if error:
                return error
            vals['exam_date'] = day
        if 'exam_time' in payload:
            value = payload['exam_time']
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value < 24:
                return api_error('exam_time must be hours from 0 to 23.99 (9.5 = 09:30).', status=400,
                                 code='invalid_exam_time')
            vals['exam_time'] = float(value)
        if 'student_ids' in payload:
            ids, error = parse_ids(payload['student_ids'] or [], 'student_ids')
            if error:
                return error
            students = request.env['op.student'].sudo().browse(ids).exists()
            if not students or len(students) != len(set(ids)):
                return api_error('student_ids must be existing students.', status=400, code='invalid_student_ids')
            vals['student_ids'] = [(6, 0, students.ids)]
        if 'teacher_id' in payload:
            if not is_lead:
                return api_error('Only a coordinator can change the teacher.', status=403, code='forbidden')
            teacher, error = resolve_record(request.env, 'op.faculty', payload['teacher_id'], 'teacher_id')
            if error:
                return error
            vals['teacher_id'] = teacher.id or False
        moved = {'exam_date', 'exam_time'} & set(vals) and (
            vals.get('exam_date', session.exam_date), vals.get('exam_time', session.exam_time)) != (
            session.exam_date, session.exam_time)
        def apply():
            session.write(vals)
            if 'student_ids' in vals:
                # Keep one submission per student sitting it.
                session.submission_ids.filtered(lambda s: s.student_id not in session.student_ids).unlink()
                session._create_submissions()

        _, error = atomic(apply)
        if error:
            return error
        if _session_started(session):
            # Moved into the past by mistake: keep it, but say so.
            return api_response(dict(_session_dict(session), warning='The new time has already passed.'))
        if moved:
            whole, minutes = divmod(int(round(session.exam_time * 60)), 60)
            request.env['bxi.notification'].sudo()._notify(
                session.student_ids._bxi_family_users(), 'Test rescheduled: %s' % session.exam_id.name,
                'Now on %s at %02d:%02d' % (session.exam_date, whole, minutes), category='exam', record=session)
        return api_response(_session_dict(session))

    @http.route('/api/v1/assessments/sessions/<int:session_id>/cancel', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def cancel_session(self, session_id, **kwargs):
        session = request.env['bxi.assessment.session'].sudo().browse(session_id)
        if not session.exists():
            return api_error('Session not found.', status=404, code='not_found')
        if not _is_coordinator_or_manager(request.env.user) and session.teacher_id.user_id.id != request.env.user.id:
            return api_error('Not authorized for this session.', status=403, code='forbidden')
        _, error = call_action(session, 'action_cancel')
        if error:
            return error
        return api_response(_session_dict(session))

    @http.route('/api/v1/assessments/sessions/<int:session_id>/autograde-all', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    @teacher_permission('evaluate_assignments')
    def autograde_session(self, session_id, **kwargs):
        session = request.env['bxi.assessment.session'].sudo().browse(session_id)
        if not session.exists():
            return api_error('Session not found.', status=404, code='not_found')
        if not _is_coordinator_or_manager(request.env.user) and session.teacher_id.user_id.id != request.env.user.id:
            return api_error('Not authorized for this session.', status=403, code='forbidden')

        submissions = session.submission_ids.filtered(lambda s: s.status == 'submitted')
        if not submissions:
            return api_error('No submitted submissions to grade for this session.', status=400, code='nothing_to_grade')
        wizard = request.env['bxi.assessment.autograde.wizard'].sudo().create({
            'submission_ids': [(6, 0, submissions.ids)],
        })
        _, error = call_action(wizard, 'action_start_grading')
        if error:
            return error
        return api_response({
            'graded_count': wizard.graded_count, 'failed_count': wizard.failed_count,
            'submissions': [_submission_dict(s) for s in submissions],
        })

    # -- Submissions -------------------------------------------------------------

    @http.route('/api/v1/assessments/submissions', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def list_submissions(self, session_id=None, **kwargs):
        user = request.env.user
        limit, offset, error = parse_pagination(kwargs)
        if error:
            return error
        if _is_coordinator_or_manager(user):
            domain = []
        else:
            faculty = get_own_faculty(request.env)
            own_student_ids = get_own_student_ids(request.env)
            if faculty:
                domain = [('session_id.teacher_id', '=', faculty.id)]
            elif own_student_ids:
                domain = [('student_id', 'in', own_student_ids)]
            else:
                domain = [('id', '=', 0)]
        if session_id:
            session_id, error = parse_int(session_id, 'session_id')
            if error:
                return error
            domain = domain + [('session_id', '=', session_id)]
        Submission = request.env['bxi.assessment.submission'].sudo()
        total = Submission.search_count(domain)
        submissions = Submission.search(domain, limit=limit, offset=offset, order='id desc')
        return api_response(
            {'submissions': [_submission_dict(s) for s in submissions]},
            meta={'total': total, 'limit': limit, 'offset': offset})

    @http.route('/api/v1/assessments/submissions/<int:submission_id>', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def get_submission(self, submission_id, **kwargs):
        submission, error = self._authorized_submission(submission_id)
        if error:
            return error
        return api_response(_submission_dict(submission))

    @http.route('/api/v1/assessments/submissions/<int:submission_id>/answers', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def submit_answers(self, submission_id, **kwargs):
        submission, error = self._authorized_submission(submission_id)
        if error:
            return error
        payload = json_body() or {}
        answers = payload.get('answers') or []
        by_question = {a.question_id.id: a for a in submission.answer_ids}
        for entry in answers:
            question_id = entry.get('question_id')
            answer = by_question.get(question_id)
            if not answer:
                continue
            vals = {}
            if 'student_answer_text' in entry:
                vals['student_answer_text'] = entry['student_answer_text']
            if 'selected_option_id' in entry:
                vals['selected_option_id'] = entry['selected_option_id']
            if vals:
                answer.write(vals)
        return api_response(_submission_dict(submission))

    @http.route('/api/v1/assessments/submissions/<int:submission_id>/mark-submitted', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def mark_submitted(self, submission_id, **kwargs):
        submission, error = self._authorized_submission(submission_id)
        if error:
            return error
        _, error = call_action(submission, 'action_mark_submitted')
        if error:
            return error
        return api_response(_submission_dict(submission))

    @http.route('/api/v1/assessments/submissions/<int:submission_id>/auto-grade', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    @teacher_permission('evaluate_assignments')
    def auto_grade(self, submission_id, **kwargs):
        submission = request.env['bxi.assessment.submission'].sudo().browse(submission_id)
        if not submission.exists():
            return api_error('Submission not found.', status=404, code='not_found')
        if not _is_coordinator_or_manager(request.env.user) \
                and submission.session_id.teacher_id.user_id.id != request.env.user.id:
            return api_error('Not authorized for this submission.', status=403, code='forbidden')
        _, error = call_action(submission, 'action_auto_grade')
        if error:
            return error
        return api_response(_submission_dict(submission))

    def _authorized_submission(self, submission_id):
        submission = request.env['bxi.assessment.submission'].sudo().browse(submission_id)
        if not submission.exists():
            return None, api_error('Submission not found.', status=404, code='not_found')
        user = request.env.user
        if _is_coordinator_or_manager(user):
            return submission, None
        if submission.session_id.teacher_id.user_id.id == user.id:
            return submission, None
        if submission.student_id.id in get_own_student_ids(request.env):
            return submission, None
        return None, api_error('Not authorized for this submission.', status=403, code='forbidden')
