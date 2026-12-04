# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""The career self-assessment behind the Career Pathway report: the
student answers school-editable questions on a 1-5 scale (saved as they
go), then submits; their skills are scored from the answers and their
results, and the report shows "Assessment Completed". It can be taken
again from the next academic term (bxi_student_learning)."""
from odoo import fields, http
from odoo.http import request

from odoo.addons.bxi_api.controllers.auth import api_error, api_response, require_auth
from odoo.addons.bxi_student_learning.models.career_pathway import SCALE_LABELS, SCALE_MAX, SCALE_MIN

from .common import STUDENT_STAFF_GROUPS, date_str, get_app_student, json_body, school_context

BASE = '/api/v1/student/career-assessment'


def _family_or_office(env, student):
    return student in school_context(env)['students'] or any(
        env.user.has_group(group) for group in STUDENT_STAFF_GROUPS)


def _attempts(student):
    """(in-progress attempt, latest completed attempt), either may be empty."""
    Assessment = request.env['bxi.career.assessment'].sudo()
    return (Assessment.search([('student_id', '=', student.id), ('state', '=', 'in_progress')], limit=1),
            Assessment.search([('student_id', '=', student.id), ('state', '=', 'completed')], limit=1))


def assessment_status(student):
    """The assessment card of the report and of this screen."""
    current, done = _attempts(student)
    questions = request.env['bxi.career.question']._bxi_in_use()
    retake_from = done._bxi_retake_from() if done else None
    shown = current or done
    return {
        'id': shown.id or None,
        'status': 'in_progress' if current else ('completed' if done else 'not_started'),
        'started_on': date_str(shown.started_on) if shown else None,
        'completed_on': date_str(done.completed_on) if done else None,
        'answered': len(shown.answer_ids.question_id & questions) if shown else 0,
        'total_questions': len(questions),
        'can_retake': bool(done) and not current and fields.Date.context_today(student) >= retake_from,
        'retake_from': fields.Date.to_string(retake_from) if retake_from else None,
    }


def _own_student(env):
    student = school_context(env)['student']
    if not student:
        return None, api_error('Only the student can take the career assessment.', status=403, code='forbidden')
    return student.sudo(), None


def _payload(student):
    env = request.env
    status = assessment_status(student)
    current, done = _attempts(student)
    answers = {a.question_id.id: a.value for a in (current or done).answer_ids}
    sections = []
    questions = env['bxi.career.question']._bxi_in_use()
    for skill in env['bxi.career.skill'].sudo().search([]):
        items = questions.filtered(lambda q, s=skill: q.kind == 'skill' and q.skill_id == s)
        if items:
            sections.append({'key': skill.code, 'kind': 'skill', 'title': skill.name, 'color': skill.color,
                             'questions': [{'id': q.id, 'text': q.name, 'answer': answers.get(q.id)} for q in items]})
    interest = questions.filtered(lambda q: q.kind == 'interest')
    if interest:
        sections.append({'key': 'interests', 'kind': 'interest', 'title': 'Your Interests', 'color': None,
                         'questions': [{'id': q.id, 'text': q.name, 'answer': answers.get(q.id)} for q in interest]})
    is_own = school_context(env)['student'] == student
    return {
        'student_id': student.id,
        'assessment': status,
        'can_answer': is_own and (status['status'] == 'in_progress' or status['status'] == 'not_started'
                                  or status['can_retake']),
        'scale': {'min': SCALE_MIN, 'max': SCALE_MAX,
                  'labels': [{'value': n, 'label': label} for n, label in enumerate(SCALE_LABELS, SCALE_MIN)]},
        'sections': sections,
    }


def _parse_answers(payload):
    """([(question, value)], error) from {"answers": [{question_id, value}]}."""
    items = payload.get('answers')
    if not isinstance(items, list) or not items:
        return None, api_error('answers must be a non-empty list.', status=400, code='missing_answers')
    parsed = {}
    for item in items:
        if not isinstance(item, dict):
            return None, api_error('Each answer is {"question_id", "value"}.', status=400, code='invalid_answer')
        question_id, value = item.get('question_id'), item.get('value')
        if not isinstance(question_id, int) or isinstance(question_id, bool):
            return None, api_error('question_id must be a number.', status=400, code='invalid_question')
        if not isinstance(value, int) or isinstance(value, bool) or not SCALE_MIN <= value <= SCALE_MAX:
            return None, api_error('value must be a whole number from %s to %s.' % (SCALE_MIN, SCALE_MAX),
                                   status=400, code='invalid_value')
        parsed[question_id] = value
    questions = request.env['bxi.career.question']._bxi_in_use().filtered(lambda q: q.id in parsed)
    unknown = set(parsed) - set(questions.ids)
    if unknown:
        return None, api_error('Unknown question: %s.' % ', '.join(str(i) for i in sorted(unknown)),
                               status=400, code='invalid_question')
    return [(question, parsed[question.id]) for question in questions], None


def _closed_error(done):
    return api_error('The assessment is completed. You can take it again from %s.'
                     % fields.Date.to_string(done._bxi_retake_from()), status=400, code='already_completed')


def _open_attempt(student):
    """(the in-progress attempt, created if allowed, error)."""
    current, done = _attempts(student)
    if current:
        return current, None
    if done and fields.Date.context_today(student) < done._bxi_retake_from():
        return None, _closed_error(done)
    return request.env['bxi.career.assessment'].sudo().create({'student_id': student.id}), None


def _save(assessment, answers):
    existing = {a.question_id: a for a in assessment.answer_ids}
    new = []
    for question, value in answers:
        if question in existing:
            if existing[question].value != value:
                existing[question].value = value
        else:
            new.append({'assessment_id': assessment.id, 'question_id': question.id, 'value': value})
    request.env['bxi.career.assessment.answer'].sudo().create(new)


class BxiApiSupportCareerAssessmentController(http.Controller):

    @http.route(BASE, type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def assessment(self, student_id=None, **kwargs):
        """The assessment screen: status, the questions grouped by skill
        (then "Your Interests") with the saved answers, and the 1-5 scale.
        `can_answer` is true for the student while it is open (or when a
        retake is allowed); the family and the office see it read-only."""
        student, error = get_app_student(request.env, student_id, allow=_family_or_office)
        if error:
            return error
        return api_response(_payload(student))

    @http.route(BASE + '/answers', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def save_answers(self, **kwargs):
        """Save answers as the student goes: {"answers": [{"question_id":
        12, "value": 4}]}; sending a question again changes its answer.
        Starts a new attempt when a retake is allowed."""
        student, error = _own_student(request.env)
        if error:
            return error
        payload = json_body()
        if not isinstance(payload, dict):
            return api_error('Send a JSON object.', status=400, code='invalid_payload')
        answers, error = _parse_answers(payload)
        if error:
            return error
        assessment, error = _open_attempt(student)
        if error:
            return error
        _save(assessment, answers)
        return api_response(_payload(student))

    @http.route(BASE + '/submit', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def submit(self, **kwargs):
        """Finish the assessment (any "answers" sent are saved first).
        Every active question must be answered. Scores the skills; the
        Career Pathway report then shows the results."""
        student, error = _own_student(request.env)
        if error:
            return error
        payload = json_body()
        if payload is not None and not isinstance(payload, dict):
            return api_error('Send a JSON object.', status=400, code='invalid_payload')
        payload = payload or {}
        current, done = _attempts(student)
        if payload.get('answers') is not None:
            answers, error = _parse_answers(payload)
            if error:
                return error
            current, error = _open_attempt(student)
            if error:
                return error
            _save(current, answers)
        if not current:
            if done and fields.Date.context_today(student) < done._bxi_retake_from():
                return _closed_error(done)
            return api_error('Answer the questions first.', status=400, code='incomplete')
        missing = current._bxi_missing_questions()
        if missing:
            # The app finds the unanswered ones from GET (answer = null).
            return api_error('Answer every question first: %s left.' % len(missing), status=400, code='incomplete')
        current._bxi_complete()
        data = _payload(student)
        data['report_url'] = '/api/v1/student/career-report'
        return api_response(data)
