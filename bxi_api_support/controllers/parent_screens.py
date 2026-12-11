# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""The parent app's screens, one call each: Dashboard (/parent/home),
Student Profile (+ PDF and its documents), Exam & Result, Assessment
Overview, the teachers to write to, Parent-Teacher Communication and Fees
& Payments. Each takes ?student_id= (a one-child parent may leave it out)
and reads the same records the student app and the office screens use.

Screens already served elsewhere and not repeated here: Attendance
(/parent/attendance?month=), Timetable (/parent/timetable), Calendar
(/calendar?month= + /student/study-tips), Academic Report Card
(/student/report-card), Help (/support/*), Settings (/me/preferences,
/me/data-export), sending a message (POST /messages/threads with
"subject" and "message") and paying (POST /payments/create-order with
"fees_detail_ids")."""
import calendar as month_calendar
from collections import OrderedDict
from datetime import timedelta

from odoo import fields, http
from odoo.http import request

from odoo.addons.bxi_api.controllers.auth import api_error, api_file_response, api_response, require_auth

from .academic import _ptm_dict
from .academic_admin import _school_tz
from .calendar import _local, student_calendar_items
from .common import (
    date_str, get_app_student, json_body, parse_int, ref, running_enrollment, school_context,
)
from .profile import student_summary
from .student_documents import _links as _document_links
from .student_report_card import _current_year, _remark_dict, _section_teachers, _teaches, _year
from ..models.report_card import _score_label

HOME_EVENT_DAYS = 45
HOME_EVENTS = 6
HOME_EVENT_TYPES = ('event', 'ptm', 'exam', 'holiday')
RECENT_ASSESSMENTS = 10
UPCOMING_ASSESSMENTS = 20
COMMUNICATION_MESSAGES = 10
MAX_PTM_REMARK = 1000
REMARK_STAFF_GROUPS = ('bxi_academic_management.group_academic_coordinator',
                       'bxi_academic_management.group_academic_manager', 'base.group_system')

# Profile > Document: the four cards and where each one's files come from -
# the office's typed sets on the student, the family's own uploads (by
# type), and the ID-verification upload when it is of that kind.
DOCUMENT_SLOTS = (
    ('birth_certificate', 'Birth Certificate', ('birth_certificate_ids',), ('birth_certificate',),
     ('birth_certificate',)),
    ('aadhaar_card', 'Aadhaar Card', (), (), ('aadhaar',)),
    ('id_proof', 'ID Proof', (), ('id_proof',), ('pan', 'passport', 'driving_licence', 'voter_id', 'other')),
    ('previous_report_card', 'Previous Report Card', ('previous_school_certificate_ids', 'transfer_certificate_ids'),
     ('marksheet', 'transcript', 'transfer_certificate'), ()),
)


# -- shared bits ----------------------------------------------------------------------


def _photo_url(student):
    return '/api/v1/students/%s/photo' % student.id if student.image_128 else None


def _header(student, year=None):
    enrollment = running_enrollment(student)
    return {
        'id': student.id, 'name': student.name, 'class': ref(enrollment.course_id), 'section': ref(enrollment.batch_id),
        'class_label': ' – '.join(part for part in (enrollment.course_id.name, enrollment.batch_id.name) if part)
        or None,
        'roll_number': enrollment.roll_number or None,
        'academic_year': ref(enrollment.academic_years_id or year),
        'photo_url': _photo_url(student),
    }


def _local_times(tz, begin, finish):
    begin_local, finish_local = _local(tz, begin), _local(tz, finish)
    return {'start': date_str(begin), 'end': date_str(finish),
            'start_local': date_str(begin_local), 'end_local': date_str(finish_local),
            'date': date_str(begin_local.date()) if begin_local else None}


def _progress(student, year):
    """Academic Progress: each subject's share of marks in the year's
    published results, and the newest remark."""
    card = student._bxi_report_card(year)
    remarks = card['remarks']
    return card, {
        'subjects': [{'subject': row['subject'], 'percentage': row['percentage'], 'grade': row['grade']}
                     for row in card['subjects']],
        'average_score': card['summary']['average_score'],
        'teacher_remark': remarks[0] if remarks else None,
    }


def _fee_lines(env, student, year=None):
    domain = [('student_id', '=', student.id)]
    lines = env['op.student.fees.details'].sudo().search(domain, order='date, id')
    if year:
        lines = lines.filtered(lambda l: not l.date or year.start_date <= l.date <= year.end_date)
    return lines


def _fee_status(line):
    if line.amount_pending <= 0.01:
        return 'paid'
    if line.days_overdue > 0:
        return 'overdue'
    if line.amount_paid > 0.01:
        return 'partially_paid'
    return 'pending'


def _period_label(line):
    if not line.date:
        return line.product_id.display_name or line.structure_id.display_name or None
    return '%s %s' % (month_calendar.month_name[line.date.month], line.date.year)


def _installment(line):
    return {
        'id': line.id,
        'label': _period_label(line),
        'fee_category': line.product_id.display_name or None,
        'structure': line.structure_id.display_name or None,
        'due_date': date_str(line.date),
        'amount': line.total_payable,
        'amount_paid': line.amount_paid,
        'amount_pending': line.amount_pending,
        'late_fee_amount': line.late_fee_amount,
        'days_overdue': line.days_overdue,
        'status': _fee_status(line),
        'selectable': line.amount_pending > 0.01,
        'receipt_url': '/api/v1/fees/details/%s/receipt' % line.id if line.amount_paid > 0.01 else None,
    }


def _next_due(lines):
    pending = lines.filtered(lambda l: l.amount_pending > 0.01)
    line = pending.sorted(lambda l: (l.date or fields.Date.today(), l.id))[:1]
    return dict(_installment(line), label=line.product_id.display_name or _period_label(line)) if line else None


def _attendance_month(student, tz):
    today = _local(tz, fields.Datetime.now()).date()
    first = today.replace(day=1)
    if not hasattr(student, '_get_attendance_rows'):
        return None
    summary = student._summarize_attendance_rows(student._get_attendance_rows(first, today))
    return {'month': first.strftime('%Y-%m'), 'total': summary['total'], 'present': summary['present'],
            'absent': summary['absent'], 'late': summary['late'], 'percentage': summary['percentage']}


def _teacher_role(teacher, subjects, batch):
    if batch and batch.class_teacher_id == teacher:
        return 'Class Teacher'
    names = [s.name for s in subjects if s.name]
    return '%s Teacher' % ', '.join(sorted(names)) if names else 'Teacher'


def _teachers(env, student):
    """[(teacher, role, subjects)] of the student's section, class teacher first."""
    batch = running_enrollment(student).batch_id
    rows = [(teacher, _teacher_role(teacher, subjects, batch), subjects)
            for teacher, subjects in _section_teachers(env, student).items()]
    rows.sort(key=lambda row: (row[1] != 'Class Teacher', row[0].name or ''))
    return rows


def _family_only(env, student):
    return student in school_context(env)['students']


def _board(env, enrollment):
    if not enrollment.course_id or 'bxi.curriculum' not in env:
        return None
    curriculum = env['bxi.curriculum'].sudo().search(
        [('class_ids', 'in', enrollment.course_id.id), ('approval_status', '=', 'approved')], limit=1) or \
        env['bxi.curriculum'].sudo().search([('class_ids', 'in', enrollment.course_id.id)], limit=1)
    return ref(curriculum.board_id)


def _selection_label(record, field):
    value = record[field]
    return dict(record._fields[field]._description_selection(record.env)).get(value) if value else None


def _parents_block(env, student):
    parents = env['op.parent'].sudo().search([('student_ids', 'in', student.id)])
    rows = []
    for parent in parents:
        relationship = parent._bxi_relationship_for(student)
        rows.append({
            'id': parent.id, 'name': parent.name.name, 'relationship': ref(relationship),
            'mobile': parent.mobile or parent.name.phone or None,
            'email': parent.email or parent.name.email or None,
        })

    def first(word):
        return next((row for row in rows if row['relationship'] and word in row['relationship']['name'].lower()), None)
    father, mother = first('father'), first('mother')
    primary = father or mother or (rows[0] if rows else None)
    return {
        'father_name': father['name'] if father else None,
        'mother_name': mother['name'] if mother else None,
        'contact_number': primary['mobile'] if primary else None,
        'email': primary['email'] if primary else None,
        'parents': rows,
    }


def _document_slots(env, student):
    family_docs = env['bxi.student.document'].sudo().search([('student_id', '=', student.id)]) \
        if 'bxi.student.document' in env else env['ir.attachment']
    id_type = student.id_document_type if 'id_document_type' in student._fields else False
    id_files = student.id_document_ids if 'id_document_ids' in student._fields else env['ir.attachment']
    slots = []
    for key, label, office_fields, family_types, id_types in DOCUMENT_SLOTS:
        files = []
        for field in office_fields:
            if field in student._fields:
                files += [{
                    'id': attachment.id, 'name': attachment.name, 'mimetype': attachment.mimetype or None,
                    'source': 'school', 'status': None,
                    'url': '/api/v1/parent/profile/documents/%s?student_id=%s' % (attachment.id, student.id),
                } for attachment in student[field]]
        if id_type and id_type in id_types:
            files += [{
                'id': attachment.id, 'name': attachment.name, 'mimetype': attachment.mimetype or None,
                'source': 'id_verification', 'status': student.id_document_status or None,
                'url': '/api/v1/parent/profile/documents/%s?student_id=%s' % (attachment.id, student.id),
            } for attachment in id_files]
        for document in family_docs.filtered(lambda d, types=family_types: d.doc_type in types):
            # The family's uploads open only from a signed link (as on the
            # Upload Document screen); it lasts LINK_TTL.
            links = _document_links(document)
            files.append({
                'id': document.id, 'name': document.name, 'mimetype': document.mimetype or None,
                'source': 'family', 'status': document.state, 'url': links['view_url'],
                'download_url': links['download_url'], 'expires_at': links['expires_at'],
            })
        slot = {'key': key, 'label': label, 'uploaded': bool(files), 'files': files}
        if key == 'aadhaar_card':
            slot['number'] = student.bxi_aadhaar_masked if 'bxi_aadhaar_masked' in student._fields else None
        slots.append(slot)
    return slots


def _profile(env, student):
    enrollment = running_enrollment(student)
    company = env.company
    contact = student.emergency_contact
    return {
        'student': dict(_header(student), admission_number=student.gr_no or None,
                        admission_date=date_str(student.admission_date)),
        'basic_details': {
            'birth_date': date_str(student.birth_date), 'gender': ref_label(student, 'gender'),
            'blood_group': student.blood_group or None, 'nationality': ref(student.nationality),
        },
        'school_details': {
            'school_name': company.name,
            'board': _board(env, enrollment),
            'medium': student.bxi_medium or company.bxi_school_medium or None,
            'house': student.bxi_house or None,
        },
        'parent_guardian': _parents_block(env, student),
        'emergency': {
            'name': contact.name if contact else None,
            'phone': (contact.phone or None) if contact else None,
            'relationship': student.emergency_contact_relation or None,
        },
        'documents': _document_slots(env, student),
        'pdf_url': '/api/v1/parent/profile/pdf?student_id=%s' % student.id,
    }


def ref_label(record, field):
    value = record[field]
    return {'key': value, 'label': _selection_label(record, field)} if value else None


def _exam_dict(tz, exam):
    session = exam.session_id
    syllabus = []
    if 'bxi_schedule_id' in exam._fields and 'chapter_ids' in exam.bxi_schedule_id._fields:
        syllabus = exam.bxi_schedule_id.chapter_ids.mapped('name')
    return dict({
        'id': exam.id, 'name': exam.name, 'subject': ref(exam.subject_id),
        'session': ref(session), 'exam_type': ref(session.exam_type), 'total_marks': exam.total_marks,
        'syllabus': syllabus,
    }, **_local_times(tz, exam.start_time, exam.end_time))


def _upcoming_exams(env, student, now):
    enrollment = running_enrollment(student)
    if not enrollment:
        return env['op.exam']
    return env['op.exam'].sudo().search([
        ('session_id.course_id', '=', enrollment.course_id.id),
        '|', ('session_id.batch_id', '=', False), ('session_id.batch_id', '=', enrollment.batch_id.id),
        ('session_id.state', 'in', ('schedule', 'held')), ('state', 'not in', ('cancel', 'done')),
        ('end_time', '>=', now),
    ], order='start_time, id')


def _published_lines(env, student, year=None):
    domain = [('student_id', '=', student.id)] + student._bxi_result_domain(year)
    return env['op.result.line'].sudo().search(domain)


def _result_row(line):
    total = line.exam_id.total_marks
    return {
        'id': line.id, 'subject': ref(line.exam_id.subject_id), 'exam': ref(line.exam_id),
        'marks': line.marks, 'total_marks': total,
        'percentage': round(100.0 * line.marks / total, 1) if total else None,
        'grade': line.grade or None, 'status': line.status or None,
    }


def _trend(card):
    """'improving' / 'declining' / 'steady' from the last two exam
    sessions' overall percentages (None with fewer than two)."""
    values = [row['percentage'] for row in card['exam_breakdown'] if row['percentage'] is not None]
    if len(values) < 2:
        return {'key': None, 'label': None, 'change': None}
    change = round(values[-1] - values[-2], 1)
    key = 'improving' if change >= 1 else 'declining' if change <= -1 else 'steady'
    return {'key': key, 'label': key.capitalize(), 'change': change}


def _thread_domain(env, student):
    parent = school_context(env)['parent']
    domain = [('student_id', '=', student.id)]
    if parent:
        domain += [('parent_id', 'in', [parent.id, False])]
    return domain


def _covering_meetings(env, enrollment, domain):
    meetings = env['bxi.ptm.meeting'].sudo().search(
        [('class_ids', 'in', enrollment.course_id.id)] + domain)
    return meetings.filtered(lambda m: m._bxi_covers(enrollment.course_id, enrollment.batch_id))


def _ptm_brief(tz, meeting):
    return dict({
        'id': meeting.id, 'name': meeting.name, 'venue': meeting.venue or None,
        'mode': ref_label(meeting, 'mode') if 'mode' in meeting._fields else None,
        'meeting_url': meeting.meeting_url or None if 'meeting_url' in meeting._fields else None,
    }, **_local_times(tz, meeting.start_datetime, meeting.end_datetime))


def _ptm_remark_dict(remark):
    return {'id': remark.id, 'meeting': ref(remark.meeting_id), 'student': ref(remark.student_id),
            'teacher': ref(remark.faculty_id), 'remark': remark.remark, 'date': date_str(remark.meeting_date)}


class BxiApiSupportParentScreensController(http.Controller):

    # -- Dashboard ------------------------------------------------------------------

    @http.route('/api/v1/parent/home', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def home(self, student_id=None, **kwargs):
        """The Dashboard: the children to switch between, the chosen
        child, Academic Progress (+ newest remark), Upcoming Events, the
        next fee due and this month's attendance. Its Timetable and
        attendance calendar come from the links in `links`."""
        env = request.env
        student, error = get_app_student(env, student_id)
        if error:
            return error
        tz = _school_tz(env(su=True))
        year = _current_year(env)
        _card, progress = _progress(student, year)
        now = fields.Datetime.now()
        items = student_calendar_items(env, student, tz, now, now + timedelta(days=HOME_EVENT_DAYS))
        items = sorted((item for item in items if item['type'] in HOME_EVENT_TYPES and (item['end'] or '') >= date_str(now)),
                       key=lambda item: (item['start'] or '', item['id']))[:HOME_EVENTS]
        lines = _fee_lines(env, student)
        today = _local(tz, now).date()
        week_start = today - timedelta(days=today.weekday())
        children = school_context(env)['students']
        return api_response({
            'children': [dict(student_summary(child), photo_url=_photo_url(child), selected=child == student)
                         for child in children],
            'student': _header(student, year),
            'academic_progress': progress,
            'upcoming_events': items,
            'fees': {
                'next_due': _next_due(lines),
                'total_pending': round(sum(lines.mapped('amount_pending')), 2),
                'overdue_amount': round(sum(lines.filtered(lambda l: l.days_overdue > 0).mapped('amount_pending')), 2),
            },
            'attendance': _attendance_month(student, tz),
            'links': {
                'timetable': '/api/v1/parent/timetable?student_id=%s&date_from=%s 00:00:00&date_to=%s 23:59:59' % (
                    student.id, week_start, week_start + timedelta(days=6)),
                'attendance_calendar': '/api/v1/parent/attendance?student_id=%s&month=%s' % (
                    student.id, today.strftime('%Y-%m')),
                'profile': '/api/v1/parent/profile?student_id=%s' % student.id,
            },
        })

    # -- Student Profile ------------------------------------------------------------

    @http.route('/api/v1/parent/profile', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def profile(self, student_id=None, **kwargs):
        """Student Profile: header, Basic / School / Parent-Guardian /
        Emergency details and the four document cards."""
        student, error = get_app_student(request.env, student_id)
        if error:
            return error
        return api_response(_profile(request.env, student))

    @http.route('/api/v1/parent/profile/pdf', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def profile_pdf(self, student_id=None, **kwargs):
        """Download Profile PDF."""
        env = request.env
        student, error = get_app_student(env, student_id)
        if error:
            return error
        pdf, _type = env['ir.actions.report'].sudo()._render_qweb_pdf(
            'bxi_api_support.action_report_parent_student_profile', student.ids,
            data={'profile': _profile(env, student)})
        return api_file_response(pdf, 'Student Profile - %s.pdf' % student.name)

    @http.route('/api/v1/parent/profile/documents/<int:attachment_id>', type='http', auth='public', methods=['GET'],
                csrf=False)
    @require_auth
    def profile_document(self, attachment_id, student_id=None, **kwargs):
        """One school-held file of a Document card (the family's own
        uploads open from /student/documents/<id>/file)."""
        env = request.env
        student, error = get_app_student(env, student_id)
        if error:
            return error
        attachments = env['ir.attachment'].sudo()
        for field in ('birth_certificate_ids', 'previous_school_certificate_ids', 'transfer_certificate_ids',
                      'id_document_ids'):
            if field in student._fields:
                attachments |= student[field]
        attachment = attachments.filtered(lambda a: a.id == attachment_id)
        if not attachment:
            return api_error('Document not found.', status=404, code='not_found')
        return api_file_response(attachment.raw or b'', attachment.name,
                                 attachment.mimetype or 'application/octet-stream')

    # -- Exam & Result --------------------------------------------------------------

    @http.route('/api/v1/parent/exams', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def exams(self, student_id=None, academic_year_id=None, **kwargs):
        """Exam & Result: Upcoming Exams, Marks Overview (the newest
        published exam), Report Cards by exam (Available / Pending) and
        Academic Progress."""
        env = request.env
        student, error = get_app_student(env, student_id)
        if error:
            return error
        year, error = _year(env, academic_year_id)
        if error:
            return error
        tz = _school_tz(env(su=True))
        card, progress = _progress(student, year)

        lines = _published_lines(env, student, year)
        latest = None
        if lines:
            newest = lines.sorted(lambda l: (l.session_id.start_date or fields.Date.today(), l.session_id.id))[-1]
            session_lines = lines.filtered(lambda l: l.session_id == newest.session_id)
            latest = {
                'session': ref(newest.session_id), 'exam_type': ref(newest.session_id.exam_type),
                'results': [_result_row(line) for line in session_lines.sorted(lambda l: l.exam_id.subject_id.name or '')],
                'marksheet_line_id': newest.marksheet_line_id.id,
            }

        terms = []
        sessions = student._bxi_class_sessions(year).sorted(lambda s: (s.start_date or fields.Date.today(), s.id))
        marksheets = env['op.marksheet.line'].sudo().search([
            ('student_id', '=', student.id), ('marksheet_reg_id.exam_session_id', 'in', sessions.ids)])
        for session in sessions:
            line = marksheets.filtered(lambda m, s=session: m.marksheet_reg_id.exam_session_id == s
                                       and m.marksheet_reg_id.state == 'validated')[:1]
            terms.append({
                'session': ref(session), 'exam_type': ref(session.exam_type),
                'start_date': date_str(session.start_date), 'end_date': date_str(session.end_date),
                'status': 'available' if line else 'pending',
                'marksheet_line_id': line.id or None,
                'pdf_url': '/api/v1/exams/report-card/%s' % line.id if line else None,
            })
        return api_response({
            'student': _header(student, year),
            'academic_year': ref(year),
            'upcoming_exams': [_exam_dict(tz, exam) for exam in _upcoming_exams(env, student, fields.Datetime.now())],
            'marks_overview': latest,
            'report_cards': {
                'terms': terms,
                'full_year_pdf_url': '/api/v1/student/report-card/pdf?student_id=%s%s' % (
                    student.id, '&academic_year_id=%s' % year.id if year else '') if card['subjects'] else None,
            },
            'academic_progress': progress,
        })

    # -- Assessment Overview --------------------------------------------------------

    @http.route('/api/v1/parent/assessments', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def assessments(self, student_id=None, **kwargs):
        """Assessment Overview: Upcoming Assessment (exams, online tests
        and homework of every kind, with syllabus / topic), Recent
        Assessment (marked), Subject-wise Performance with each subject's
        teacher remarks, and the Overall Assessment Insight."""
        env = request.env
        student, error = get_app_student(env, student_id)
        if error:
            return error
        tz = _school_tz(env(su=True))
        year = _current_year(env)
        now = fields.Datetime.now()
        today = _local(tz, now).date()
        upcoming = []
        for exam in _upcoming_exams(env, student, now):
            data = _exam_dict(tz, exam)
            upcoming.append({
                'kind': 'exam', 'id': exam.id,
                'type_label': exam.session_id.exam_type.name or 'Exam',
                'title': '%s – %s' % (exam.subject_id.name, exam.session_id.exam_type.name or exam.session_id.name)
                if exam.subject_id else exam.name,
                'subject': ref(exam.subject_id), 'date': data['date'], 'start_local': data['start_local'],
                'syllabus': data['syllabus'], 'topic': None,
            })
        if 'bxi.assessment.session' in env:
            for session in env['bxi.assessment.session'].sudo().search([
                    ('student_ids', 'in', student.id), ('state', 'not in', ('cancelled', 'done')),
                    ('exam_date', '>=', today)], order='exam_date, exam_time'):
                exam = session.exam_id
                upcoming.append({
                    'kind': 'online_test', 'id': session.id, 'type_label': 'Class Test',
                    'title': exam.name, 'subject': ref(exam.subject_id), 'date': date_str(session.exam_date),
                    'start_local': None,
                    'syllabus': exam.chapter_ids.mapped('name') if 'chapter_ids' in exam._fields else [],
                    'topic': None,
                })
        for assignment in env['op.assignment'].sudo().search([
                ('allocation_ids', 'in', student.id), ('state', '=', 'publish'),
                ('submission_date', '>=', now)], order='submission_date'):
            begin = _local(tz, assignment.submission_date)
            description = ' '.join((assignment.description or '').split())
            upcoming.append({
                'kind': 'assignment', 'id': assignment.id,
                'type_label': assignment.assignment_type.name or 'Homework',
                'title': assignment.name, 'subject': ref(assignment.subject_id),
                'date': date_str(begin.date()), 'start_local': date_str(begin), 'syllabus': [],
                'topic': (description[:120] + '…') if len(description) > 120 else (description or None),
            })
        upcoming.sort(key=lambda row: (row['date'] or '', row['kind'], row['id']))

        recent = []
        for line in _published_lines(env, student).sorted(lambda l: l.id, reverse=True)[:RECENT_ASSESSMENTS]:
            row = _result_row(line)
            recent.append(dict(row, kind='exam', title='%s – %s' % (
                line.exam_id.subject_id.name or '', line.session_id.exam_type.name or line.session_id.name),
                date=date_str(line.exam_id.start_time), status_label='Evaluated'))
        if 'bxi.assessment.submission' in env:
            for submission in env['bxi.assessment.submission'].sudo().search(
                    [('student_id', '=', student.id), ('status', 'in', ('auto_graded', 'reviewed'))],
                    order='submitted_at desc, id desc', limit=RECENT_ASSESSMENTS):
                recent.append({
                    'kind': 'online_test', 'id': submission.id, 'title': submission.exam_id.name,
                    'subject': ref(submission.exam_id.subject_id), 'exam': ref(submission.exam_id),
                    'marks': submission.total_score, 'total_marks': submission.max_score,
                    'percentage': round(100.0 * submission.total_score / submission.max_score, 1)
                    if submission.max_score else None,
                    'grade': None, 'status': 'evaluated', 'status_label': 'Evaluated',
                    'date': date_str(submission.submitted_at),
                })
        recent.sort(key=lambda row: row['date'] or '', reverse=True)

        card, progress = _progress(student, year)
        remarks = env['bxi.student.remark'].sudo().search(
            [('student_id', '=', student.id)] + ([('academic_year_id', '=', year.id)] if year else []))
        average = card['summary']['average_score']
        return api_response({
            'student': _header(student, year),
            'upcoming': upcoming[:UPCOMING_ASSESSMENTS],
            'recent': recent[:RECENT_ASSESSMENTS],
            'subject_performance': {
                'subjects': progress['subjects'],
                'remarks': [_remark_dict(r) for r in remarks],
            },
            'insight': {
                'performance_level': _score_label(average), 'average_score': average, 'trend': _trend(card),
            },
            'teachers_url': '/api/v1/parent/teachers?student_id=%s' % student.id,
        })

    # -- Teachers / Communication ---------------------------------------------------

    @http.route('/api/v1/parent/teachers', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def teachers(self, student_id=None, **kwargs):
        """"Select Teacher": the child's class teacher and subject teachers,
        with the conversation already open with each (if any)."""
        env = request.env
        student, error = get_app_student(env, student_id)
        if error:
            return error
        threads = env['bxi.message.thread'].sudo().search(_thread_domain(env, student))
        rows = []
        for teacher, role, subjects in _teachers(env, student):
            thread = threads.filtered(lambda t, f=teacher: t.teacher_id == f)[:1]
            rows.append({
                'id': teacher.id, 'name': teacher.name, 'role': role,
                'is_class_teacher': role == 'Class Teacher',
                'subjects': [ref(s) for s in subjects.sorted('name')],
                'thread_id': thread.id or None,
                'has_photo': bool(teacher.image_128) if 'image_128' in teacher._fields else False,
            })
        return api_response({'student': _header(student), 'teachers': rows})

    @http.route('/api/v1/parent/communication', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def communication(self, student_id=None, **kwargs):
        """Parent-Teacher Communication: Message from Teachers, PTM
        Information (upcoming + the previous one with what the teachers
        noted), Feedback & Remarks and Communication Status."""
        env = request.env
        student, error = get_app_student(env, student_id)
        if error:
            return error
        user = env.user
        tz = _school_tz(env(su=True))
        roles = {teacher: role for teacher, role, _subjects in _teachers(env, student)}
        threads = env['bxi.message.thread'].sudo().search(_thread_domain(env, student))
        teacher_users = threads.teacher_id.user_id
        messages = env['bxi.message'].sudo().search(
            [('thread_id', 'in', threads.ids), ('sender_user_id', 'in', teacher_users.ids)],
            order='create_date desc, id desc', limit=COMMUNICATION_MESSAGES)

        enrollment = running_enrollment(student)
        now = fields.Datetime.now()
        upcoming = previous = env['bxi.ptm.meeting']
        if enrollment:
            upcoming = _covering_meetings(env, enrollment, [('end_datetime', '>=', now)]).sorted('start_datetime')[:1]
            previous = _covering_meetings(env, enrollment, [('end_datetime', '<', now)]).sorted(
                'start_datetime', reverse=True)[:1]
        ptm_remarks = env['bxi.ptm.remark'].sudo().search(
            [('meeting_id', 'in', previous.ids), ('student_id', '=', student.id)]) if previous else []

        year = _current_year(env)
        remarks = env['bxi.student.remark'].sudo().search(
            [('student_id', '=', student.id)] + ([('academic_year_id', '=', year.id)] if year else []), limit=5)
        last_teacher = env['bxi.message'].sudo().search(
            [('thread_id', 'in', threads.ids), ('sender_user_id', 'in', teacher_users.ids)],
            order='create_date desc', limit=1)
        return api_response({
            'student': _header(student, year),
            'messages_from_teachers': [{
                'id': message.id, 'thread_id': message.thread_id.id,
                'teacher': ref(message.thread_id.teacher_id),
                'role': roles.get(message.thread_id.teacher_id, 'Teacher'),
                'subject': message.subject or message.thread_id.subject or None,
                'body': message.body, 'date': date_str(message.create_date), 'read': bool(message.read_at),
            } for message in messages],
            'ptm': {
                'upcoming': _ptm_brief(tz, upcoming) if upcoming else None,
                'previous': dict(_ptm_brief(tz, previous), remarks=[{
                    'teacher': ref(r.faculty_id), 'remark': r.remark} for r in ptm_remarks]) if previous else None,
            },
            'feedback': [_remark_dict(r) for r in remarks],
            'status': {
                'unread_messages': sum(thread._unread_count_for(user) for thread in threads),
                'last_teacher_interaction': date_str(last_teacher.create_date) if last_teacher else None,
            },
            'teachers_url': '/api/v1/parent/teachers?student_id=%s' % student.id,
        })

    # -- PTM remarks (teachers / office) ---------------------------------------------

    def _remark_meeting(self, meeting_id):
        meeting = request.env['bxi.ptm.meeting'].sudo().browse(meeting_id).exists()
        if not meeting:
            return None, api_error('PTM not found.', status=404, code='not_found')
        return meeting, None

    @http.route('/api/v1/academic/ptm-meetings/<int:meeting_id>/remarks', type='http', auth='public',
                methods=['GET'], csrf=False)
    @require_auth
    def ptm_remarks(self, meeting_id, **kwargs):
        """The remarks written at a PTM: the office sees all, a teacher
        their own."""
        env = request.env
        meeting, error = self._remark_meeting(meeting_id)
        if error:
            return error
        domain = [('meeting_id', '=', meeting.id)]
        if not any(env.user.has_group(g) for g in REMARK_STAFF_GROUPS):
            faculty = school_context(env)['faculty']
            if not faculty:
                return api_error('Only teachers and the office can see PTM remarks here.', status=403,
                                 code='forbidden')
            domain.append(('faculty_id', '=', faculty.id))
        remarks = env['bxi.ptm.remark'].sudo().search(domain)
        return api_response({'meeting': _ptm_dict(meeting), 'remarks': [_ptm_remark_dict(r) for r in remarks]})

    @http.route('/api/v1/academic/ptm-meetings/<int:meeting_id>/remarks', type='http', auth='public',
                methods=['POST'], csrf=False)
    @require_auth
    def write_ptm_remark(self, meeting_id, **kwargs):
        """A teacher notes how a student's PTM went: {"student_id",
        "remark"}. Writing again replaces their remark. The parent app
        shows it under "Previous PTM"."""
        env = request.env
        meeting, error = self._remark_meeting(meeting_id)
        if error:
            return error
        faculty = school_context(env)['faculty']
        if not faculty:
            return api_error('Only a teacher can write a PTM remark.', status=403, code='forbidden')
        payload = json_body()
        student_id, error = parse_int(payload.get('student_id'), 'student_id')
        if error:
            return error
        student = env['op.student'].sudo().browse(student_id).exists()
        if not student:
            return api_error('Student not found.', status=404, code='not_found')
        enrollment = running_enrollment(student)
        if not enrollment or not meeting._bxi_covers(enrollment.course_id, enrollment.batch_id):
            return api_error('This PTM is not for this student\'s class.', status=400, code='not_invited')
        if not _teaches(env, faculty, student, None):
            return api_error('You do not teach this student.', status=403, code='forbidden')
        remark = payload.get('remark')
        if not isinstance(remark, str) or not remark.strip():
            return api_error('remark is required.', status=400, code='missing_remark')
        if len(remark) > MAX_PTM_REMARK:
            return api_error('remark can be at most %s characters.' % MAX_PTM_REMARK, status=400,
                             code='invalid_remark')
        Remark = env['bxi.ptm.remark'].sudo()
        existing = Remark.search([('meeting_id', '=', meeting.id), ('student_id', '=', student.id),
                                  ('faculty_id', '=', faculty.id)], limit=1)
        if existing:
            existing.remark = remark.strip()
            return api_response(_ptm_remark_dict(existing))
        record = Remark.create({'meeting_id': meeting.id, 'student_id': student.id, 'faculty_id': faculty.id,
                                'remark': remark.strip()})
        return api_response(_ptm_remark_dict(record), status=201)

    # -- Fees & Payments ------------------------------------------------------------

    @http.route('/api/v1/parent/fees', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def fees(self, student_id=None, academic_year_id=None, **kwargs):
        """Fees & Payments: Fee Details (each fee head and the total for
        the year), Fee Summary (the months / installments to tick, with
        due date and status), Payment History and what the payment screen
        needs. Pay the ticked lines with POST /payments/create-order
        {"fees_detail_ids": [...]}."""
        env = request.env
        student, error = get_app_student(env, student_id)
        if error:
            return error
        year, error = _year(env, academic_year_id)
        if error:
            return error
        lines = _fee_lines(env, student, year)
        heads = OrderedDict()
        for line in lines:
            elements = line.fees_line_id.fees_element_line if line.fees_line_id else env['op.fees.element']
            if elements:
                for element in elements:
                    name = element.product_id.display_name or 'Fee'
                    heads[name] = heads.get(name, 0.0) + line.amount * (element.value or 0.0) / 100.0
            else:
                name = line.product_id.display_name or line.structure_id.display_name or 'Fee'
                heads[name] = heads.get(name, 0.0) + line.amount
        installments = [_installment(line) for line in lines]
        currency = lines.currency_id[:1] or env.company.currency_id
        orders = env['bxi.payment.order'].sudo().search(
            [('student_id', '=', student.id), ('status', '=', 'paid')], limit=50) \
            if 'bxi.payment.order' in env else []
        client = env['bxi.razorpay.client'].sudo() if 'bxi.razorpay.client' in env else None
        configured = bool(client and client.is_configured())
        return api_response({
            'student': _header(student, year),
            'academic_year': ref(year),
            'currency': {'name': currency.name, 'symbol': currency.symbol},
            'fee_details': {
                'heads': [{'name': name, 'amount': round(amount, 2)} for name, amount in heads.items()],
                'total': round(sum(lines.mapped('total_payable')), 2),
            },
            'fee_summary': installments,
            'totals': {
                'total': round(sum(lines.mapped('total_payable')), 2),
                'paid': round(sum(lines.mapped('amount_paid')), 2),
                'pending': round(sum(lines.mapped('amount_pending')), 2),
                'overdue': round(sum(lines.filtered(lambda l: l.days_overdue > 0).mapped('amount_pending')), 2),
            },
            'next_due': _next_due(lines),
            'payment_history': [row for row in installments if row['status'] == 'paid'],
            'online_payments': [{
                'id': order.id, 'date': date_str(order.create_date), 'amount': order.amount,
                'fees_detail_ids': order.fees_detail_ids.ids or order.fees_detail_id.ids,
                'razorpay_payment_id': order.razorpay_payment_id or None,
            } for order in orders],
            'online_payment': {
                'available': configured,
                # Public by design: Razorpay Checkout needs it to open. Card,
                # UPI and saved-card details stay with Razorpay.
                'key_id': client._get_config()['key_id'] if configured and hasattr(client, '_get_config') else None,
                'create_order_url': '/api/v1/payments/create-order',
                'verify_url': '/api/v1/payments/verify',
            },
            'receipts_url': '/api/v1/fees/students/%s/receipts' % student.id,
        })
