# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""The teacher app's Attendance screens: the Student tab (a class on one
day: cards, the list with today's status and ✓ / ✗, class summary and
alerts), the month grid (P / A / H per student and day) and the Teacher
tab (the teacher's own attendance, leave cards and month calendar).

Attendance is marked per period (op.session). A student's status for a
day is the worst mark of that day's periods in the section: absent, then
late, then excused, then present. ✓ / ✗ marks the teacher's own periods
in that section that day (or one period: session_id)."""
import calendar as month_calendar
import re
from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta

import pytz

from odoo import fields, http
from odoo.http import request

from odoo.addons.bxi_api.controllers.auth import api_error, api_response, parse_int, require_auth

from .academic_admin import _school_tz
from .attendance import write_period_marks
from .common import date_str, json_body, parse_date, parse_pagination, ref, resolve_record, running_enrollments
from .teacher_insights import attendance_counts, attendance_rate, forbidden, pct, section_students, teacher_scope, teaches

STATUSES = ('present', 'absent', 'late', 'excused')
# Worst first: the day's status is the first of these a period has.
DAY_ORDER = ('absent', 'late', 'excused', 'present')
LETTERS = {'present': 'P', 'absent': 'A', 'late': 'L', 'excused': 'E'}
HOLIDAY_LETTER = 'H'
LEGEND = [{'code': 'P', 'label': 'Present'}, {'code': 'A', 'label': 'Absent'}, {'code': 'L', 'label': 'Late'},
          {'code': 'E', 'label': 'Excused'}, {'code': 'H', 'label': 'Holiday'}]
DEFAULT_THRESHOLD = 75.0
SERIOUS_THRESHOLD = 60.0
MONTH_RE = re.compile(r'^(\d{4})-(\d{2})$')
WEEKDAYS = ('mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun')
# Leave cards of the Teacher tab, matched on the leave type's name.
LEAVE_CARDS = (('sick', 'Sick Leave', ('sick', 'medical')), ('casual', 'Casual Leave', ('casual',)),
               ('earned', 'Earned Leave', ('earn', 'privilege', 'annual')))


def _month(value, today):
    """(first, last) of "YYYY-MM" (default this month), or raise ValueError."""
    if not value:
        first = today.replace(day=1)
    else:
        match = MONTH_RE.match(value)
        if not match:
            raise ValueError('month')
        first = date(int(match.group(1)), int(match.group(2)), 1)
    return first, first.replace(day=month_calendar.monthrange(first.year, first.month)[1])


def _utc_bounds(tz, first, last):
    start = tz.localize(datetime.combine(first, time.min)).astimezone(pytz.utc).replace(tzinfo=None)
    end = tz.localize(datetime.combine(last, time.max)).astimezone(pytz.utc).replace(tzinfo=None)
    return start, end


def _local_date(tz, value):
    return pytz.utc.localize(value).astimezone(tz).date() if value else None


def holiday_days(env, tz, first, last, course=None):
    """{day: holiday name} of the school's holidays first..last (those for
    some classes only count when `course` - one class or several - is one
    of them)."""
    start, end = _utc_bounds(tz, first, last)
    days = {}
    for leave in env['resource.calendar.leaves'].sudo().search([
            ('resource_id', '=', False), ('date_from', '<=', end), ('date_to', '>=', start),
            ('company_id', 'in', [False, env.company.id])]):
        if leave.bxi_class_ids and (not course or not course & leave.bxi_class_ids):
            continue
        day, stop = max(_local_date(tz, leave.date_from), first), min(_local_date(tz, leave.date_to), last)
        while day <= stop:
            days.setdefault(day, leave.name)
            day += timedelta(days=1)
    return days


def _work_weekdays(calendar):
    """Weekday numbers (Monday 0) the working-time calendar has hours on;
    Monday to Saturday when it has none."""
    days = {int(a.dayofweek) for a in calendar.attendance_ids} if calendar else set()
    return days or {0, 1, 2, 3, 4, 5}


def _day_status(statuses):
    for status in DAY_ORDER:
        if status in statuses:
            return status
    return None


def _photo_url(student):
    return '/api/v1/students/%d/photo' % student.id if student.image_128 else None


def _period_dict(session, teacher, marked):
    return {
        'id': session.id, 'subject': ref(session.subject_id), 'teacher': ref(session.faculty_id),
        'start': date_str(session.start_datetime), 'end': date_str(session.end_datetime),
        'is_mine': bool(teacher) and session.faculty_id == teacher, 'marked': session.id in marked,
    }


class BxiTeacherAttendanceController(http.Controller):

    # -- shared ---------------------------------------------------------------

    def _section(self, env, kwargs):
        """(teacher, staff, section, subject, error) for ?section_id and
        ?subject_id: a teacher of the section, or staff."""
        teacher, staff, error = teacher_scope(env, kwargs, required=False)
        if error:
            return None, None, None, None, error
        if not kwargs.get('section_id'):
            return None, None, None, None, api_error('section_id is required.', status=400, code='missing_section_id')
        section, error = resolve_record(env, 'op.batch', kwargs['section_id'], 'section_id')
        if error:
            return None, None, None, None, error
        subject = env['op.subject']
        if kwargs.get('subject_id'):
            subject, error = resolve_record(env, 'op.subject', kwargs['subject_id'], 'subject_id')
            if error:
                return None, None, None, None, error
        if not staff and not teaches(env, teacher, section):
            return None, None, None, None, forbidden('You do not teach this class.')
        return teacher, staff, section, subject, None

    def _periods(self, env, section, day, subject=None):
        domain = [('batch_id', '=', section.id), ('session_date', '=', day), ('state', '!=', 'cancel')]
        if subject:
            domain.append(('subject_id', '=', subject.id))
        return env['op.session'].sudo().search(domain, order='start_datetime, id')

    def _marks(self, env, sessions):
        """{student id: {session id: status}} of the periods' marks."""
        marks = defaultdict(dict)
        for attendance in env['hr.attendance'].sudo().search([
                ('session_id', 'in', sessions.ids), ('status', '!=', False), ('student_id', '!=', False)]):
            marks[attendance.student_id.id][attendance.session_id.id] = attendance.status
        return marks

    # -- Student tab ----------------------------------------------------------

    @http.route('/api/v1/teacher/attendance', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def class_day(self, **kwargs):
        """The Student tab for ?section_id on ?date (default today),
        ?subject_id to count one subject's periods only, ?q (name or roll
        number), ?threshold (alerts below this overall %, default 75).
        `cards`: total, present (late counts as present), absent, excused,
        not marked and today's %. `students`: roll number, photo, overall %
        (every marked period up to the date), today's status. ✓ / ✗:
        POST /api/v1/teacher/attendance/mark, which marks `mark_period_ids`."""
        env = request.env
        teacher, staff, section, subject, error = self._section(env, kwargs)
        if error:
            return error
        tz = _school_tz(env)
        today = datetime.now(tz).date()
        day, error = parse_date(kwargs['date'], 'date') if kwargs.get('date') else (today, None)
        if error:
            return error
        threshold = DEFAULT_THRESHOLD
        if kwargs.get('threshold'):
            try:
                threshold = float(kwargs['threshold'])
            except ValueError:
                threshold = -1
            if not 0 < threshold <= 100:
                return api_error('threshold must be a number from 1 to 100.', status=400, code='invalid_threshold')
        periods = self._periods(env, section, day, subject or None)
        marks = self._marks(env, periods)
        mine = periods.filtered(lambda s: s.faculty_id == teacher) if teacher else periods
        students = section_students(env, section)
        enrollments = running_enrollments(env, students)
        overall = attendance_counts(env, section, subject or None, date_to=day)
        holiday = holiday_days(env, tz, day, day, section.course_id).get(day)

        q = (kwargs.get('q') or '').strip().lower()
        rows, statuses = [], Counter()
        for student in students:
            enrollment = enrollments.get(student.id)
            status = _day_status(set(marks.get(student.id, {}).values()))
            statuses[status or 'not_marked'] += 1
            roll = enrollment.roll_number if enrollment else None
            if q and q not in (student.name or '').lower() and q != (roll or '').lower():
                continue
            rows.append({
                'student': ref(student), 'roll_number': roll or None, 'photo_url': _photo_url(student),
                'overall_pct': attendance_rate(overall.get(student.id, Counter())),
                'today_status': status, 'today_letter': LETTERS.get(status),
                'periods': {str(sid): st for sid, st in marks.get(student.id, {}).items()},
            })
        present = statuses['present'] + statuses['late']
        marked = sum(n for key, n in statuses.items() if key != 'not_marked')
        rated = [r for r in rows if r['overall_pct'] is not None]
        lowest = min(rated, key=lambda r: r['overall_pct']) if rated else None
        alerts = sorted([r for r in rated if r['overall_pct'] < threshold], key=lambda r: r['overall_pct'])
        return api_response({
            'date': date_str(day), 'is_today': day == today, 'section': ref(section), 'class': ref(section.course_id),
            'subject': ref(subject) if subject else None,
            'is_holiday': bool(holiday), 'holiday': holiday or None,
            'periods': [_period_dict(s, teacher, {sid for m in marks.values() for sid in m}) for s in periods],
            'mark_period_ids': mine.ids,
            'can_mark': bool(mine) and day <= today and not holiday,
            'cards': {
                'total_students': len(students), 'present': present, 'absent': statuses['absent'],
                'late': statuses['late'], 'excused': statuses['excused'], 'not_marked': statuses['not_marked'],
                'today_pct': pct(present, marked),
            },
            'students': rows,
            'class_summary': {
                'average_pct': round(sum(r['overall_pct'] for r in rated) / len(rated), 1) if rated else None,
                'highest_pct': max(r['overall_pct'] for r in rated) if rated else None,
                'lowest_pct': lowest['overall_pct'] if lowest else None,
                'lowest_student': lowest['student'] if lowest else None,
            },
            'threshold': threshold,
            'alerts': [{'student': r['student'], 'roll_number': r['roll_number'], 'overall_pct': r['overall_pct'],
                        'level': 'serious' if r['overall_pct'] < SERIOUS_THRESHOLD else 'warning',
                        'message': '%s below %g%%' % (r['student']['name'], threshold)} for r in alerts],
        })

    @http.route('/api/v1/teacher/attendance/mark', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def mark_day(self, **kwargs):
        """✓ / ✗ on the Student tab: {"section_id", "date"? (default
        today), "session_id"? (one period; default: the caller's periods in
        the section that day), "marks": [{"student_id", "status":
        present|absent|late|excused, "remark"?}]}. Every row is checked
        first, then all are saved; answers the Student tab again."""
        env = request.env
        payload = json_body()
        teacher, staff, section, _subject, error = self._section(env, payload)
        if error:
            return error
        tz = _school_tz(env)
        today = datetime.now(tz).date()
        day, error = parse_date(payload['date'], 'date') if payload.get('date') else (today, None)
        if error:
            return error
        if day > today:
            return api_error('Attendance cannot be marked for a future day.', status=400, code='future_date')
        holiday = holiday_days(env, tz, day, day, section.course_id).get(day)
        if holiday:
            return api_error('%s is a holiday (%s).' % (date_str(day), holiday), status=400, code='holiday')
        periods = self._periods(env, section, day)
        if payload.get('session_id'):
            session_id, error = parse_int(payload['session_id'], 'session_id')
            if error:
                return error
            periods = periods.filtered(lambda s: s.id == session_id)
            if not periods:
                return api_error('That period is not in this class on that day.', status=400, code='invalid_session')
        if not staff:
            periods = periods.filtered(lambda s: s.faculty_id == teacher)
        if not periods:
            return api_error('You have no period in this class on that day.', status=400, code='no_period')
        entries = payload.get('marks')
        if not entries or not isinstance(entries, list) or not all(isinstance(e, dict) for e in entries):
            return api_error('marks must be a list of {"student_id", "status", "remark"?} objects.', status=400,
                             code='invalid_marks')
        enrolled = {s.id: s for s in section_students(env, section)}
        rows = []
        for entry in entries:
            student_id, error = parse_int(entry.get('student_id'), 'student_id')
            if error:
                return error
            student = enrolled.get(student_id)
            if not student:
                return api_error('Student %s is not in this class.' % student_id, status=400, code='not_in_class')
            if entry.get('status') not in STATUSES:
                return api_error('status must be one of present, absent, late, excused.', status=400,
                                 code='invalid_status')
            remark = entry.get('remark')
            if remark is not None and not isinstance(remark, str):
                return api_error('remark must be text.', status=400, code='invalid_remark')
            if not student.employee_id:
                student._ensure_attendance_employee()
            rows.append((student, entry['status'], remark))
        for period in periods:
            write_period_marks(period, rows)
        kwargs = {'section_id': section.id, 'date': date_str(day)}
        if payload.get('teacher_id'):
            kwargs['teacher_id'] = payload['teacher_id']
        return self.class_day(**kwargs)

    @http.route('/api/v1/teacher/attendance/grid', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def grid(self, **kwargs):
        """The month grid (Attendance - View Student Attendance): ?section_id,
        ?month=YYYY-MM (default this month), ?subject_id, ?q, paging.
        `days`: each day of the month with weekday, holiday and whether it
        is a school day. Each student's `days` maps the date to P / A / L /
        E (the day's worst mark), H (holiday) or null (not marked, no
        school, or still to come)."""
        env = request.env
        teacher, staff, section, subject, error = self._section(env, kwargs)
        if error:
            return error
        tz = _school_tz(env)
        today = datetime.now(tz).date()
        try:
            first, last = _month(kwargs.get('month'), today)
        except ValueError:
            return api_error('month must be YYYY-MM.', status=400, code='invalid_month')
        limit, offset, error = parse_pagination(kwargs, default_limit=100)
        if error:
            return error
        domain = [('batch_id', '=', section.id), ('session_date', '>=', first), ('session_date', '<=', last),
                  ('state', '!=', 'cancel')]
        if subject:
            domain.append(('subject_id', '=', subject.id))
        sessions = env['op.session'].sudo().search(domain)
        session_day = {s.id: s.session_date for s in sessions}
        school_days = set(session_day.values())
        holidays = holiday_days(env, tz, first, last, section.course_id)
        weekdays = _work_weekdays(env.company.resource_calendar_id)
        days = []
        day = first
        while day <= last:
            days.append({'date': date_str(day), 'day': day.day, 'weekday': WEEKDAYS[day.weekday()],
                         'holiday': holidays.get(day), 'is_holiday': day in holidays,
                         'is_school_day': day not in holidays and (day in school_days or day.weekday() in weekdays),
                         'is_future': day > today, 'is_today': day == today})
            day += timedelta(days=1)

        per_day = defaultdict(lambda: defaultdict(set))  # student -> day -> statuses
        for attendance in env['hr.attendance'].sudo().search([
                ('session_id', 'in', sessions.ids), ('status', '!=', False), ('student_id', '!=', False)]):
            per_day[attendance.student_id.id][session_day[attendance.session_id.id]].add(attendance.status)

        students = section_students(env, section)
        enrollments = running_enrollments(env, students)
        q = (kwargs.get('q') or '').strip().lower()
        if q:
            students = students.filtered(
                lambda s: q in (s.name or '').lower()
                or q == ((enrollments.get(s.id) and enrollments[s.id].roll_number) or '').lower())
        today_counts, month_counts = Counter(), Counter()
        rows = []
        for student in students:
            cells, counts = {}, Counter()
            for item in days:
                key = fields.Date.to_date(item['date'])
                if item['is_holiday']:
                    cells[item['date']] = HOLIDAY_LETTER
                    continue
                status = _day_status(per_day[student.id].get(key, set()))
                cells[item['date']] = LETTERS.get(status)
                if status:
                    counts[status] += 1
                    if key == today:
                        today_counts[status] += 1
            month_counts.update(counts)
            enrollment = enrollments.get(student.id)
            rows.append({'student': ref(student), 'roll_number': enrollment.roll_number if enrollment else None,
                         'days': cells, 'present': counts['present'] + counts['late'], 'absent': counts['absent'],
                         'late': counts['late'], 'excused': counts['excused'],
                         'pct': pct(counts['present'] + counts['late'], sum(counts.values()))})
        total = len(rows)
        return api_response({
            'section': ref(section), 'class': ref(section.course_id), 'subject': ref(subject) if subject else None,
            'month': first.strftime('%Y-%m'), 'title': 'Attendance - %s' % first.strftime('%B %Y'),
            'days': days, 'legend': LEGEND, 'students': rows[offset:offset + limit],
            'today_pct': pct(today_counts['present'] + today_counts['late'], sum(today_counts.values()))
            if first <= today <= last else None,
            'month_pct': pct(month_counts['present'] + month_counts['late'], sum(month_counts.values())),
        }, meta={'total': total, 'limit': limit, 'offset': offset})

    # -- Teacher tab ----------------------------------------------------------

    @http.route('/api/v1/teacher/my-attendance', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def my_attendance(self, **kwargs):
        """The Teacher tab: the caller's own attendance in ?month=YYYY-MM
        (default this month; coordinators and the office: ?teacher_id).
        A working day (the teacher's working hours, no school holiday) is
        present with a check-in, on leave with approved time off, else
        absent once it has passed. `overall_pct`: present out of the
        working days so far; `change_pct`: against last month. `leave_cards`:
        Sick / Casual / Earned balances; `holidays_this_year`. `days`: the
        month calendar."""
        env = request.env
        teacher, _staff, error = teacher_scope(env, kwargs)
        if error:
            return error
        employee = (teacher.emp_id or teacher.user_id.employee_id).sudo()
        if not employee:
            return api_error('No employee record is linked to this teacher.', status=403, code='no_employee')
        tz = _school_tz(env)
        today = datetime.now(tz).date()
        try:
            first, last = _month(kwargs.get('month'), today)
        except ValueError:
            return api_error('month must be YYYY-MM.', status=400, code='invalid_month')
        days, summary = self._employee_month(env, employee, tz, first, last, today)
        previous_first = (first - timedelta(days=1)).replace(day=1)
        _prev_days, previous = self._employee_month(env, employee, tz, previous_first, first - timedelta(days=1),
                                                    today)
        change = None
        if summary['overall_pct'] is not None and previous['overall_pct'] is not None:
            change = round(summary['overall_pct'] - previous['overall_pct'], 1)
        year_first, year_last = date(first.year, 1, 1), date(first.year, 12, 31)
        return api_response(dict(
            summary, teacher=ref(teacher), month=first.strftime('%Y-%m'), title=first.strftime('%B %Y'),
            change_pct=change, previous_month_pct=previous['overall_pct'],
            leave_cards=self._leave_cards(env, employee),
            holidays_this_year=len(holiday_days(env, tz, year_first, year_last)),
            days=days, legend=[{'code': 'present', 'label': 'Present'}, {'code': 'absent', 'label': 'Absent'},
                               {'code': 'leave', 'label': 'On Leave'}, {'code': 'holiday', 'label': 'Holiday'}],
        ))

    def _employee_month(self, env, employee, tz, first, last, today):
        start, end = _utc_bounds(tz, first, last)
        checkins = defaultdict(list)
        for attendance in env['hr.attendance'].sudo().search([
                ('employee_id', '=', employee.id), ('check_in', '>=', start), ('check_in', '<=', end)],
                order='check_in'):
            checkins[_local_date(tz, attendance.check_in)].append(attendance)
        leave_of = {}
        for leave in env['hr.leave'].sudo().search([
                ('employee_id', '=', employee.id), ('state', '=', 'validate'),
                ('request_date_from', '<=', last), ('request_date_to', '>=', first)]):
            day = max(leave.request_date_from, first)
            while day <= min(leave.request_date_to, last):
                leave_of.setdefault(day, leave)
                day += timedelta(days=1)
        holidays = holiday_days(env, tz, first, last)
        weekdays = _work_weekdays(employee.resource_calendar_id or env.company.resource_calendar_id)
        days, counts, reasons = [], Counter(), Counter()
        day = first
        while day <= last:
            rows = checkins.get(day, [])
            leave = leave_of.get(day)
            if rows:
                status = 'present'
            elif day in holidays:
                status = 'holiday'
            elif day.weekday() not in weekdays:
                status = 'weekend'
            elif leave:
                status = 'leave'
            elif day > today:
                status = 'future'
            elif day == today:
                status = 'not_checked_in'
            else:
                status = 'absent'
            if status in ('present', 'absent', 'leave'):
                counts[status] += 1
            if leave and status == 'leave':
                reasons[leave.holiday_status_id.name] += 1
            worked = sum(((a.check_out or a.check_in) - a.check_in).total_seconds() for a in rows) / 3600.0
            days.append({
                'date': date_str(day), 'day': day.day, 'weekday': WEEKDAYS[day.weekday()], 'status': status,
                'check_in': date_str(rows[0].check_in) if rows else None,
                'check_out': date_str(rows[-1].check_out) if rows and rows[-1].check_out else None,
                'hours': round(worked, 2) if rows else None,
                'leave_type': ref(leave.holiday_status_id) if leave else None,
                'holiday': holidays.get(day),
            })
            day += timedelta(days=1)
        working = counts['present'] + counts['absent'] + counts['leave']
        return days, {
            'working_days': working, 'present_days': counts['present'],
            'absent_days': counts['absent'] + counts['leave'], 'unexplained_absences': counts['absent'],
            'leave_days': counts['leave'], 'absent_reason': reasons.most_common(1)[0][0] if reasons else None,
            'overall_pct': pct(counts['present'], working),
        }

    def _leave_cards(self, env, employee):
        types = env['hr.leave.type'].sudo().with_context(employee_id=employee.id).search([
            '|', ('company_id', '=', False), ('company_id', '=', employee.company_id.id)])
        cards = []
        for key, label, words in LEAVE_CARDS:
            named = types.filtered(lambda t, w=words: any(word in (t.name or '').lower() for word in w))
            # A type the teacher holds days of comes before a look-alike they have none of.
            match = (named.filtered(lambda t: t.requires_allocation and t.max_leaves) or named)[:1]
            cards.append({
                'key': key, 'label': label, 'type': ref(match) if match else None,
                'allocated': match.max_leaves if match and match.requires_allocation else None,
                'taken': match.leaves_taken if match and match.requires_allocation else None,
                'remaining': match.virtual_remaining_leaves if match and match.requires_allocation else None,
            })
        return cards
