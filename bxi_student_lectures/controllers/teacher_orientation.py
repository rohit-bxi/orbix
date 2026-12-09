# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""The teacher app's Orientation Schedule: the programs of the classes a
teacher teaches (filtered by class and academic year), one program with
its days, modules and resources and how far each of the teacher's
students is, the schedule PDF, and Notify Students & Parents."""
import pytz

from odoo import fields, http
from odoo.http import request
from odoo.tools import plaintext2html

from odoo.addons.bxi_api.controllers.auth import api_error, api_file_response, api_response, json_body, require_auth
from odoo.addons.bxi_api_support.controllers.academic_admin import _school_tz
from odoo.addons.bxi_api_support.controllers.common import (
    date_str, parse_pagination, ref, resolve_record, running_enrollment, section_label,
)
from odoo.addons.bxi_api_support.controllers.file_links import send_stream
from odoo.addons.bxi_api_support.controllers.teacher_attendance import _photo_url
from odoo.addons.bxi_api_support.controllers.teacher_insights import (
    attendance_counts, attendance_rate, grade_of, score_rows, student_averages, teacher_scope, teacher_sections,
)

from ..models.orientation_notice import AUDIENCES
from .common import lesson_row, text_of, totals
from .orientation import contacts_of, date_range_label, schedule_of, students_label, what_to_bring

BASE = '/api/v1/teacher/orientation'
NOTIFY_CATEGORY = 'orientation'
STATUSES = ('completed', 'in_progress', 'not_started')
MAX_MESSAGE = 1000


def _scope(env, kwargs):
    """(teacher or empty for staff, sections or None for all, error)."""
    teacher, staff, error = teacher_scope(env, kwargs, required=False)
    if error:
        return None, None, error
    if teacher:
        return teacher, teacher_sections(env, teacher), None
    return teacher, None, None


def _programs(env, sections, class_id=None, year=None):
    """Published orientation programs of the sections' classes (school-wide
    ones too); staff (sections None) see all."""
    domain = [('bxi_kind', '=', 'orientation'), ('is_published', '=', True),
              ('bxi_company_id', 'in', [False, env.company.id])]
    if sections is not None:
        domain += ['|', ('bxi_class_ids', '=', False), ('bxi_class_ids', 'in', sections.course_id.ids or [0])]
    if class_id:
        domain += ['|', ('bxi_class_ids', '=', False), ('bxi_class_ids', 'in', [class_id])]
    if year:
        domain += ['|', ('bxi_start_date', '=', False), '&', ('bxi_start_date', '>=', year.start_date),
                   ('bxi_start_date', '<=', year.end_date)]
    programs = env['slide.channel'].sudo().search(domain, order='bxi_start_date desc, sequence, name, id')
    if sections is None:
        return programs
    # A program for some sections of a class is the teacher's only if one is theirs.
    return programs.filtered(lambda p: not p.bxi_section_ids or p.bxi_section_ids & sections
                             or not (p.bxi_section_ids.course_id & sections.course_id))


def _audience(program, sections):
    """The program's students the caller looks after."""
    students = program._bxi_audience()
    if sections is None:
        return students
    lines = request.env['op.student.course'].sudo().search([
        ('student_id', 'in', students.ids), ('batch_id', 'in', sections.ids), ('state', '=', 'running')])
    return lines.student_id


def _program_summary(program, tz):
    days = program.bxi_orientation_day_ids
    count = program.bxi_expected_students or program._bxi_audience_count()
    return {
        'id': program.id, 'title': program.name, 'subtitle': text_of(program.description_short),
        'orientation_type': program.bxi_badge_text or None, 'badge': program.bxi_badge_text or None,
        'venue': program.bxi_venue or None,
        'classes': [ref(c) for c in program.bxi_class_ids], 'sections': [ref(s) for s in program.bxi_section_ids],
        'start_date': date_str(program.bxi_start_date), 'end_date': date_str(program.bxi_end_date),
        'date_label': date_range_label(program.bxi_start_date, program.bxi_end_date),
        'duration_days': len(days), 'duration_label': '%s Day%s' % (len(days), '' if len(days) == 1 else 's')
        if days else None,
        'new_students': count or None, 'new_students_label': students_label(count),
        'schedule_pdf_url': '%s/%s/schedule/pdf' % (BASE, program.id) if days else None,
    }


def _resources(program):
    rows = []
    for material in program.bxi_material_ids.filtered(lambda m: not m.slide_id):
        row = {'id': material.id, 'name': material.name, 'description': material.description or None,
               'kind': {'key': material.kind, 'label': dict(material._fields['kind'].selection)[material.kind]}}
        if material.link:
            row.update(type='link', url=material.link)
        else:
            row.update(type='file', url='%s/%s/files/%s' % (BASE, program.id, material.id))
        rows.append(row)
    return rows


def _today(tz):
    return pytz.utc.localize(fields.Datetime.now()).astimezone(tz).date()


class BxiTeacherOrientationController(http.Controller):

    def _program(self, env, program_id, kwargs):
        teacher, sections, error = _scope(env, kwargs)
        if error:
            return None, None, None, error
        program = _programs(env, sections).filtered(lambda p: p.id == program_id)
        if not program:
            return None, None, None, api_error('Program not found.', status=404, code='not_found')
        return teacher, sections, program, None

    @http.route(BASE, type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def programs(self, class_id=None, academic_year_id=None, **kwargs):
        """The Class and Academic Year dropdowns (the teacher's classes, the
        years) and the matching programs, newest first, each with its
        overview (type, days, first and last day) and day-by-day schedule.
        Coordinators and the office see every program (?teacher_id= to see
        a teacher's)."""
        env = request.env
        teacher, sections, error = _scope(env, kwargs)
        if error:
            return error
        course = year = None
        if class_id:
            course, error = resolve_record(env, 'op.course', class_id, 'class_id')
            if error:
                return error
            if sections is not None and course not in sections.course_id:
                return api_error('You do not teach this class.', status=403, code='forbidden')
        if academic_year_id:
            year, error = resolve_record(env, 'op.academic.year', academic_year_id, 'academic_year_id')
            if error:
                return error
        tz = _school_tz(env(su=True))
        programs = _programs(env, sections, course.id if course else None, year)
        classes = sections.course_id if sections is not None else env['op.course'].sudo().search([])
        today = _today(tz)
        years = env['op.academic.year'].sudo().search([], order='start_date desc')
        current = years.filtered(lambda y: y.start_date <= today <= y.end_date)[:1]
        return api_response({
            'teacher': ref(teacher) if teacher else None,
            'classes': [ref(c) for c in classes.sorted('name')],
            'academic_years': [dict(ref(y), is_current=y == current) for y in years],
            'current_academic_year': ref(current),
            'programs': [dict(_program_summary(p, tz), schedule=schedule_of(p, tz)) for p in programs],
        })

    @http.route(BASE + '/<int:program_id>', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def program(self, program_id, section_id=None, q=None, status=None, **kwargs):
        """One program: overview, schedule, what to bring, contacts, the
        video modules, resources and the teacher's students with their
        orientation progress, attendance and average grade. Students are
        paged (?limit default 10, ?offset), searched (?q name or email) and
        filtered (?section_id, ?status=completed|in_progress|not_started)."""
        env = request.env
        _teacher, sections, program, error = self._program(env, program_id, kwargs)
        if error:
            return error
        limit, offset, error = parse_pagination(kwargs, default_limit=10)
        if error:
            return error
        if status and status not in STATUSES:
            return api_error('status must be one of: %s.' % ', '.join(STATUSES), status=400, code='invalid_status')
        tz = _school_tz(env(su=True))
        students = _audience(program, sections)
        if section_id:
            section, error = resolve_record(env, 'op.batch', section_id, 'section_id')
            if error:
                return error
            if sections is not None and section not in sections:
                return api_error('You do not teach this section.', status=403, code='forbidden')
            students = env['op.student.course'].sudo().search([
                ('student_id', 'in', students.ids), ('batch_id', '=', section.id), ('state', '=', 'running')]).student_id
        if q and q.strip():
            needle = q.strip().lower()
            students = students.filtered(lambda s: needle in (s.name or '').lower()
                                         or needle in (s.email or '').lower())
        lessons = program._bxi_lessons()
        progress = {}
        for row in env['bxi.learning.progress'].sudo().search([
                ('student_id', 'in', students.ids), ('slide_id', 'in', lessons.ids)]):
            progress.setdefault(row.student_id.id, {})[row.slide_id.id] = row

        def state(student):
            done = totals(lessons, progress.get(student.id, {}))
            if lessons and done['completed'] == len(lessons):
                return 'completed', done
            return ('in_progress' if progress.get(student.id) else 'not_started'), done

        states = {student.id: state(student) for student in students}
        counts = {key: len([1 for value in states.values() if value[0] == key]) for key in STATUSES}
        if status:
            students = students.filtered(lambda s: states[s.id][0] == status)
        students = students.sorted(lambda s: (s.name or '').lower())
        page = students[offset:offset + limit] if limit else students[offset:]
        rows = self._student_rows(env, page, states)
        return api_response({
            'program': _program_summary(program, tz),
            'description': text_of(program.description) or None,
            'schedule': schedule_of(program, tz),
            'what_to_bring': what_to_bring(program),
            'contacts': contacts_of(program),
            # The program's modules; each student's progress is in `students`.
            'modules': [dict(lesson_row(s, number, None), status=None, percent=None)
                        for number, s in enumerate(lessons, 1)],
            'resources': _resources(program),
            'students': rows,
            'student_counts': dict(counts, total=sum(counts.values())),
        }, meta={'total': len(students), 'limit': limit, 'offset': offset})

    def _student_rows(self, env, students, states):
        enrollments = {s.id: running_enrollment(s) for s in students}
        sections = env['op.batch'].sudo().browse({e.batch_id.id for e in enrollments.values() if e})
        attendance = attendance_counts(env, sections) if sections else {}
        averages = {}
        for section in sections:
            members = students.filtered(lambda s, b=section: enrollments[s.id] and enrollments[s.id].batch_id == b)
            averages.update(student_averages(score_rows(env, section, students=members)))
        rows = []
        for student in students:
            enrollment = enrollments[student.id]
            key, done = states[student.id]
            average = averages.get(student.id)
            rows.append({
                'student': ref(student), 'email': student.email or None, 'photo_url': _photo_url(student),
                'roll_number': enrollment.roll_number if enrollment else None,
                'class': ref(enrollment.course_id) if enrollment else None,
                'section': section_label(enrollment.batch_id) if enrollment else None,
                'progress': {'completed': done['completed'], 'total': done['total'], 'percent': done['completion']},
                'status': key,
                'attendance_pct': attendance_rate(attendance[student.id]) if student.id in attendance else None,
                'average_pct': round(average, 1) if average is not None else None,
                'average_grade': grade_of(env, average) if average is not None else None,
                'profile_id': student.id,
            })
        return rows

    @http.route(BASE + '/<int:program_id>/schedule/pdf', type='http', auth='public', methods=['GET'],
                csrf=False)
    @require_auth
    def schedule_pdf(self, program_id, **kwargs):
        """Download PDF: the overview, every day and session, what to bring
        and the contacts. 404 no_schedule when it has no days yet."""
        env = request.env
        _teacher, _sections, program, error = self._program(env, program_id, kwargs)
        if error:
            return error
        if not program.bxi_orientation_day_ids:
            return api_error('There is no orientation schedule yet.', status=404, code='no_schedule')
        tz = _school_tz(env(su=True))
        report = {
            'program': _program_summary(program, tz),
            'schedule': schedule_of(program, tz),
            'what_to_bring': what_to_bring(program),
            'contacts': contacts_of(program),
            'generated_on': date_str(_today(tz)),
        }
        pdf, _type = env['ir.actions.report'].sudo()._render_qweb_pdf(
            'bxi_student_lectures.action_report_orientation_schedule', program.ids, data={'report': report})
        return api_file_response(pdf, 'Orientation Schedule - %s.pdf' % program.name)

    @http.route(BASE + '/<int:program_id>/files/<int:material_id>', type='http', auth='public', methods=['GET'],
                csrf=False)
    @require_auth
    def program_file(self, program_id, material_id, download=None, **kwargs):
        """A resource file of the program (Campus Map PDF, Handbook)."""
        env = request.env
        _teacher, _sections, program, error = self._program(env, program_id, kwargs)
        if error:
            return error
        material = program.bxi_material_ids.filtered(lambda m: m.id == material_id and not m.slide_id)
        if not material or not material.file:
            return api_error('File not found.', status=404, code='not_found')
        stream = env['ir.binary'].sudo()._get_stream_from(material, 'file', filename=material._file_title())
        return send_stream(stream, download)

    @http.route(BASE + '/<int:program_id>/notify', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def notify(self, program_id, **kwargs):
        """Notify Students & Parents: {"audience": students|parents|both
        (default both), "message"?}. An in-app notice (and push) plus an
        email to the teacher's students in the program and/or their
        parents. Once a day per program and sender: 429 already_notified."""
        env = request.env
        payload = json_body()
        _teacher, sections, program, error = self._program(env, program_id, kwargs)
        if error:
            return error
        audience = payload.get('audience') or 'both'
        if audience not in dict(AUDIENCES):
            return api_error('audience must be one of: %s.' % ', '.join(dict(AUDIENCES)), status=400,
                             code='invalid_audience')
        message = payload.get('message')
        if message is not None and not isinstance(message, str):
            return api_error('message must be text.', status=400, code='invalid_message')
        message = (message or '').strip()
        if len(message) > MAX_MESSAGE:
            return api_error('message is too long (%s characters at most).' % MAX_MESSAGE, status=400,
                             code='invalid_message')
        tz = _school_tz(env(su=True))
        today = _today(tz)
        Notice = env['bxi.orientation.notice'].sudo()
        if Notice.search_count([('channel_id', '=', program.id), ('user_id', '=', env.uid), ('day', '=', today)]):
            return api_error('Students and parents were already told about this program today.', status=429,
                             code='already_notified')
        students = _audience(program, sections)
        if not students:
            return api_error('None of your students is in this program.', status=400, code='no_students')
        student_users = students.user_id if audience in ('students', 'both') else env['res.users']
        parents = env['op.parent'].sudo().search([('student_ids', 'in', students.ids)]) \
            if audience in ('parents', 'both') else env['op.parent']
        users = (student_users | parents.user_id).filtered('active')

        summary = _program_summary(program, tz)
        title = 'Orientation: %s' % program.name
        when = summary['date_label'] or 'soon'
        body = message or '%s is on %s%s. Open the app for the schedule.' % (
            program.name, when, ' at %s' % program.bxi_venue if program.bxi_venue else '')
        env['bxi.notification'].sudo()._notify(users, title, body, category=NOTIFY_CATEGORY, record=program)
        partners = (students.partner_id if audience in ('students', 'both') else env['res.partner']) | parents.name
        emails = sorted({p.email for p in partners if p.email})
        if emails:
            env['mail.mail'].sudo().create([{
                'subject': title, 'body_html': plaintext2html(body), 'email_to': email, 'auto_delete': True,
                'email_from': env.company.email_formatted or env.user.email_formatted,
            } for email in emails])
        notice = Notice.create({
            'channel_id': program.id, 'user_id': env.uid, 'day': today, 'audience': audience,
            'message': message or False, 'student_count': len(student_users), 'parent_count': len(parents),
            'email_count': len(emails),
        })
        return api_response({
            'id': notice.id, 'audience': audience, 'students_notified': notice.student_count,
            'parents_notified': notice.parent_count, 'emails_sent': notice.email_count,
            'app_notices': len(users), 'sent_on': date_str(today),
        })
