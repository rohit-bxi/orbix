# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""Multimedia Submission Tools: every student of the teacher's homework
and projects with on time / late / pending, the hand-in's files, the
review (letter grade, marks, comments, saved as a draft or submitted) and
reminders to the students who have not handed in."""
import io
import zipfile

from odoo import _, fields, http
from odoo.http import request

from odoo.addons.bxi_api.controllers.auth import api_error, api_file_response, api_response, require_auth

from .assignment import _assignment_dict, _attachment_list, _can_manage
from .common import (
    atomic, date_str, json_body, parse_ids, parse_pagination, ref, resolve_record, running_enrollments,
    teacher_permission,
)
from .teacher_insights import grade_of, section_filters, teacher_scope

HANDED_IN = ('submit', 'accept', 'reject', 'change')
STATUSES = ('on_time', 'late', 'pending')
REVIEW_STATES = ('to_review', 'draft', 'reviewed', 'rejected', 'changes_requested', 'not_submitted')
KINDS = ('all', 'homework', 'project')
STATUS_LABELS = [('all', 'All'), ('on_time', 'On time'), ('late', 'Late'), ('pending', 'Pending')]
COMMENT_SECTIONS = [('strengths', 'Strengths'), ('improvements', 'Area of Improvement'),
                    ('suggestions', 'Suggestions')]
COMMENT_TEMPLATE = '\n'.join('%s:' % label for _key, label in COMMENT_SECTIONS)
REPORT_TYPES = ('pdf', 'document')


def _class_label(section):
    """"10A": the class and the section, as the screen's Class dropdown."""
    return '%s%s' % (section.course_id.name or '', section.name or '')


def _student_extra(student):
    return {'student_email': student.email or None,
            'photo_url': '/api/v1/students/%d/photo' % student.id if student.image_512 else None}


def _filters(assignments):
    """The dropdowns: Class (sections) with their subjects, Project (the
    homework / projects), Submission Status."""
    classes = {}
    for assignment in assignments:
        section = assignment.batch_id
        if not section:
            continue
        entry = classes.setdefault(section.id, {'id': section.id, 'name': _class_label(section),
                                                'section': ref(section), 'subjects': []})
        if assignment.subject_id and ref(assignment.subject_id) not in entry['subjects']:
            entry['subjects'].append(ref(assignment.subject_id))
    return {'classes': sorted(classes.values(), key=lambda c: c['name']),
            'statuses': [{'key': key, 'label': label} for key, label in STATUS_LABELS]}


def _compose_comments(payload):
    """The review comments: "comments" as given, or the Strengths / Area of
    Improvement / Suggestions parts put together under their headings."""
    if 'comments' in payload or not any(key in payload for key, _label in COMMENT_SECTIONS):
        return payload.get('comments'), None
    parts = []
    for key, label in COMMENT_SECTIONS:
        value = payload.get(key)
        if value in (None, ''):
            continue
        if not isinstance(value, str):
            return None, api_error('%s must be text.' % key, status=400, code='invalid_%s' % key)
        parts.append('%s: %s' % (label, value.strip()))
    return '\n'.join(parts) or None, None


def _review_state(line):
    if not line or line.state not in HANDED_IN:
        return 'not_submitted'
    if line.state == 'accept':
        return 'reviewed'
    if line.state == 'reject':
        return 'rejected'
    if line.state == 'change':
        return 'changes_requested'
    return 'draft' if line.bxi_review_draft else 'to_review'


def _row(assignment, student, line, enrollment, reminded):
    handed_in = bool(line and line.state in HANDED_IN)
    draft = bool(line and line.bxi_review_draft and line.state == 'submit')
    return {
        'assignment': {'id': assignment.id, 'name': assignment.name, 'is_project': assignment.bxi_is_project,
                       'due': date_str(assignment.submission_date), 'max_marks': assignment.marks},
        'student': ref(student),
        'roll_number': enrollment.roll_number if enrollment else None,
        'submission_id': line.id if line else None,
        'status': ('late' if line.bxi_is_late else 'on_time') if handed_in else 'pending',
        'review_state': _review_state(line),
        'submitted_at': date_str(line.submission_date) if handed_in else None,
        'file_count': len(_attachment_list(line)) if line else 0,
        'marks': line.marks if line and line.state == 'accept' else (line.bxi_draft_marks if draft else None),
        'grade': line.bxi_grade or None if line else None,
        'comments': line.bxi_review_comments or None if line else None,
        'reminded_today': student.id in reminded,
        **_student_extra(student),
    }


def _submission_detail(line):
    assignment = line.assignment_id
    attachments = [a if a['is_link'] else dict(a, url='/api/v1/assignments/attachments/%d' % a['id'])
                   for a in _attachment_list(line)]
    files = [a for a in attachments if not a['is_link']]
    report_file = next((a for a in files if a['kind'] in REPORT_TYPES), files[0] if files else None)
    return dict(
        _row(assignment, line.student_id, line, running_enrollments(line.env, line.student_id).get(line.student_id.id),
             set()),
        assignment=_assignment_dict(assignment, detail=True),
        description=line.description or None,
        attachments=attachments,
        # View Project Report: the student's write-up and their report file.
        report={'text': line.description or None, 'file': report_file},
        # Download File: the one file, or every file in a ZIP.
        download={'url': '/api/v1/teacher/submissions/%d/files' % line.id if files else None,
                  'file_count': len(files), 'is_zip': len(files) > 1},
        comment_template=COMMENT_TEMPLATE,
        comment_sections=[{'key': key, 'label': label} for key, label in COMMENT_SECTIONS],
        note=line.note or None,
        reviewed_on=date_str(line.bxi_reviewed_on),
        reviewed_by=ref(line.bxi_reviewed_by),
        grades=line.env['bxi.grade.scale'].sudo()._bxi_letters(),
    )


class BxiApiSupportTeacherReviewController(http.Controller):

    @http.route('/api/v1/teacher/submissions', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def submissions(self, **kwargs):
        """Every student of the matching homework and projects, handed in or
        not: ?section_id, ?subject_id, ?assignment_id, ?kind=all|homework|
        project, ?status=on_time|late|pending, ?review_state=to_review|
        draft|reviewed|rejected|changes_requested|not_submitted, ?q (student),
        paging. `assignments` fills the screen's dropdown."""
        env = request.env
        teacher, staff, error = teacher_scope(env, kwargs, required=False)
        if error:
            return error
        section, subject, error = section_filters(env, kwargs, teacher, staff, need_section=False)
        if error:
            return error
        limit, offset, error = parse_pagination(kwargs)
        if error:
            return error
        kind = kwargs.get('kind') or 'all'
        status = kwargs.get('status')
        review_state = kwargs.get('review_state')
        if kind not in KINDS:
            return api_error('kind must be all, homework or project.', status=400, code='invalid_kind')
        if status and status not in STATUSES:
            return api_error('status must be on_time, late or pending.', status=400, code='invalid_status')
        if review_state and review_state not in REVIEW_STATES:
            return api_error('review_state must be one of %s.' % ', '.join(REVIEW_STATES), status=400,
                             code='invalid_review_state')
        domain = [('state', 'in', ('publish', 'finish'))]
        if teacher:
            domain.append(('faculty_id', '=', teacher.id))
        all_assignments = env['op.assignment'].sudo().search(
            domain + ([('bxi_is_project', '=', kind == 'project')] if kind != 'all' else []))
        if section:
            domain.append(('batch_id', '=', section.id))
        if subject:
            domain.append(('subject_id', '=', subject.id))
        if kind != 'all':
            domain.append(('bxi_is_project', '=', kind == 'project'))
        Assignment = env['op.assignment'].sudo()
        assignments = Assignment.search(domain, order='submission_date desc, id desc')
        listed = assignments
        if kwargs.get('assignment_id'):
            chosen, error = resolve_record(env, 'op.assignment', kwargs['assignment_id'], 'assignment_id')
            if error:
                return error
            if not (_can_manage(env, chosen) or chosen in assignments):
                return api_error('Not authorized for this assignment.', status=403, code='forbidden')
            listed = chosen
        today = fields.Date.context_today(env.user)
        reminders = env['bxi.assignment.reminder'].sudo().search([
            ('assignment_id', 'in', listed.ids), ('sent_on', '=', today)])
        reminded = {}
        for reminder in reminders:
            reminded.setdefault(reminder.assignment_id.id, set()).add(reminder.student_id.id)
        enrollments = running_enrollments(env, listed.allocation_ids)
        q = (kwargs.get('q') or '').strip().lower()
        rows = []
        for assignment in listed:
            lines = {line.student_id.id: line for line in assignment.assignment_sub_line}
            for student in assignment.allocation_ids.sorted(
                    lambda s: (str(enrollments.get(s.id) and enrollments[s.id].roll_number or '').zfill(6), s.name)):
                if q and q not in (student.name or '').lower():
                    continue
                rows.append(_row(assignment, student, lines.get(student.id), enrollments.get(student.id),
                                 reminded.get(assignment.id, set())))
        summary = {key: 0 for key in STATUSES + ('to_review', 'reviewed')}
        for row in rows:
            summary[row['status']] += 1
            if row['review_state'] in ('to_review', 'draft'):
                summary['to_review'] += 1
            elif row['review_state'] == 'reviewed':
                summary['reviewed'] += 1
        summary['total'] = len(rows)
        if status:
            rows = [r for r in rows if r['status'] == status]
        if review_state:
            rows = [r for r in rows if r['review_state'] == review_state]
        return api_response({
            'summary': summary,
            'assignments': [{'id': a.id, 'name': a.name, 'is_project': a.bxi_is_project,
                             'section': ref(a.batch_id), 'subject': ref(a.subject_id),
                             'due': date_str(a.submission_date)} for a in assignments],
            'grades': env['bxi.grade.scale'].sudo()._bxi_letters(),
            'filters': _filters(all_assignments),
            'submissions': rows[offset:offset + limit],
        }, meta={'total': len(rows), 'limit': limit, 'offset': offset})

    def _line(self, submission_id):
        line = request.env['op.assignment.sub.line'].sudo().browse(submission_id).exists()
        if not line:
            return None, api_error('Submission not found.', status=404, code='not_found')
        if not _can_manage(request.env, line.assignment_id):
            return None, api_error('Not authorized for this submission.', status=403, code='forbidden')
        return line, None

    @http.route('/api/v1/teacher/submissions/<int:submission_id>', type='http', auth='public', methods=['GET'],
                csrf=False)
    @require_auth
    def submission(self, submission_id, **kwargs):
        """One hand-in: the work's text and files (download each from
        /api/v1/assignments/attachments/<id>), the homework, and the review
        so far."""
        line, error = self._line(submission_id)
        if error:
            return error
        return api_response(_submission_detail(line))

    @http.route('/api/v1/teacher/submissions/<int:submission_id>/files', type='http', auth='public',
                methods=['GET'], csrf=False)
    @require_auth
    def submission_files(self, submission_id, **kwargs):
        """Download File: the hand-in's file, or all its files in one ZIP
        (<student> - <homework>.zip) when there are several. Links are not
        included."""
        line, error = self._line(submission_id)
        if error:
            return error
        files = line.env['ir.attachment'].sudo().browse([a['id'] for a in _attachment_list(line) if not a['is_link']])
        if not files:
            return api_error('This hand-in has no files.', status=404, code='no_files')
        if len(files) == 1:
            return api_file_response(files.raw or b'', files.name, files.mimetype or 'application/octet-stream')
        buffer = io.BytesIO()
        used = set()
        with zipfile.ZipFile(buffer, 'w', zipfile.ZIP_DEFLATED) as archive:
            for attachment in files:
                name, number = attachment.name or 'file', 1
                while name in used:
                    number += 1
                    stem, dot, extension = (attachment.name or 'file').rpartition('.')
                    name = '%s (%d).%s' % (stem, number, extension) if dot else '%s (%d)' % (extension, number)
                used.add(name)
                archive.writestr(name, attachment.raw or b'')
        filename = '%s - %s.zip' % (line.student_id.name, line.assignment_id.name)
        return api_file_response(buffer.getvalue(), filename.replace('/', '-'), 'application/zip')

    @http.route('/api/v1/teacher/submissions/<int:submission_id>/review', type='http', auth='public',
                methods=['POST'], csrf=False)
    @require_auth
    @teacher_permission('evaluate_assignments')
    def review(self, submission_id, **kwargs):
        """{"marks"?, "grade"?, "comments"? (or "strengths", "improvements",
        "suggestions" - put together under their headings), "final"?
        (default true)}.
        final=false saves the review as a draft (the student sees nothing
        yet); final=true accepts the work with the marks, grade and
        comments and tells the family. Without "grade", it follows from
        the marks; "marks" is required to submit a homework that has
        marks."""
        line, error = self._line(submission_id)
        if error:
            return error
        if line.state != 'submit':
            return api_error('Only work that is handed in and not yet reviewed can be reviewed.', status=400,
                             code='invalid_transition')
        payload = json_body() or {}
        final = payload.get('final', True)
        if not isinstance(final, bool):
            return api_error('final must be true or false.', status=400, code='invalid_final')
        assignment = line.assignment_id
        marks = payload.get('marks', line.bxi_draft_marks if line.bxi_review_draft else None)
        if marks is not None:
            try:
                marks = float(marks)
            except (TypeError, ValueError):
                return api_error('marks must be a number.', status=400, code='invalid_marks')
            if marks < 0 or (assignment.marks and marks > assignment.marks):
                return api_error('marks must be between 0 and %g.' % assignment.marks, status=400,
                                 code='invalid_marks')
        if final and assignment.marks and marks is None:
            return api_error('marks is required.', status=400, code='missing_marks')
        letters = request.env['bxi.grade.scale'].sudo()._bxi_letters()
        grade = payload.get('grade', line.bxi_grade or None)
        if 'grade' not in payload and marks is not None and assignment.marks:
            grade = grade_of(request.env, 100.0 * marks / assignment.marks)
        if grade is not None and grade not in letters:
            return api_error('grade must be one of %s.' % ', '.join(letters), status=400, code='invalid_grade')
        comments, error = _compose_comments(payload)
        if error:
            return error
        if comments is None and 'comments' not in payload:
            comments = line.bxi_review_comments or None
        if comments is not None and not isinstance(comments, str):
            return api_error('comments must be text.', status=400, code='invalid_comments')
        vals = {'bxi_grade': grade or False, 'bxi_review_comments': comments or False,
                'bxi_reviewed_by': request.env.user.id, 'bxi_reviewed_on': fields.Datetime.now()}

        def apply():
            if final:
                vals.update({'bxi_review_draft': False, 'note': comments or line.note or False,
                             'marks': marks or 0.0, 'bxi_draft_marks': 0.0})
                line.write(vals)
                line.act_accept()
                student = line.student_id
                request.env['bxi.notification'].sudo()._notify(
                    student._bxi_family_users(), _('Marked: %s', assignment.name),
                    _('%(marks)s%(grade)s', marks='%g/%g' % (marks or 0, assignment.marks) if assignment.marks else '',
                      grade=(' - Grade %s' % grade) if grade else ''),
                    category='project' if assignment.bxi_is_project else 'homework', record=assignment)
            else:
                vals.update({'bxi_review_draft': True, 'bxi_draft_marks': marks or 0.0})
                line.write(vals)
            return True

        _done, error = atomic(apply)
        if error:
            return error
        return api_response(_submission_detail(line))

    @http.route('/api/v1/assignments/<int:assignment_id>/remind', type='http', auth='public', methods=['POST'],
                csrf=False)
    @require_auth
    @teacher_permission('homework')
    def remind(self, assignment_id, **kwargs):
        """{"student_ids"?}: remind the students (and their parents) who
        have not handed in - all of them, or the ones given. A student is
        reminded at most once a day per homework."""
        env = request.env
        assignment = env['op.assignment'].sudo().browse(assignment_id).exists()
        if not assignment:
            return api_error('Assignment not found.', status=404, code='not_found')
        if not _can_manage(env, assignment):
            return api_error('Not authorized for this assignment.', status=403, code='forbidden')
        if assignment.state != 'publish':
            return api_error('Only published homework that is still open can be reminded about.', status=400,
                             code='not_open')
        payload = json_body() or {}
        handed_in = assignment.assignment_sub_line.filtered(lambda l: l.state in HANDED_IN).student_id
        waiting = assignment.allocation_ids - handed_in
        if payload.get('student_ids'):
            wanted, error = parse_ids(payload['student_ids'], 'student_ids')
            if error:
                return error
            unknown = set(wanted) - set(assignment.allocation_ids.ids)
            if unknown:
                return api_error('Every student must be one the homework is set for.', status=400,
                                 code='invalid_student_ids')
            waiting = waiting.filtered(lambda s: s.id in wanted)
        today = fields.Date.context_today(env.user)
        Reminder = env['bxi.assignment.reminder'].sudo()
        already = Reminder.search([('assignment_id', '=', assignment.id), ('sent_on', '=', today),
                                   ('student_id', 'in', waiting.ids)]).student_id
        to_remind = waiting - already
        due = date_str(assignment.submission_date) or '-'
        kind = _('project') if assignment.bxi_is_project else _('homework')
        for student in to_remind:
            env['bxi.notification'].sudo()._notify(
                student._bxi_family_users(), _('Reminder: %s', assignment.name),
                _('Please hand in your %(kind)s. Due %(due)s.', kind=kind, due=due),
                category='homework_reminder', record=assignment)
        if to_remind:
            Reminder.create([{'assignment_id': assignment.id, 'student_id': s.id, 'sent_on': today}
                             for s in to_remind])
        return api_response({
            'reminded': [ref(s) for s in to_remind],
            'already_reminded_today': [ref(s) for s in already],
            'handed_in': len(handed_in),
        })
