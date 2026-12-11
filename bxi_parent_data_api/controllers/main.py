# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).

import calendar as month_calendar
import re
from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta

import pytz

from odoo import fields
from odoo import http
from odoo.http import request

from odoo.addons.bxi_api.controllers.auth import (
    api_error, api_file_response, api_response, parse_int, require_auth,
)


def _user_can_access_student(env, student):
    """Same rule as the other parent-facing modules: staff (any regular
    backend user), the student themself, or a parent linked to the student.
    """
    user = env.user
    if user.has_group('base.group_user') or student.user_id == user:
        return True
    return bool(env['op.parent'].sudo().search_count([
        ('user_id', '=', user.id), ('student_ids', 'in', student.id),
    ]))


def _sessions_domain(student):
    """The student's periods: those listing them, plus - for periods
    generated from the timetable before it filled in rosters - every period
    of their current section that lists nobody."""
    batches = student.course_detail_ids.filtered(lambda line: line.state == 'running').batch_id
    return ['|', ('student_ids', 'in', student.id),
            '&', ('student_ids', '=', False), ('batch_id', 'in', batches.ids)]


def _subject_attendance(env, rows):
    """The Attendance screen's subject-wise list: per subject, its teacher
    (the one who took most of those periods) and present / marked periods.
    Present counts 'present' marks only, as the summary does."""
    by_subject = defaultdict(list)
    for row in rows:
        by_subject[(row['subject_id'], row['subject'])].append(row)
    sessions = env['op.session'].sudo().browse([r['session_id'] for r in rows if r['session_id']])
    teacher_of = {session.id: session.faculty_id for session in sessions}
    result = []
    for (subject_id, subject), subject_rows in sorted(by_subject.items(), key=lambda kv: kv[0][1] or ''):
        taught = defaultdict(int)
        for row in subject_rows:
            if teacher_of.get(row['session_id']):
                taught[teacher_of[row['session_id']]] += 1
        teacher = max(taught, key=taught.get) if taught else None
        present = len([r for r in subject_rows if r['status'] == 'present'])
        result.append({
            'subject_id': subject_id or None,
            'subject': subject or None,
            'teacher': {'id': teacher.id, 'name': teacher.name} if teacher else None,
            'present': present,
            'late': len([r for r in subject_rows if r['status'] == 'late']),
            'absent': len([r for r in subject_rows if r['status'] == 'absent']),
            'total': len(subject_rows),
            'percentage': round(100.0 * present / len(subject_rows), 1),
        })
    return result


MONTH_RE = re.compile(r'^(\d{4})-(\d{2})$')
ATTENDED = ('present', 'late', 'partial')
WEEKDAYS = ('Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun')


def _parse_month(month):
    """(first day, last day) of "YYYY-MM", or None."""
    match = MONTH_RE.match(month or '')
    if not match or not 1970 <= int(match.group(1)) <= 2100 or not 1 <= int(match.group(2)) <= 12:
        return None
    year, number = int(match.group(1)), int(match.group(2))
    return date(year, number, 1), date(year, number, month_calendar.monthrange(year, number)[1])


def _school_week(env):
    """(time zone, weekdays the school is open: 0 = Monday) from the
    company's working hours; Monday to Friday without them."""
    company = env.company.sudo()
    calendar = company.resource_calendar_id
    tz = pytz.timezone(calendar.tz or company.partner_id.tz or 'UTC')
    open_days = {int(line.dayofweek) for line in calendar.attendance_ids if not line.display_type} if calendar \
        else set()
    return tz, open_days or {0, 1, 2, 3, 4}


def _day_summary(days, rows):
    """Days rather than periods: "Present Days 23 out of 25", "Absent Days
    2 - Medical Leave", "Late Arrivals 3". A day with any period attended
    counts as present; late_days are those with a late period."""
    statuses = Counter(day['status'] for day in days)
    late_days = {row['date'] for row in rows if row['status'] == 'late'}
    missed = {day['date'] for day in days if day['status'] in ('absent', 'excused')}
    reasons = Counter(row['remark'] for row in rows if row['date'] in missed and row['remark'])
    return {
        'school_days': len(days),
        'present_days': sum(statuses[status] for status in ATTENDED),
        'absent_days': statuses['absent'],
        'excused_days': statuses['excused'],
        'late_days': len(late_days),
        # The note given most often for the days missed ("Medical Leave").
        'absent_reason': reasons.most_common(1)[0][0] if reasons else None,
    }


def _month_days(env, first, last, days):
    """Every day of the month for the calendar: its attendance status, else
    holiday (a school closure), weekend, upcoming (after today) or
    no_record."""
    tz, open_days = _school_week(env)
    marked = {day['date']: day for day in days}
    start = tz.localize(datetime.combine(first, time.min)).astimezone(pytz.utc).replace(tzinfo=None)
    end = tz.localize(datetime.combine(last, time.max)).astimezone(pytz.utc).replace(tzinfo=None)
    closures = []
    for leave in _holidays(env, start, end):
        local_from = pytz.utc.localize(leave.date_from).astimezone(tz).date()
        local_to = pytz.utc.localize(leave.date_to).astimezone(tz).date()
        closures.append((local_from, local_to, leave.name))
    today = pytz.utc.localize(fields.Datetime.now()).astimezone(tz).date()
    result = []
    day = first
    while day <= last:
        holiday = next((name for start_day, end_day, name in closures if start_day <= day <= end_day), None)
        if day in marked:
            status = marked[day]['status']
        elif holiday:
            status = 'holiday'
        elif day.weekday() not in open_days:
            status = 'weekend'
        elif day > today:
            status = 'upcoming'
        else:
            status = 'no_record'
        result.append({'date': fields.Date.to_string(day), 'weekday': WEEKDAYS[day.weekday()], 'status': status,
                       'periods': marked[day]['periods'] if day in marked else 0, 'holiday': holiday,
                       'is_today': day == today})
        day += timedelta(days=1)
    return result


def _holidays(env, date_from, date_to):
    """School-wide closures touching [date_from, date_to] (UTC datetimes)."""
    return env['resource.calendar.leaves'].sudo().search([
        ('resource_id', '=', False), ('date_from', '<=', date_to), ('date_to', '>=', date_from),
        ('company_id', 'in', [False, env.company.id])], order='date_from')


def _parse_dates(parse, date_from, date_to):
    """((date_from, date_to), error) of a query string, None for a date not
    sent. `parse` is Date.from_string or Datetime.from_string."""
    values = []
    for key, value in (('date_from', date_from), ('date_to', date_to)):
        try:
            value = parse(value) if value else None
        except ValueError:
            value = False
        # Years far away would overflow when days are added or taken off.
        if value is False or (value and not 1970 <= value.year <= 2100):
            return None, api_error('%s must be a date, YYYY-MM-DD.' % key, status=400, code='invalid_date')
        values.append(value)
    return values, None


def _ics_escape(value):
    """Text for an iCalendar property (RFC 5545 3.3.11)."""
    text = value or ''
    for char, escaped in (('\\', '\\\\'), (';', '\\;'), (',', '\\,'), ('\n', '\\n')):
        text = text.replace(char, escaped)
    return text


def _get_authorized_student(payload_student_id):
    """The student a /parent/* route reports on. A student signing in to
    the app may leave student_id out: it defaults to their own record."""
    if not payload_student_id:
        own = request.env['op.student'].sudo().search([('user_id', '=', request.env.user.id)], limit=1)
        if own:
            return own, None
        return None, api_error('student_id is required.', status=400, code='missing_student_id')
    student_id, error = parse_int(payload_student_id, 'student_id')
    if error:
        return None, error
    student = request.env['op.student'].sudo().browse(student_id)
    if not student.exists():
        return None, api_error('Student not found.', status=404, code='not_found')
    if not _user_can_access_student(request.env, student):
        return None, api_error('Not authorized for this student.', status=403, code='forbidden')
    return student, None


class BxiParentDataApiController(http.Controller):

    @http.route('/api/v1/parent/exam-results', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def exam_results(self, student_id=None, **kwargs):
        student, error = _get_authorized_student(student_id)
        if error:
            return error
        lines = request.env['op.marksheet.line'].sudo().search([
            ('student_id', '=', student.id),
            ('marksheet_reg_id.state', '=', 'validated'),
        ], order='generated_date desc')
        return api_response({
            'results': [{
                'id': line.id,
                'exam_session': line.marksheet_reg_id.exam_session_id.display_name,
                'generated_date': fields.Date.to_string(line.generated_date),
                'total_marks': line.total_marks,
                'percentage': line.percentage,
                'grade': line.grade,
                'status': line.status,
                'subjects': [{
                    'exam': r.exam_id.display_name,
                    'marks': r.marks,
                    'grade': r.grade,
                    'status': r.status,
                } for r in line.result_line],
            } for line in lines],
        })

    @http.route('/api/v1/parent/attendance', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def attendance(self, student_id=None, date_from=None, date_to=None, subject_id=None, month=None, **kwargs):
        """A student's attendance (default: the last 30 days): per subject,
        per day and period by period. ?subject_id=<id> narrows everything,
        the counts and percentages too, to that one subject. ?month=YYYY-MM
        (the Attendance screen's month view): that month, compared with
        the month before, and `calendar` - every day of it with its status
        (present, late, partial, absent, excused, holiday, weekend,
        upcoming, no_record). `day_summary` counts days, not periods."""
        student, error = _get_authorized_student(student_id)
        if error:
            return error
        dates, error = _parse_dates(fields.Date.from_string, date_from, date_to)
        if error:
            return error
        subject = request.env['op.subject'].sudo()
        if subject_id:
            value, error = parse_int(subject_id, 'subject_id')
            if error:
                return error
            subject = subject.browse(value).exists()
            if not subject:
                return api_error('Subject not found.', status=404, code='subject_not_found')

        month_range = None
        if month:
            month_range = _parse_month(month)
            if not month_range:
                return api_error('month must be YYYY-MM.', status=400, code='invalid_month')
        if month_range:
            date_from_val, date_to_val = month_range
        else:
            date_to_val = dates[1] or fields.Date.today()
            date_from_val = dates[0] or date_to_val - timedelta(days=30)

        def rows_between(start, end):
            rows = student._get_attendance_rows(start, end)
            return [row for row in rows if row['subject_id'] == subject.id] if subject else rows

        rows = rows_between(date_from_val, date_to_val)
        summary = student._summarize_attendance_rows(rows)
        if month_range:
            # The month before: "+2% from last month".
            previous_last = date_from_val - timedelta(days=1)
            previous_range = (previous_last.replace(day=1), previous_last)
        else:
            # The period just before, as long as this one.
            span = date_to_val - date_from_val
            previous_range = (date_from_val - span - timedelta(days=1), date_from_val - timedelta(days=1))
        previous = student._summarize_attendance_rows(rows_between(*previous_range))

        return api_response({
            'date_from': fields.Date.to_string(date_from_val),
            'date_to': fields.Date.to_string(date_to_val),
            # The subject asked for; null = all subjects.
            'subject': {'id': subject.id, 'name': subject.name} if subject else None,
            'previous_period': {
                'attendance_percentage': previous['percentage'] if previous['total'] else None,
                'change': round(summary['percentage'] - previous['percentage'], 1) if previous['total'] else None,
            },
            'subjects': _subject_attendance(request.env, rows),
            'day_summary': _day_summary(summary['days'], rows),
            'month': month if month_range else None,
            'calendar': _month_days(request.env, date_from_val, date_to_val, summary['days']) if month_range else None,
            'summary': {
                'total': summary['total'],
                'present': summary['present'],
                'absent': summary['absent'],
                'late': summary['late'],
                'excused': summary['excused'],
                'attendance_percentage': summary['percentage'],
            },
            'days': [{
                'date': fields.Date.to_string(day['date']),
                'status': day['status'],
                'periods': day['periods'],
                # Why the day was missed, when a teacher noted it ("Medical leave").
                'remark': next((r['remark'] for r in rows if r['date'] == day['date'] and r['remark']), None),
            } for day in summary['days']],
            'records': [{
                'date': fields.Date.to_string(row['date']),
                'session_id': row['session_id'],
                'period': row['period'],
                'subject_id': row['subject_id'],
                'subject': row['subject'],
                'status': row['status'],
                # Kept for clients built against the old op.attendance.line shape.
                'present': row['status'] == 'present',
                'absent': row['status'] == 'absent',
                'late': row['status'] == 'late',
                'excused': row['status'] == 'excused',
                'remark': row['remark'],
            } for row in rows],
        })

    @http.route('/api/v1/parent/timetable', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def timetable(self, student_id=None, date_from=None, date_to=None, **kwargs):
        student, error = _get_authorized_student(student_id)
        if error:
            return error

        dates, error = _parse_dates(fields.Datetime.from_string, date_from, date_to)
        if error:
            return error
        date_from_val = dates[0] or fields.Datetime.now()
        date_to_val = dates[1] or date_from_val + timedelta(days=7)

        sessions = request.env['op.session'].sudo().search(_sessions_domain(student) + [
            ('start_datetime', '>=', date_from_val),
            ('start_datetime', '<=', date_to_val),
            ('state', '!=', 'cancel'),
        ], order='start_datetime asc')
        holidays = _holidays(request.env, date_from_val, date_to_val)

        def holiday_of(session):
            return holidays.filtered(lambda h: h.date_from <= session.start_datetime <= h.date_to)[:1]

        now = fields.Datetime.now()
        return api_response({
            'now': fields.Datetime.to_string(now),
            'sessions': [{
                'id': s.id,
                'subject': s.subject_id.display_name,
                'teacher': s.faculty_id.display_name,
                'classroom': s.classroom_id.display_name,
                'day': s.days,
                'start_datetime': fields.Datetime.to_string(s.start_datetime),
                'end_datetime': fields.Datetime.to_string(s.end_datetime),
                'state': s.state,
                # The timetable greys out a holiday's periods ("Thu 12 Holiday").
                'is_holiday': bool(holiday_of(s)),
                # The period running right now ("Live" on the timetable).
                'is_live': bool(s.start_datetime and s.end_datetime and s.start_datetime <= now < s.end_datetime),
                'subject_id': s.subject_id.id or None,
                'teacher_id': s.faculty_id.id or None,
            } for s in sessions],
            'holidays': [{
                'id': h.id, 'name': h.name,
                'date_from': fields.Datetime.to_string(h.date_from),
                'date_to': fields.Datetime.to_string(h.date_to),
            } for h in holidays],
        })

    @http.route('/api/v1/parent/timetable/export', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def timetable_export(self, student_id=None, date_from=None, date_to=None, **kwargs):
        """The Timetable screen's "Export Schedule": the same periods as an
        iCalendar (.ics) file a phone calendar can import. Default range:
        the next 7 days; at most 120 days. Holiday periods are left out."""
        student, error = _get_authorized_student(student_id)
        if error:
            return error
        dates, error = _parse_dates(fields.Datetime.from_string, date_from, date_to)
        if error:
            return error
        date_from_val = dates[0] or fields.Datetime.now()
        date_to_val = dates[1] or date_from_val + timedelta(days=7)
        if date_to_val - date_from_val > timedelta(days=120):
            return api_error('Export at most 120 days at a time.', status=400, code='range_too_long')
        sessions = request.env['op.session'].sudo().search(_sessions_domain(student) + [
            ('start_datetime', '>=', date_from_val), ('start_datetime', '<=', date_to_val),
            ('state', '!=', 'cancel')], order='start_datetime asc')
        holidays = _holidays(request.env, date_from_val, date_to_val)
        stamp = fields.Datetime.now().strftime('%Y%m%dT%H%M%SZ')
        lines = ['BEGIN:VCALENDAR', 'VERSION:2.0', 'PRODID:-//Orbix//Timetable//EN', 'CALSCALE:GREGORIAN',
                 'X-WR-CALNAME:%s' % _ics_escape('Timetable - %s' % student.name)]
        for session in sessions:
            if holidays.filtered(lambda h: h.date_from <= session.start_datetime <= h.date_to):
                continue
            lines += [
                'BEGIN:VEVENT',
                'UID:orbix-session-%s@%s' % (session.id, request.httprequest.host),
                'DTSTAMP:%s' % stamp,
                'DTSTART:%s' % session.start_datetime.strftime('%Y%m%dT%H%M%SZ'),
                'DTEND:%s' % session.end_datetime.strftime('%Y%m%dT%H%M%SZ'),
                'SUMMARY:%s' % _ics_escape(session.subject_id.name or 'Class'),
                'DESCRIPTION:%s' % _ics_escape(session.faculty_id.name or ''),
                'LOCATION:%s' % _ics_escape(session.classroom_id.name or ''),
                'END:VEVENT',
            ]
        lines.append('END:VCALENDAR')
        return api_file_response(('\r\n'.join(lines) + '\r\n').encode(), 'timetable.ics', 'text/calendar')

    @http.route('/api/v1/parent/dashboard', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def dashboard(self, student_id=None, **kwargs):
        student, error = _get_authorized_student(student_id)
        if error:
            return error

        today = fields.Date.today()
        attendance = student._summarize_attendance_rows(
            student._get_attendance_rows(today - timedelta(days=30), today))

        now = fields.Datetime.now()
        upcoming_sessions = request.env['op.session'].sudo().search(_sessions_domain(student) + [
            ('start_datetime', '>=', now),
            ('state', '!=', 'cancel'),
        ], order='start_datetime asc', limit=5)

        latest_result = request.env['op.marksheet.line'].sudo().search([
            ('student_id', '=', student.id),
            ('marksheet_reg_id.state', '=', 'validated'),
        ], order='generated_date desc', limit=1)

        return api_response({
            'student': {
                'id': student.id,
                'name': student.name,
            },
            'fee_summary': student.get_fee_payment_summary(),
            'attendance_last_30_days': {
                'total': attendance['total'],
                'present': attendance['present'],
                'attendance_percentage': attendance['percentage'],
            },
            'upcoming_sessions': [{
                'id': s.id,
                'subject': s.subject_id.display_name,
                'start_datetime': fields.Datetime.to_string(s.start_datetime),
            } for s in upcoming_sessions],
            'latest_exam_result': {
                'percentage': latest_result.percentage,
                'grade': latest_result.grade,
                'status': latest_result.status,
            } if latest_result else None,
        })
