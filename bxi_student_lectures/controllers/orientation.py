# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""The Orientation Program screen: the program's video modules and its
in-person event - the days and sessions, what to bring, the contacts -
plus the schedule as a PDF and as a calendar file."""
from datetime import timedelta

from odoo import fields, http
from odoo.http import request

from odoo.addons.bxi_api.controllers.auth import api_error, api_file_response, api_response, require_auth
from odoo.addons.bxi_api_support.controllers.academic_admin import _school_tz
from odoo.addons.bxi_api_support.controllers.calendar import _float_time
from odoo.addons.bxi_api_support.controllers.common import date_str, get_app_student, ref, running_enrollment

from ..models.orientation_event import duration_label, hours_clock, hours_label
from .common import (
    change_progress, course_materials, find_lesson, header, lesson_row, material_row, open_lesson, progress_of,
    text_of, totals,
)

BASE = '/api/v1/student/orientation'
# Program files shown as quick links, in this order; the rest stay under
# "resources".
QUICK_KINDS = {'map': 'campus_map', 'handbook': 'handbook', 'other': 'resource'}


def _month_day(day):
    return '%s %d' % (day.strftime('%B'), day.day)


def date_range_label(first, last):
    """"August 15-17, 2026", "August 30 - September 1, 2026"."""
    if not first:
        return None
    if first == last:
        return '%s, %d' % (_month_day(first), first.year)
    if first.year != last.year:
        return '%s, %d - %s, %d' % (_month_day(first), first.year, _month_day(last), last.year)
    if first.month != last.month:
        return '%s - %s, %d' % (_month_day(first), _month_day(last), last.year)
    return '%s-%d, %d' % (_month_day(first), last.day, last.year)


def day_label(day):
    """"Saturday, August 15, 2026"."""
    return '%s, %s, %d' % (day.strftime('%A'), _month_day(day), day.year)


def students_label(count):
    """100 -> "100+ New Students", 7 -> "7 New Students"."""
    if not count:
        return None
    shown = '%d+' % (count // 10 * 10) if count >= 10 else str(count)
    return '%s New Student%s' % (shown, '' if count == 1 else 's')


def session_bounds(session, tz):
    """(start, end) of a session as naive UTC."""
    begin = _float_time(session.date, session.start_time, tz)
    return begin, begin + timedelta(minutes=round(session.duration * 60))


def session_row(session, position, tz):
    begin, finish = session_bounds(session, tz)
    end_hours = session.start_time + session.duration
    return {
        'id': session.id, 'position': position,
        'start_time': hours_clock(session.start_time), 'start_label': hours_label(session.start_time),
        'end_time': hours_clock(end_hours), 'end_label': hours_label(end_hours),
        'duration_minutes': int(round(session.duration * 60)), 'duration_label': duration_label(session.duration),
        'starts_at': date_str(begin), 'ends_at': date_str(finish),
        'title': session.name, 'description': session.description or None, 'venue': session.venue or None,
        'mandatory': session.mandatory, 'requirement_label': 'Mandatory' if session.mandatory else 'Optional',
    }


def schedule_of(program, tz):
    return [{
        'id': day.id, 'day': number, 'title': day.name, 'date': date_str(day.date), 'date_label': day_label(day.date),
        'sessions': [session_row(s, position, tz) for position, s in enumerate(day.session_ids, 1)],
    } for number, day in enumerate(program.bxi_orientation_day_ids, 1)]


def program_info(program, student):
    if not program:
        return None
    count = program.bxi_expected_students or program._bxi_audience_count()
    query = '?student_id=%s' % student.id
    has_days = bool(program.bxi_orientation_day_ids)
    return {
        'id': program.id, 'title': program.name, 'subtitle': text_of(program.description_short),
        'badge': program.bxi_badge_text or None, 'venue': program.bxi_venue or None,
        'start_date': date_str(program.bxi_start_date), 'end_date': date_str(program.bxi_end_date),
        'date_label': date_range_label(program.bxi_start_date, program.bxi_end_date),
        'new_students': count or None, 'new_students_label': students_label(count),
        'schedule_pdf_url': BASE + '/schedule/pdf' + query if has_days else None,
        'schedule_ics_url': BASE + '/schedule/ics' + query if has_days else None,
    }


def what_to_bring(program):
    items = program.bxi_orientation_item_ids
    return {kind: [{'id': item.id, 'name': item.name} for item in items if item.kind == kind]
            for kind in ('required', 'recommended')}


def contacts_of(program):
    """The program's contacts, else the school's Help & Support contact."""
    rows = [{'id': c.id, 'name': c.name, 'phone': c.phone or None, 'email': c.email or None, 'note': c.note or None}
            for c in program.bxi_orientation_contact_ids]
    if rows or not program:
        return rows
    company = (program.bxi_company_id or request.env.company).sudo()
    support = 'bxi_support_email' in company._fields  # bxi_teacher_support's Help & Support settings
    email = (support and company.bxi_support_email) or company.email
    phone = (support and company.bxi_support_phone) or company.phone
    if not (email or phone):
        return []
    return [{'id': None, 'name': 'Help & Support', 'phone': phone or None, 'email': email or None, 'note': None}]


def quick_links(resources, student):
    """Campus map, handbook and other program files or links, then the FAQs
    and Contact Support screens."""
    order = list(QUICK_KINDS)
    files = sorted(resources.filtered(lambda m: m.kind in QUICK_KINDS), key=lambda m: order.index(m.kind))
    links = []
    for material in files:
        row = material_row(material, student)
        links.append({'key': QUICK_KINDS[material.kind], 'id': material.id, 'label': material.name,
                      'type': row['type'], 'url': row['view_url']})
    return links + [
        {'key': 'faqs', 'id': None, 'label': 'FAQs', 'type': 'screen', 'url': '/api/v1/support/faqs?audience=student'},
        {'key': 'contact', 'id': None, 'label': 'Contact Support', 'type': 'screen', 'url': '/api/v1/support/contact'},
    ]


def orientation_header(student):
    enrollment = running_enrollment(student)
    return dict(header(student), academic_year=ref(enrollment.academic_years_id) if enrollment else None)


def _program_with_schedule(student_id):
    """(student, program with at least one day, error)."""
    student, error = get_app_student(request.env, student_id)
    if error:
        return None, None, error
    program = request.env['slide.channel']._bxi_for_student(student, 'orientation')[:1]
    if not program.bxi_orientation_day_ids:
        return None, None, api_error('There is no orientation schedule yet.', status=404, code='no_schedule')
    return student, program, None


def _ics_text(value):
    text = value or ''
    for char, escaped in (('\\', '\\\\'), (';', '\\;'), (',', '\\,'), ('\n', '\\n')):
        text = text.replace(char, escaped)
    return text


class BxiStudentOrientationController(http.Controller):

    @http.route(BASE, type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def orientation(self, student_id=None, **kwargs):
        """The program meant for the student - the one of their class, else
        the school's: the banner, the day-by-day schedule, what to bring,
        the contacts, quick links, and its video modules and resources.
        `program` is null when there is none."""
        student, error = get_app_student(request.env, student_id)
        if error:
            return error
        program = request.env['slide.channel']._bxi_for_student(student, 'orientation')[:1]
        lessons = program._bxi_lessons()
        progress = progress_of(student, lessons)
        resources = course_materials(program)
        tz = _school_tz(request.env(su=True))
        return api_response({
            'student': orientation_header(student),
            'program': program_info(program, student),
            'schedule': schedule_of(program, tz),
            'what_to_bring': what_to_bring(program),
            'contacts': contacts_of(program),
            'quick_links': quick_links(resources, student),
            'progress': totals(lessons, progress),
            'modules': [lesson_row(s, number, progress.get(s.id)) for number, s in enumerate(lessons, 1)],
            'resources': [material_row(m, student) for m in resources],
        })

    @http.route(BASE + '/schedule/pdf', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def schedule_pdf(self, student_id=None, **kwargs):
        """"Download Schedule": the banner, every day and session, what to
        bring and the contacts. 404 no_schedule without one."""
        student, program, error = _program_with_schedule(student_id)
        if error:
            return error
        tz = _school_tz(request.env(su=True))
        report = {
            'program': program_info(program, student),
            'schedule': schedule_of(program, tz),
            'what_to_bring': what_to_bring(program),
            'contacts': contacts_of(program),
            'generated_on': fields.Date.to_string(fields.Date.context_today(student)),
        }
        pdf, _type = request.env['ir.actions.report'].sudo()._render_qweb_pdf(
            'bxi_student_lectures.action_report_orientation_schedule', program.ids, data={'report': report})
        return api_file_response(pdf, 'Orientation Schedule - %s.pdf' % program.name)

    @http.route(BASE + '/schedule/ics', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def schedule_ics(self, student_id=None, **kwargs):
        """"Add to calendar": every session as a calendar entry (.ics)."""
        _student, program, error = _program_with_schedule(student_id)
        if error:
            return error
        tz = _school_tz(request.env(su=True))
        stamp = fields.Datetime.now().strftime('%Y%m%dT%H%M%SZ')
        lines = ['BEGIN:VCALENDAR', 'VERSION:2.0', 'PRODID:-//Orbix//Orientation//EN', 'CALSCALE:GREGORIAN',
                 'X-WR-CALNAME:%s' % _ics_text(program.name)]
        for day in program.bxi_orientation_day_ids:
            for session in day.session_ids:
                begin, finish = session_bounds(session, tz)
                details = [session.description or '', 'Mandatory' if session.mandatory else 'Optional']
                lines += [
                    'BEGIN:VEVENT',
                    'UID:orbix-orientation-%s@%s' % (session.id, request.httprequest.host),
                    'DTSTAMP:%s' % stamp,
                    'DTSTART:%s' % begin.strftime('%Y%m%dT%H%M%SZ'),
                    'DTEND:%s' % finish.strftime('%Y%m%dT%H%M%SZ'),
                    'SUMMARY:%s' % _ics_text(session.name),
                    'DESCRIPTION:%s' % _ics_text('\n'.join(d for d in details if d)),
                    'LOCATION:%s' % _ics_text(session.venue or program.bxi_venue or ''),
                    'END:VEVENT',
                ]
        lines.append('END:VCALENDAR')
        return api_file_response(('\r\n'.join(lines) + '\r\n').encode(), 'orientation.ics', 'text/calendar')

    @http.route(BASE + '/modules/<int:module_id>', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def module(self, module_id, student_id=None, **kwargs):
        """One module: video, views, description, what you'll learn."""
        student, lesson, error = find_lesson('orientation', module_id, student_id)
        return error or open_lesson(student, lesson)

    @http.route(BASE + '/modules/<int:module_id>/progress', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def progress(self, module_id, **kwargs):
        """{"position_seconds", "watched_seconds" (played since the last
        report)}, every half minute or so and when the video is closed."""
        return change_progress('orientation', module_id, complete=False)

    @http.route(BASE + '/modules/<int:module_id>/complete', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def complete(self, module_id, **kwargs):
        """"Mark as Complete" (the student's own login)."""
        return change_progress('orientation', module_id, complete=True)
