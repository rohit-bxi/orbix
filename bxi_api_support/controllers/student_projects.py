# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""The student app's Project Workspace: projects are homework whose type is
marked "Project" (bxi_student_learning). Students upload files to a draft
as they work, then submit; teachers create, publish and mark projects with
the homework APIs (/api/v1/assignments...)."""
import pytz

from odoo import fields, http
from odoo.http import request

from odoo.addons.bxi_api.controllers.auth import (
    api_error, api_response, call_action, parse_int, parse_request, require_auth,
)

from .academic_admin import _school_tz
from .assignment import _attachments, _own_submission, _student_tasks, file_link
from .common import date_str, get_app_student, parse_pagination, ref, safe_create, school_context

BASE = '/api/v1/student/projects'
MAX_FILE_BYTES = 25 * 1024 * 1024
MAX_FILES = 20
EDITABLE_STATES = (False, 'draft', 'change')
STATUSES = {
    'not_started': 'Not Started',
    'in_progress': 'In Progress',
    'changes_requested': 'Changes Requested',
    'submitted': 'Under Review',
    'completed': 'Completed',
    'rejected': 'Rejected',
    'overdue': 'Overdue',
}
# The project card's progress: assigned -> working -> submitted -> marked.
STEPS = {'not_started': 1, 'overdue': 1, 'in_progress': 2, 'changes_requested': 2, 'submitted': 3,
         'completed': 4, 'rejected': 4}
TOTAL_STEPS = 4


def _status(assignment, submission, now):
    state = submission.state if submission else False
    if state == 'accept':
        return 'completed'
    if state == 'submit':
        return 'submitted'
    if state == 'reject':
        return 'rejected'
    if state == 'change':
        return 'changes_requested'
    if assignment.submission_date and assignment.submission_date < now:
        return 'overdue'
    if submission and (submission.description or _attachments(submission)):
        return 'in_progress'
    return 'not_started'


def _grade(assignment, submission):
    """{marks, out_of, percent} once the teacher accepted it."""
    if not submission or submission.state != 'accept':
        return None
    out_of = assignment.marks or assignment.point or 0.0
    return {'marks': submission.marks, 'out_of': out_of or None,
            'percent': round(100.0 * submission.marks / out_of, 1) if out_of else None}


def _files(record):
    # A file: download_url is a signed link that opens without the login
    # header; view_url shows a PDF or picture in the browser / viewer
    # instead. A web link (a video, a site; is_link): view_url is the
    # address itself and there is nothing to download.
    files = []
    for a in _attachments(record).sorted('id'):  # in upload order
        item = {'id': a.id, 'name': a.name, 'is_link': a.type == 'url', 'uploaded_at': date_str(a.create_date)}
        if a.type == 'url':
            item.update(mimetype=None, size=None, view_url=a.url, download_url=None, expires_at=None)
        else:
            link = file_link(a)
            item.update(mimetype=a.mimetype, size=a.file_size, view_url=link['url'],
                        download_url=link['download_url'], expires_at=link['expires_at'])
        files.append(item)
    return files


def _days_left(assignment, today, tz):
    if not assignment.submission_date:
        return None
    return (pytz.utc.localize(assignment.submission_date).astimezone(tz).date() - today).days


def _row(assignment, submission, now, today, tz):
    status = _status(assignment, submission, now)
    step = STEPS[status]
    return {
        'id': assignment.id,
        'title': assignment.name,
        'subject': ref(assignment.subject_id),
        'teacher': ref(assignment.faculty_id),
        'assigned_on': date_str(assignment.issued_date),
        'due_at': date_str(assignment.submission_date),
        'days_left': _days_left(assignment, today, tz),
        'is_closed': assignment.state != 'publish',
        'status': {'key': status, 'label': STATUSES[status]},
        'progress': {'step': step, 'of': TOTAL_STEPS, 'percent': round(100.0 * step / TOTAL_STEPS)},
        'grade': _grade(assignment, submission),
        'file_count': len(_attachments(submission)) if submission else 0,
        'submitted_at': date_str(submission.submission_date)
        if submission and submission.state not in EDITABLE_STATES else None,
        'is_late': bool(submission and submission.state not in EDITABLE_STATES and assignment.submission_date
                        and submission.submission_date > assignment.submission_date),
    }


def _summary(rows):
    graded = [r['grade']['percent'] for r in rows if r['grade'] and r['grade']['percent'] is not None]
    count = {key: len([r for r in rows if r['status']['key'] == key]) for key in STATUSES}
    return {
        'total': len(rows),
        'completed': count['completed'],
        # The screen's "In Progress": being worked on, or sent back for changes.
        'in_progress': count['in_progress'] + count['changes_requested'],
        'submitted': count['submitted'],
        'not_started': count['not_started'],
        'overdue': count['overdue'],
        'average_grade': round(sum(graded) / len(graded), 1) if graded else None,
        'by_status': count,
    }


def _clock():
    tz = _school_tz(request.env(su=True))
    now = fields.Datetime.now()
    return now, pytz.utc.localize(now).astimezone(tz).date(), tz


def _projects(student):
    return _student_tasks(student, [('bxi_is_project', '=', True)])


def _find(project_id, student_id=None):
    """(student, assignment, submission, error) for one of the student's
    projects."""
    student, error = get_app_student(request.env, student_id)
    if error:
        return None, None, None, error
    assignment = request.env['op.assignment'].sudo().browse(project_id).exists()
    if (not assignment or not assignment.bxi_is_project or student not in assignment.allocation_ids
            or assignment.state not in ('publish', 'finish')):
        return None, None, None, api_error('Project not found.', status=404, code='not_found')
    return student, assignment, _own_submission(assignment, student), None


def _detail(student, assignment, submission):
    now, today, tz = _clock()
    data = _row(assignment, submission, now, today, tz)
    status = data['status']['key']
    editable = (school_context(request.env)['student'] == student and assignment.state == 'publish'
                and (submission.state if submission else False) in EDITABLE_STATES)
    lines = lambda text: [line.strip(' -•\t') for line in (text or '').splitlines() if line.strip(' -•\t')]
    data.update({
        'student_id': student.id,
        'description': assignment.description or None,
        'chapter': assignment.bxi_chapter or None,
        'exercise': assignment.bxi_exercise or None,
        'difficulty': assignment.bxi_difficulty or None,
        'learning_objectives': lines(assignment.bxi_learning_objectives),
        'requirements': lines(assignment.bxi_requirements),
        'max_marks': assignment.marks or None,
        'brief_files': _files(assignment),
        'submission': {
            'id': submission.id,
            'state': submission.state,
            'description': submission.description or None,
            'files': _files(submission),
            'feedback': submission.note or None,
        } if submission else None,
        'can_upload': editable,
        'can_submit': editable and bool(submission and (submission.description or _attachments(submission))),
        'timeline': [step for step in (
            {'key': 'assigned', 'label': 'Assigned', 'at': date_str(assignment.issued_date)},
            {'key': 'started', 'label': 'Started', 'at': date_str(submission.create_date)} if submission else None,
            {'key': 'submitted', 'label': 'Submitted', 'at': data['submitted_at']} if data['submitted_at'] else None,
            {'key': status, 'label': STATUSES[status], 'at': date_str(submission.write_date)}
            if status in ('completed', 'rejected', 'changes_requested') else None,
        ) if step],
        'limits': {'max_file_mb': MAX_FILE_BYTES // (1024 * 1024), 'max_files': MAX_FILES},
    })
    return data


def _own_editable(project_id, payload):
    """(student, assignment, submission, error) when the caller is the
    student and the project still takes uploads."""
    own = school_context(request.env)['student']
    if not own:
        return None, None, None, api_error('Only the student can work on a project.', status=403, code='forbidden')
    student, assignment, submission, error = _find(project_id, payload.get('student_id') or own.id)
    if error:
        return None, None, None, error
    if student != own:
        return None, None, None, api_error('Only the student can work on a project.', status=403, code='forbidden')
    if assignment.state != 'publish':
        return None, None, None, api_error('This project is closed.', status=400, code='project_closed')
    if (submission.state if submission else False) not in EDITABLE_STATES:
        return None, None, None, api_error('This project has already been handed in.', status=400,
                                           code='already_submitted')
    return student, assignment, submission, None


def _save_draft(student, assignment, submission, payload, files):
    """Add files / set the description on the draft (created on first
    save). Returns (submission, error)."""
    if 'description' in payload and payload['description'] is not None and not isinstance(
            payload['description'], str):
        return None, api_error('description must be text.', status=400, code='invalid_description')
    existing = len(_attachments(submission)) if submission else 0
    if existing + len(files) > MAX_FILES:
        return None, api_error('A project takes at most %s files.' % MAX_FILES, status=400, code='too_many_files')
    vals = {}
    if 'description' in payload and payload['description'] is not None:
        vals['description'] = payload['description'].strip() or False
    if not submission:
        submission, error = safe_create(request.env['op.assignment.sub.line'].sudo(), dict(
            vals, assignment_id=assignment.id, student_id=student.id, state='draft'))
        if error:
            return None, error
    elif vals:
        submission.write(vals)
    request.env['ir.attachment'].sudo().create([{
        'name': f['name'], 'raw': f['content'], 'mimetype': f['mimetype'],
        'res_model': submission._name, 'res_id': submission.id,
    } for f in files])
    return submission, None


class BxiApiSupportStudentProjectsController(http.Controller):

    @http.route(BASE, type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def projects(self, student_id=None, status=None, subject_id=None, q=None, **kwargs):
        """The Project Workspace: summary (total, completed, in_progress,
        average_grade ...) over all the student's projects, then the list,
        newest due first, filtered by ?status=, ?subject_id=, ?q=."""
        student, error = get_app_student(request.env, student_id)
        if error:
            return error
        limit, offset, error = parse_pagination(kwargs)
        if error:
            return error
        now, today, tz = _clock()
        rows = [_row(a, sub, now, today, tz) for a, sub, _task in _projects(student)]
        summary = _summary(rows)
        subjects = {}
        for row in rows:
            if row['subject']:
                subjects[row['subject']['id']] = row['subject']
        if status:
            if status not in STATUSES:
                return api_error('status must be one of %s.' % ', '.join(STATUSES), status=400, code='invalid_status')
            rows = [r for r in rows if r['status']['key'] == status or (
                status == 'in_progress' and r['status']['key'] == 'changes_requested')]
        if subject_id:
            value, error = parse_int(subject_id, 'subject_id')
            if error:
                return error
            rows = [r for r in rows if r['subject'] and r['subject']['id'] == value]
        if q:
            rows = [r for r in rows if q.strip().lower() in r['title'].lower()]
        return api_response({
            'student_id': student.id,
            'summary': summary,
            'subjects': sorted(subjects.values(), key=lambda s: s['name']),
            'projects': rows[offset:offset + limit],
        }, meta={'total': len(rows), 'limit': limit, 'offset': offset})

    @http.route(BASE + '/<int:project_id>', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def project(self, project_id, student_id=None, **kwargs):
        """One project: the brief (description, requirements, the teacher's
        files), the student's files and description, marks and feedback,
        and what the student can do next (can_upload / can_submit)."""
        student, assignment, submission, error = _find(project_id, student_id)
        if error:
            return error
        return api_response(_detail(student, assignment, submission))

    @http.route(BASE + '/<int:project_id>/draft', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def save_draft(self, project_id, **kwargs):
        """Save work in progress: files (multipart, or JSON "attachments"
        [{name, data (base64), mimetype}]) and/or "description". Nothing
        goes to the teacher until /submit. 25 MB a file, 20 files."""
        payload, files, error = parse_request(max_bytes=MAX_FILE_BYTES)
        if error:
            return error
        student, assignment, submission, error = _own_editable(project_id, payload)
        if error:
            return error
        if not files and payload.get('description') is None:
            return api_error('Send a file or a description.', status=400, code='missing_content')
        submission, error = _save_draft(student, assignment, submission, payload, files)
        if error:
            return error
        return api_response(_detail(student, assignment, submission))

    @http.route(BASE + '/<int:project_id>/files/<int:attachment_id>/delete', type='http', auth='public',
                methods=['POST'], csrf=False)
    @require_auth
    def delete_file(self, project_id, attachment_id, **kwargs):
        """Remove one of the student's own files before handing in."""
        student, assignment, submission, error = _own_editable(project_id, {})
        if error:
            return error
        attachment = _attachments(submission).filtered(lambda a: a.id == attachment_id) if submission else None
        if not attachment:
            return api_error('File not found.', status=404, code='not_found')
        attachment.unlink()
        return api_response(_detail(student, assignment, submission))

    @http.route(BASE + '/<int:project_id>/submit', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def submit(self, project_id, **kwargs):
        """Hand the project in: any files / description sent now are added
        first. Needs at least one file or a description. After a teacher's
        "request changes" the student fixes it and submits again."""
        payload, files, error = parse_request(max_bytes=MAX_FILE_BYTES)
        if error:
            return error
        student, assignment, submission, error = _own_editable(project_id, payload)
        if error:
            return error
        if files or payload.get('description') is not None:
            submission, error = _save_draft(student, assignment, submission, payload, files)
            if error:
                return error
        if not submission or not (submission.description or _attachments(submission)):
            return api_error('Add at least one file or a description before submitting.', status=400,
                             code='missing_content')
        submission.write({'submission_date': fields.Datetime.now()})
        _, error = call_action(submission, 'act_submit')
        if error:
            return error
        return api_response(_detail(student, assignment, submission))
