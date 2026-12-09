# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""Homework (openeducat_assignment): families read and students submit;
teachers create, publish, close and review."""
import base64
import json
from datetime import timedelta
from urllib.parse import urlparse

from odoo import fields, http
from odoo.http import request

from odoo.addons.bxi_api.controllers.auth import (
    api_error, api_file_response, api_response, call_action, parse_int, parse_request, require_auth,
)

from .file_links import open_file_link, send_attachment, signed_file_link
from .teacher_insights import homework_stats
from .common import (
    teacher_permission, atomic, parse_datetime, resolve_record,
    date_str, get_app_student, get_viewable_student, parse_ids, parse_pagination, ref, running_enrollment, safe_create,
    school_context, json_body,
)

MANAGER_GROUPS = (
    'openeducat_assignment.group_op_assignment_manager',
    'bxi_academic_management.group_academic_coordinator',
    'bxi_academic_management.group_academic_manager',
)
FAMILY_VISIBLE_STATES = ('publish', 'finish')
SUBMITTABLE_STATES = (False, 'draft', 'change')
CREATE_FIELDS = ('name', 'description', 'marks')
# Optional Task Details on create: body key -> field.
DETAIL_FIELDS = {'chapter': 'bxi_chapter', 'exercise': 'bxi_exercise', 'difficulty': 'bxi_difficulty',
                 'learning_objectives': 'bxi_learning_objectives', 'requirements': 'bxi_requirements',
                 'instructions': 'bxi_instructions'}
# Task Details' "Attachments & Resources": links (a video, an online tool)
# are ir.attachment of type url next to the files.
MAX_LINKS = 10
MAX_LABEL = 120
VIDEO_HOSTS = ('youtube.com', 'youtu.be', 'vimeo.com')
# Signed file links of homework and hand-ins (file_links.signed_file_link).
FILE_LINK_SCOPE = 'bxi_api_support.assignment_file'
EXCERPT_LENGTH = 300


def _blank(value):
    return value in (None, False) or (isinstance(value, str) and not value.strip())


def _is_manager(user):
    return any(user.has_group(group) for group in MANAGER_GROUPS)


def _can_manage(env, assignment):
    """The assignment's own teacher or an assignment/academic manager."""
    return _is_manager(env.user) or assignment.faculty_id.user_id == env.user


def _attachments(record):
    return request.env['ir.attachment'].sudo().search([
        ('res_model', '=', record._name), ('res_id', '=', record.id),
    ])


def _attachment_kind(attachment):
    """pdf, image, video, audio, document or link: the icon of the card."""
    if attachment.type == 'url':
        host = (urlparse(attachment.url or '').hostname or '').lower()
        return 'video' if any(host == h or host.endswith('.' + h) for h in VIDEO_HOSTS) else 'link'
    mimetype = attachment.mimetype or ''
    if mimetype == 'application/pdf':
        return 'pdf'
    for prefix in ('image', 'video', 'audio'):
        if mimetype.startswith(prefix + '/'):
            return prefix
    return 'document'


def file_link(attachment):
    """{url, download_url, expires_at} of a homework or hand-in file: full
    links that open without the login header for an hour (a PDF or a
    picture shows in the browser / viewer; download_url always downloads).
    They also work with the header."""
    link = signed_file_link(FILE_LINK_SCOPE, 'api/v1/assignments/attachments/%s' % attachment.id, attachment.id)
    return {'url': link['view_url'], 'download_url': link['download_url'], 'expires_at': link['expires_at']}


def _attachment_list(record):
    """Files and links. `url`: for a file, a full signed link that opens
    without the login header (see file_link); for a link, the address
    itself. `description`: the label under the name ("Worksheet",
    "Explanation")."""
    items = []
    for a in _attachments(record):
        item = {
            'id': a.id, 'name': a.name, 'kind': _attachment_kind(a), 'is_link': a.type == 'url',
            'mimetype': a.mimetype if a.type != 'url' else None, 'size': a.file_size if a.type != 'url' else None,
            'description': a.description or None,
        }
        if a.type == 'url':
            item.update(url=a.url, download_url=None, expires_at=None)
        else:
            item.update(file_link(a))
        items.append(item)
    return items


def _parse_links(value):
    """([{name, url, description}], error) from `links`: a list (a JSON
    string in multipart) of {"url", "name"?, "description"?}."""
    if value in (None, '', []):
        return [], None
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            value = None
    if not isinstance(value, list):
        return None, api_error('links must be a list of {"url", "name", "description"}.', status=400,
                               code='invalid_links')
    if len(value) > MAX_LINKS:
        return None, api_error('At most %s links.' % MAX_LINKS, status=400, code='invalid_links')
    links = []
    for entry in value:
        url = entry.get('url') if isinstance(entry, dict) else None
        parsed = urlparse(url.strip()) if isinstance(url, str) else None
        if not parsed or parsed.scheme not in ('http', 'https') or not parsed.hostname or len(url) > 2000:
            return None, api_error('Each link needs a url starting with http:// or https://.', status=400,
                                   code='invalid_links')
        name, description = entry.get('name'), entry.get('description')
        for key, text in (('name', name), ('description', description)):
            if text is not None and (not isinstance(text, str) or len(text) > MAX_LABEL):
                return None, api_error('A link\'s %s must be text of at most %s characters.' % (key, MAX_LABEL),
                                       status=400, code='invalid_links')
        links.append({'url': url.strip(), 'name': (name or '').strip() or parsed.hostname,
                      'description': (description or '').strip() or False})
    return links, None


def _store_links(record, links):
    request.env['ir.attachment'].sudo().create([{
        'name': link['name'], 'type': 'url', 'url': link['url'], 'description': link['description'],
        'res_model': record._name, 'res_id': record.id,
    } for link in links])


def _parse_descriptions(value, assignment):
    """({attachment id: label}, error) from `attachment_descriptions`:
    {"<id>": "Worksheet"} for files and links already on the homework."""
    if value in (None, '', {}):
        return {}, None
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            value = None
    if not isinstance(value, dict):
        return None, api_error('attachment_descriptions must be {"<attachment id>": "label"}.', status=400,
                               code='invalid_attachment_descriptions')
    own = set(_attachments(assignment).ids)
    labels = {}
    for key, text in value.items():
        try:
            attachment_id = int(key)
        except (TypeError, ValueError):
            attachment_id = None
        if attachment_id not in own:
            return None, api_error('Attachment %s is not on this homework.' % key, status=400,
                                   code='invalid_attachment_descriptions')
        if text is not None and (not isinstance(text, str) or len(text) > MAX_LABEL):
            return None, api_error('A label must be text of at most %s characters.' % MAX_LABEL, status=400,
                                   code='invalid_attachment_descriptions')
        labels[attachment_id] = (text or '').strip() or False
    return labels, None


def _excerpt(text):
    text = ' '.join((text or '').split())
    return text if len(text) <= EXCERPT_LENGTH else text[:EXCERPT_LENGTH - 1].rstrip() + '\u2026'


def _teacher_block(assignment, student):
    """Task Details' Teacher card and what its two buttons call."""
    teacher = assignment.faculty_id
    if not teacher:
        return None
    # The messaging module's own rule: the one POST /messages/threads checks.
    can_message = bool(student and 'bxi.message.thread' in request.env
                       and request.env['bxi.message.thread']._bxi_teacher_teaches(teacher, student))
    return {
        'id': teacher.id, 'name': teacher.name,
        'title': '%s Teacher' % assignment.subject_id.name if assignment.subject_id else 'Teacher',
        # Ask Question: a doubt about this homework, answered by this teacher.
        'ask_question': {'method': 'POST', 'url': '/api/v1/doubts', 'body': {'assignment_id': assignment.id}},
        # Send Message: a conversation with the teacher (teaches the class).
        'send_message': {'method': 'POST', 'url': '/api/v1/messages/threads', 'body': {'teacher_id': teacher.id}}
        if can_message else None,
    }


def _store_files(record, files):
    request.env['ir.attachment'].sudo().create([{
        'name': f['name'], 'datas': base64.b64encode(f['content']), 'mimetype': f['mimetype'],
        'res_model': record._name, 'res_id': record.id,
    } for f in files])


def _submission_dict(sub):
    if not sub:
        return None
    return {
        'id': sub.id,
        'student': ref(sub.student_id),
        'state': sub.state,
        'description': sub.description or None,
        'submission_date': date_str(sub.submission_date),
        'is_late': bool(sub.submission_date and sub.assignment_id.submission_date
                        and sub.submission_date > sub.assignment_id.submission_date),
        'marks': sub.marks if sub.state == 'accept' else None,
        'note': sub.note or None,
        'attachments': _attachment_list(sub),
    }


def chapter_label(assignment):
    """"Chapter 4 · Exercise 4.2", either part alone, or None."""
    return ' · '.join(part for part in (assignment.bxi_chapter, assignment.bxi_exercise) if part) or None


def _assignment_dict(assignment, submission=None, detail=False):
    data = {
        'id': assignment.id,
        'name': assignment.name,
        'subject': ref(assignment.subject_id),
        'class': ref(assignment.course_id),
        'section': ref(assignment.batch_id),
        'teacher': ref(assignment.faculty_id),
        'type': ref(assignment.assignment_type),
        'issued_date': date_str(assignment.issued_date),
        'submission_date': date_str(assignment.submission_date),
        'marks': assignment.marks,
        'points': assignment.point or None,
        'state': assignment.state,
        'is_overdue': bool(assignment.submission_date and assignment.submission_date < fields.Datetime.now()),
        'is_project': assignment.bxi_is_project,
        # "Chapter 4 · Exercise 4.2" under the title in the lists.
        'chapter': assignment.bxi_chapter or None,
        'exercise': assignment.bxi_exercise or None,
        'chapter_label': chapter_label(assignment),
    }
    if submission is not None:
        data['my_submission'] = _submission_dict(submission)
    if detail:
        data['description'] = assignment.description
        # "Attachments & Resources": `attachments` is the whole section;
        # `files` (documents, pictures) and `resources` (links: a video, a
        # site) are the same items split for screens that show them apart.
        items = _attachment_list(assignment)
        data['attachments'] = items
        data['files'] = [item for item in items if not item['is_link']]
        data['resources'] = [item for item in items if item['is_link']]
        # Task Details (bxi_student_learning).
        data.update({
            'chapter': assignment.bxi_chapter or None,
            'difficulty': assignment.bxi_difficulty or None,
            'learning_objectives': [line.strip() for line in (assignment.bxi_learning_objectives or '').splitlines()
                                    if line.strip()],
            'requirements': [line.strip() for line in (assignment.bxi_requirements or '').splitlines()
                             if line.strip()],
            'instructions': assignment.bxi_instructions or None,
        })
    return data


TASK_STATUSES = ('overdue', 'due_today', 'upcoming', 'completed')
DONE_SUBMISSION_STATES = ('submit', 'accept')


def _task_status(assignment, submission, now, today):
    """The Tasks screen's badge: completed (handed in), else overdue, due
    today or upcoming by the due date in the caller's time zone."""
    if submission and submission.state in DONE_SUBMISSION_STATES:
        return 'completed'
    due = assignment.submission_date
    if not due:
        return 'upcoming'
    if due < now:
        return 'overdue'
    if fields.Datetime.context_timestamp(assignment, due).date() == today:
        return 'due_today'
    return 'upcoming'


def _student_tasks(student, extra_domain=None):
    """[(assignment, submission, status)] of a student's published homework,
    newest due first."""
    Assignment = request.env['op.assignment'].sudo()
    assignments = Assignment.search([('allocation_ids', 'in', student.id), ('state', 'in', FAMILY_VISIBLE_STATES)]
                                    + list(extra_domain or []), order='submission_date desc, id desc')
    # Oldest first, so a homework's latest submission is the one kept.
    submissions = {sub.assignment_id.id: sub for sub in request.env['op.assignment.sub.line'].sudo().search([
        ('assignment_id', 'in', assignments.ids), ('student_id', '=', student.id)], order='id')}
    now, today = fields.Datetime.now(), fields.Date.context_today(Assignment)
    return [(a, submissions.get(a.id), _task_status(a, submissions.get(a.id), now, today)) for a in assignments]


def _task_counts(tasks):
    counts = {status: 0 for status in TASK_STATUSES}
    for _assignment, _submission, status in tasks:
        counts[status] += 1
    counts['total'] = len(tasks)
    counts['pending'] = counts['total'] - counts['completed']
    return counts


def _own_submission(assignment, student):
    return request.env['op.assignment.sub.line'].sudo().search([
        ('assignment_id', '=', assignment.id), ('student_id', '=', student.id),
    ], order='id desc', limit=1)


class BxiApiSupportAssignmentController(http.Controller):

    # -- family / student ---------------------------------------------------

    @http.route('/api/v1/assignments', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def list_assignments(self, student_id=None, state=None, subject_id=None, due=None, status=None, kind=None,
                         **kwargs):
        """Family / student view (student_id, or a student's or one-child
        parent's own login): published homework with `my_submission` and
        `task_status`, `counts` for the Tasks header, and filters subject_id,
        due=today|week and status=overdue|due_today|upcoming|completed
        (state=pending still works). `counts` follow subject_id, due and
        kind, not status. Teacher view (no student): the teacher's own
        assignments (managers: all), ?state=draft|publish|..., ?batch_id
        (or section_id), ?subject_id, ?q (title); each row has
        submitted / total (students it is set for) / to_review.
        Both: ?kind=project|homework (projects are homework whose type is
        marked Project)."""
        limit, offset, error = parse_pagination(kwargs)
        if error:
            return error
        if kind not in (None, '', 'project', 'homework'):
            return api_error('kind must be project or homework.', status=400, code='invalid_kind')
        kind_domain = [('bxi_is_project', '=', kind == 'project')] if kind else []
        Assignment = request.env['op.assignment'].sudo()
        context = school_context(request.env)
        if student_id or (context['students'] and not context['faculty'] and not _is_manager(request.env.user)):
            student, error = get_app_student(request.env, student_id)
            if error:
                return error
            tasks = _student_tasks(student, kind_domain)
            # The "All Subjects" dropdown: the subjects of all the student's
            # tasks, whatever subject is picked.
            subjects = sorted({a.subject_id for a, _sub, _status in tasks if a.subject_id},
                              key=lambda subject: ((subject.name or '').lower(), subject.id))
            if subject_id:
                value, error = parse_int(subject_id, 'subject_id')
                if error:
                    return error
                tasks = [t for t in tasks if t[0].subject_id.id == value]
            if due:
                if due not in ('today', 'week'):
                    return api_error('due must be today or week.', status=400, code='invalid_due')
                today = fields.Date.context_today(Assignment)
                last = today if due == 'today' else today + timedelta(days=6 - today.weekday())
                tasks = [t for t in tasks if t[0].submission_date and today <= fields.Datetime.context_timestamp(
                    t[0], t[0].submission_date).date() <= last]
            # The tab badges follow the subject and due filters, not the
            # status one: picking a tab must not zero the other tabs.
            counts = _task_counts(tasks)
            if status:
                if status not in TASK_STATUSES:
                    return api_error('status must be one of %s.' % ', '.join(TASK_STATUSES), status=400,
                                     code='invalid_status')
                tasks = [t for t in tasks if t[2] == status]
            if state == 'pending':
                tasks = [t for t in tasks if t[2] != 'completed' and t[0].state == 'publish']
            page = tasks[offset:offset + limit]
            return api_response({
                # An empty submission keeps `my_submission: null` in the row, as before.
                'assignments': [dict(_assignment_dict(
                    a, submission=sub or request.env['op.assignment.sub.line']), task_status=task_status,
                    excerpt=_excerpt(a.description)) for a, sub, task_status in page],
                'counts': counts,
                'subjects': [ref(subject) for subject in subjects],
            }, meta={'total': len(tasks), 'limit': limit, 'offset': offset})

        if _is_manager(request.env.user):
            domain = []
        elif context['faculty']:
            domain = [('faculty_id', '=', context['faculty'].id)]
        else:
            return api_error('student_id is required.', status=400, code='missing_student_id')
        domain += kind_domain
        if state:
            domain.append(('state', '=', state))
        # My Classes "View All": one section (and subject).
        for key, field in (('batch_id', 'batch_id'), ('section_id', 'batch_id')):
            if kwargs.get(key):
                value, error = parse_int(kwargs[key], key)
                if error:
                    return error
                domain.append((field, '=', value))
        if subject_id:
            value, error = parse_int(subject_id, 'subject_id')
            if error:
                return error
            domain.append(('subject_id', '=', value))
        if (kwargs.get('q') or '').strip():
            domain.append(('name', 'ilike', kwargs['q'].strip()))
        total = Assignment.search_count(domain)
        assignments = Assignment.search(domain, limit=limit, offset=offset)
        rows = []
        for assignment in assignments:
            # Hand-in figures as My Classes shows them: submitted of total
            # (the students it is set for), to_review (handed in, not marked).
            stats = homework_stats(request.env, assignment)
            rows.append(dict(_assignment_dict(assignment), submission_count=assignment.assignment_sub_line_count,
                             submitted=stats['submitted'], total=stats['expected'], to_review=stats['to_review']))
        return api_response({'assignments': rows}, meta={'total': total, 'limit': limit, 'offset': offset})

    @http.route('/api/v1/assignments/<int:assignment_id>', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def get_assignment(self, assignment_id, student_id=None, **kwargs):
        """For a student: also `task_status` and `related_tasks` (the
        student's other homework in the same subject, as on Task Details)."""
        assignment, student, error = self._resolve(assignment_id, student_id)
        if error:
            return error
        submission = _own_submission(assignment, student) if student else None
        data = _assignment_dict(assignment, submission=submission, detail=True)
        if student:
            now, today = fields.Datetime.now(), fields.Date.context_today(assignment)
            data['task_status'] = _task_status(assignment, submission, now, today)
            related = [t for t in _student_tasks(student, [('subject_id', '=', assignment.subject_id.id)])
                       if t[0] != assignment] if assignment.subject_id else []
            data['related_tasks'] = [{'id': a.id, 'name': a.name, 'task_status': task_status,
                                      'submission_date': date_str(a.submission_date)}
                                     for a, _sub, task_status in related[:5]]
        data['teacher_contact'] = _teacher_block(assignment, student)
        return api_response(data)

    @http.route('/api/v1/assignments/<int:assignment_id>/my-submission', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def my_submission(self, assignment_id, student_id=None, **kwargs):
        """The student's own submission: a student login (or a parent with
        one child on the homework) need not send student_id."""
        assignment, student, error = self._resolve(assignment_id, student_id)
        if error:
            return error
        if not student:  # staff: whose submission?
            return api_error('student_id is required.', status=400, code='missing_student_id')
        return api_response({'submission': _submission_dict(_own_submission(assignment, student))})

    @http.route('/api/v1/assignments/<int:assignment_id>/submit', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def submit(self, assignment_id, **kwargs):
        """The student's own submission (multipart files, or JSON with
        base64 `attachments`) plus an optional `description`. Only the
        student login itself may submit - openeducat blocks parents from
        creating submissions. Resubmitting is allowed while the submission
        is a draft or the teacher asked for changes."""
        payload, files, error = parse_request()
        if error:
            return error
        student = school_context(request.env)['student']
        if not student:
            return api_error('Only the student can submit homework.', status=403, code='forbidden')
        assignment = request.env['op.assignment'].sudo().browse(assignment_id)
        if not assignment.exists() or student not in assignment.allocation_ids:
            return api_error('Assignment not found.', status=404, code='not_found')
        if assignment.state != 'publish':
            return api_error('This assignment is not open for submissions.', status=400, code='invalid_transition')
        if not files and not payload.get('description'):
            return api_error('Add a description or at least one file.', status=400, code='missing_content')

        submission = _own_submission(assignment, student)
        if submission.state not in SUBMITTABLE_STATES:
            return api_error('This homework has already been submitted.', status=400, code='already_submitted')
        vals = {'description': payload.get('description') or submission.description or False,
                'submission_date': fields.Datetime.now()}
        if submission:
            submission.write(vals)
        else:
            submission, error = safe_create(request.env['op.assignment.sub.line'].sudo(), dict(
                vals, assignment_id=assignment.id, student_id=student.id))
            if error:
                return error
        _store_files(submission, files)
        _, error = call_action(submission, 'act_submit')
        if error:
            return error
        return api_response(_submission_dict(submission), status=201)

    @http.route('/api/v1/assignments/attachments/<int:attachment_id>', type='http', auth='public', methods=['GET'], csrf=False)
    def download_attachment(self, attachment_id, token=None, download=None, **kwargs):
        """With `token` (the signed `url` the homework APIs give): no login
        header needed, so a browser, web view or PDF viewer can open it.
        Without: the login header, as before."""
        if token is None:
            return self._download_with_header(attachment_id, **kwargs)
        user, error = open_file_link(FILE_LINK_SCOPE, token, attachment_id)
        if error:
            return error
        request.update_env(user=user.id)
        attachment, error = self._readable_attachment(attachment_id)
        if error:
            return error
        return send_attachment(attachment, download)

    @require_auth
    def _download_with_header(self, attachment_id, student_id=None, **kwargs):
        attachment, error = self._readable_attachment(attachment_id)
        if error:
            return error
        return api_file_response(attachment.raw or b'', attachment.name, attachment.mimetype or 'application/octet-stream')

    @staticmethod
    def _readable_attachment(attachment_id):
        """(attachment, None) when the caller may open this homework or
        hand-in file, else (None, error)."""
        attachment = request.env['ir.attachment'].sudo().browse(attachment_id)
        if not attachment.exists() or attachment.res_model not in ('op.assignment', 'op.assignment.sub.line'):
            return None, api_error('File not found.', status=404, code='not_found')
        record = request.env[attachment.res_model].sudo().browse(attachment.res_id)
        assignment = record if attachment.res_model == 'op.assignment' else record.assignment_id
        if not _can_manage(request.env, assignment):
            context = school_context(request.env)
            allowed = assignment.allocation_ids & context['students'] if assignment.state in FAMILY_VISIBLE_STATES else False
            if attachment.res_model == 'op.assignment.sub.line':
                allowed = allowed and record.student_id in allowed
            if not allowed:
                return None, api_error('Not authorized for this file.', status=403, code='forbidden')
        if attachment.type == 'url':
            return None, api_error('This resource is a link: open its url.', status=400, code='is_link')
        return attachment, None

    # -- teacher ------------------------------------------------------------

    @http.route('/api/v1/assignments', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    @teacher_permission('homework')
    def create_assignment(self, **kwargs):
        """Teacher creates homework for one of their sections. It's allocated
        to every student currently in that section unless `student_ids`
        narrows it. Created as a draft - publish it to notify families."""
        payload, files, error = parse_request()
        if error:
            return error
        context = school_context(request.env)
        faculty = context['faculty']
        if not faculty and not _is_manager(request.env.user):
            return api_error('Only teachers can create homework.', status=403, code='forbidden')
        for required in ('name', 'description', 'batch_id', 'subject_id', 'submission_date', 'assignment_type_id'):
            if not payload.get(required):
                return api_error(f'{required} is required.', status=400, code=f'missing_{required}')
        ids = {}
        for key in ('batch_id', 'subject_id', 'assignment_type_id', 'faculty_id'):
            if payload.get(key):
                ids[key], error = parse_int(payload[key], key)
                if error:
                    return error
        batch = request.env['op.batch'].sudo().browse(ids['batch_id'])
        if not batch.exists():
            return api_error('Section not found.', status=404, code='not_found')
        if not _is_manager(request.env.user) and batch not in context['teaching_batches']:
            return api_error('You do not teach this section.', status=403, code='forbidden')
        if _is_manager(request.env.user) and ids.get('faculty_id'):
            faculty = request.env['op.faculty'].sudo().browse(ids['faculty_id'])
        if not faculty:
            return api_error('faculty_id is required.', status=400, code='missing_faculty_id')

        students = request.env['op.student.course'].sudo().search([
            ('batch_id', '=', batch.id), ('state', '=', 'running'),
        ]).student_id
        if payload.get('student_ids'):
            wanted, error = parse_ids(payload['student_ids'], 'student_ids')
            if error:
                return error
            students = students.filtered(lambda s: s.id in wanted)
        vals = {k: payload[k] for k in CREATE_FIELDS if k in payload}
        for key, field in DETAIL_FIELDS.items():
            value = payload.get(key)
            if isinstance(value, list):  # objectives / requirements as a list of lines
                value = '\n'.join(str(line).strip() for line in value if str(line).strip())
            if value not in (None, ''):
                if not isinstance(value, str):
                    return api_error(f'{key} must be text.', status=400, code=f'invalid_{key}')
                vals[field] = value
        if vals.get('bxi_difficulty') and vals['bxi_difficulty'] not in ('easy', 'medium', 'hard'):
            return api_error('difficulty must be easy, medium or hard.', status=400, code='invalid_difficulty')
        links, error = _parse_links(payload.get('links'))
        if error:
            return error
        vals.update({
            'course_id': batch.course_id.id,
            'batch_id': batch.id,
            'subject_id': ids['subject_id'],
            'assignment_type': ids['assignment_type_id'],
            'faculty_id': faculty.id,
            'issued_date': payload.get('issued_date') or fields.Datetime.now(),
            'submission_date': payload['submission_date'],
            'allocation_ids': [(6, 0, students.ids)],
        })
        assignment, error = safe_create(request.env['op.assignment'].sudo(), vals)
        if error:
            return error
        _store_files(assignment, files)
        _store_links(assignment, links)
        return api_response(_assignment_dict(assignment, detail=True), status=201)

    @http.route('/api/v1/assignments/<int:assignment_id>/<any("publish", "finish", "cancel", "reset-to-draft"):action>',
                type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    @teacher_permission('homework')
    def transition(self, assignment_id, action, **kwargs):
        assignment = request.env['op.assignment'].sudo().browse(assignment_id)
        if not assignment.exists():
            return api_error('Assignment not found.', status=404, code='not_found')
        if not _can_manage(request.env, assignment):
            return api_error('Not authorized for this assignment.', status=403, code='forbidden')
        allowed_from = {'publish': ('draft',), 'finish': ('publish',), 'cancel': ('draft', 'publish'),
                        'reset-to-draft': ('cancel',)}
        if assignment.state not in allowed_from[action]:
            return api_error(f"Can't {action} an assignment that is {assignment.state}.",
                             status=400, code='invalid_transition')
        method = {'publish': 'act_publish', 'finish': 'act_finish', 'cancel': 'act_cancel',
                  'reset-to-draft': 'act_set_to_draft'}[action]
        _, error = call_action(assignment, method)
        if error:
            return error
        return api_response(_assignment_dict(assignment, detail=True))

    @http.route('/api/v1/assignments/<int:assignment_id>/update', type='http', auth='public', methods=['POST'],
                csrf=False)
    @require_auth
    @teacher_permission('homework')
    def update_assignment(self, assignment_id, **kwargs):
        """Edit homework that is a draft or published: any create field
        (name, description, marks, subject_id, assignment_type_id,
        issued_date, submission_date, the Task Details) plus `student_ids`,
        new files (multipart, or base64 `attachments`), new `links`
        [{"url", "name", "description"}], `attachment_descriptions`
        {"<id>": "Worksheet"} and `remove_attachment_ids` (files or links). Its section cannot change. A published
        homework never drops a student who has handed in, and moving its
        due date tells the families; students added to it get the "new
        homework" notice."""
        payload, files, error = parse_request()
        if error:
            return error
        assignment = request.env['op.assignment'].sudo().browse(assignment_id)
        if not assignment.exists():
            return api_error('Assignment not found.', status=404, code='not_found')
        if not _can_manage(request.env, assignment):
            return api_error('Not authorized for this assignment.', status=403, code='forbidden')
        if assignment.state not in ('draft', 'publish'):
            return api_error('Only a draft or published homework can be edited.', status=400, code='not_editable')
        if payload.get('batch_id') not in (None, '', assignment.batch_id.id, str(assignment.batch_id.id)):
            return api_error('The section cannot change: create a new homework instead.', status=400,
                             code='invalid_batch_id')
        vals = {}
        for key in CREATE_FIELDS:
            if key in payload:
                if key in ('name', 'description') and _blank(payload[key]):
                    return api_error(f'{key} cannot be empty.', status=400, code=f'missing_{key}')
                vals[key] = payload[key]
        for key, field in (('subject_id', 'op.subject'), ('assignment_type_id', 'grading.assignment.type')):
            if key in payload:
                record, error = resolve_record(request.env, field, payload[key], key)
                if error:
                    return error
                if not record:
                    return api_error(f'{key} is required.', status=400, code=f'missing_{key}')
                vals['subject_id' if key == 'subject_id' else 'assignment_type'] = record.id
        for key in ('issued_date', 'submission_date'):
            if key in payload:
                value, error = parse_datetime(payload[key], key)
                if error:
                    return error
                vals[key] = value
        for key, field in DETAIL_FIELDS.items():
            if key in payload:
                value = payload[key]
                if isinstance(value, list):
                    value = '\n'.join(str(line).strip() for line in value if str(line).strip())
                if value is not None and not isinstance(value, str):
                    return api_error(f'{key} must be text.', status=400, code=f'invalid_{key}')
                vals[field] = value or False
        if vals.get('bxi_difficulty') and vals['bxi_difficulty'] not in ('easy', 'medium', 'hard'):
            return api_error('difficulty must be easy, medium or hard.', status=400, code='invalid_difficulty')
        added = request.env['op.student']
        if 'student_ids' in payload:
            wanted, error = parse_ids(payload['student_ids'] or [], 'student_ids')
            if error:
                return error
            section = request.env['op.student.course'].sudo().search([
                ('batch_id', '=', assignment.batch_id.id), ('state', '=', 'running')]).student_id
            students = section.filtered(lambda s: s.id in wanted)
            if set(wanted) - set(students.ids):
                return api_error('Every student must be in the homework\'s section.', status=400,
                                 code='invalid_student_ids')
            if not students:
                return api_error('Choose at least one student.', status=400, code='missing_student_ids')
            handed_in = assignment.assignment_sub_line.student_id
            if handed_in - students:
                return api_error('%s already handed in and cannot be removed.' % ', '.join(
                    (handed_in - students).mapped('name')), status=400, code='has_submissions')
            added = students - assignment.allocation_ids
            vals['allocation_ids'] = [(6, 0, students.ids)]
        links, error = _parse_links(payload.get('links'))
        if error:
            return error
        labels, error = _parse_descriptions(payload.get('attachment_descriptions'), assignment)
        if error:
            return error
        remove_ids = []
        if payload.get('remove_attachment_ids'):
            remove_ids, error = parse_ids(payload['remove_attachment_ids'], 'remove_attachment_ids')
            if error:
                return error
        old_due = assignment.submission_date

        def apply():
            if vals:
                assignment.write(vals)
            for attachment in _attachments(assignment).filtered(lambda a: a.id in labels):
                attachment.description = labels[attachment.id]
            _attachments(assignment).filtered(lambda a: a.id in remove_ids).unlink()
            _store_files(assignment, files)
            _store_links(assignment, links)

        _, error = atomic(apply)
        if error:
            return error
        if assignment.state == 'publish':
            Notification = request.env['bxi.notification'].sudo()
            project = assignment.bxi_is_project
            due = fields.Datetime.to_string(assignment.submission_date) or '-'
            category = 'project' if project else 'homework'
            if added:
                Notification._notify(added._bxi_family_users(), ('New project: %s' if project else 'New homework: %s')
                                     % assignment.name, 'Due %s' % due, category=category, record=assignment)
            if old_due != assignment.submission_date:
                Notification._notify((assignment.allocation_ids - added)._bxi_family_users(),
                                     'Due date changed: %s' % assignment.name, 'Now due %s' % due,
                                     category=category, record=assignment)
        return api_response(_assignment_dict(assignment, detail=True))

    @http.route('/api/v1/assignments/<int:assignment_id>/delete', type='http', auth='public', methods=['POST'],
                csrf=False)
    @require_auth
    @teacher_permission('homework')
    def delete_assignment(self, assignment_id, **kwargs):
        """Delete a draft homework nobody has handed in, with its files. A
        published one is cancelled instead (POST .../cancel)."""
        assignment = request.env['op.assignment'].sudo().browse(assignment_id)
        if not assignment.exists():
            return api_error('Assignment not found.', status=404, code='not_found')
        if not _can_manage(request.env, assignment):
            return api_error('Not authorized for this assignment.', status=403, code='forbidden')
        if assignment.state != 'draft':
            return api_error('Only a draft can be deleted: cancel a published homework instead.', status=400,
                             code='not_draft')
        if assignment.assignment_sub_line:
            return api_error('Students have handed it in: it cannot be deleted.', status=400, code='has_submissions')

        def remove():
            _attachments(assignment).unlink()
            assignment.unlink()

        _, error = atomic(remove)
        if error:
            return error
        return api_response({'id': assignment_id, 'deleted': True})

    @http.route('/api/v1/assignments/<int:assignment_id>/submissions', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def list_submissions(self, assignment_id, **kwargs):
        assignment = request.env['op.assignment'].sudo().browse(assignment_id)
        if not assignment.exists():
            return api_error('Assignment not found.', status=404, code='not_found')
        if not _can_manage(request.env, assignment):
            return api_error('Not authorized for this assignment.', status=403, code='forbidden')
        by_student = {s.student_id.id: s for s in assignment.assignment_sub_line}
        return api_response({
            'assignment': _assignment_dict(assignment),
            'submissions': [dict(
                _submission_dict(by_student[s.id]) if s.id in by_student else {'id': None, 'state': 'not_submitted'},
                student=ref(s), roll_number=running_enrollment(s).roll_number or None,
            ) for s in assignment.allocation_ids],
        })

    @http.route('/api/v1/assignments/submissions/<int:submission_id>/<any("accept", "reject", "request-changes"):action>',
                type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    @teacher_permission('evaluate_assignments')
    def review_submission(self, submission_id, action, **kwargs):
        submission = request.env['op.assignment.sub.line'].sudo().browse(submission_id)
        if not submission.exists():
            return api_error('Submission not found.', status=404, code='not_found')
        if not _can_manage(request.env, submission.assignment_id):
            return api_error('Not authorized for this submission.', status=403, code='forbidden')
        if submission.state != 'submit':
            return api_error('Only a submitted homework can be reviewed.', status=400, code='invalid_transition')
        payload = json_body() or {}
        vals = {}
        if payload.get('note') is not None:
            vals['note'] = payload['note']
        if action == 'accept' and payload.get('marks') is not None:
            vals['marks'] = payload['marks']
        if vals:
            _, error = call_action(submission, 'write', vals=vals)
            if error:
                return error
        method = {'accept': 'act_accept', 'reject': 'act_reject', 'request-changes': 'act_change_req'}[action]
        _, error = call_action(submission, method)
        if error:
            return error
        return api_response(_submission_dict(submission))

    # -- helpers ------------------------------------------------------------

    @staticmethod
    def _resolve(assignment_id, student_id):
        """(assignment, student_or_None, error): a teacher/manager of the
        assignment sees it as-is; family sees it only once published and
        allocated to the given (or their only) student."""
        assignment = request.env['op.assignment'].sudo().browse(assignment_id)
        if not assignment.exists():
            return None, None, api_error('Assignment not found.', status=404, code='not_found')
        if _can_manage(request.env, assignment) and not student_id:
            return assignment, None, None
        if not student_id:
            students = school_context(request.env)['students'] & assignment.allocation_ids
            if len(students) != 1:
                return None, None, api_error('student_id is required.', status=400, code='missing_student_id')
            student_id = students.id
        student, error = get_viewable_student(request.env, student_id)
        if error:
            return None, None, error
        if student not in assignment.allocation_ids or assignment.state not in FAMILY_VISIBLE_STATES:
            return None, None, api_error('Assignment not found.', status=404, code='not_found')
        return assignment, student, None
