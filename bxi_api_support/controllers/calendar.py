# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""School calendar: public holidays (resource.calendar.leaves without a
resource - the school-wide closures bxi_academic_management manages) and,
per student, holidays + exams + events + PTMs + homework deadlines +
online tests + lab sessions on one timeline (the Smart Calendar)."""
import calendar as month_calendar
import re
from datetime import date, datetime, time, timedelta

import pytz

from odoo import fields, http
from odoo.fields import Domain
from odoo.http import request

from odoo.addons.bxi_api.controllers.auth import api_error, api_response, require_auth

from .academic_admin import _holiday_dict, _school_tz
from .common import date_str, get_app_student, running_enrollment, school_context

DEFAULT_RANGE_DAYS = 90
MONTH_RE = re.compile(r'^(\d{4})-(\d{2})$')

# The Smart Calendar's chip colours, by item type (the app maps the name to
# its own palette): exams red, online tests (quizzes) blue, homework
# purple, lab sessions green.
COLORS = {
    'holiday': 'yellow',
    'exam': 'red',
    'assessment': 'blue',
    'assignment': 'purple',
    'lab': 'green',
    'event': 'blue',
    'ptm': 'orange',
    'orientation': 'indigo',
    'period': 'teal',
}

# Event audiences a student's calendar shows; a parent looking at their
# child's calendar also gets the parents' events.
STUDENT_EVENT_AUDIENCES = ('everyone', 'all_students')
PARENT_EVENT_AUDIENCES = ('all_parents',)


def _local_bounds(tz, first, last):
    """Naive UTC datetimes covering the school days first..last."""
    start = tz.localize(datetime.combine(first, time.min)).astimezone(pytz.utc).replace(tzinfo=None)
    end = tz.localize(datetime.combine(last, time.max)).astimezone(pytz.utc).replace(tzinfo=None)
    return start, end


def _parse_range(date_from, date_to, tz=None):
    """(start, end) naive UTC datetimes covering whole school days, default
    today..+90d, or raises ValueError for a malformed date."""
    tz = tz or _school_tz(request.env(su=True))
    first = fields.Date.to_date(date_from) if date_from else _local_today(tz)
    last = fields.Date.to_date(date_to) if date_to else first + timedelta(days=DEFAULT_RANGE_DAYS)
    if last < first:
        raise ValueError('date_to before date_from')
    return _local_bounds(tz, first, last)


def _local_today(tz):
    return pytz.utc.localize(fields.Datetime.now()).astimezone(tz).date()


def _month_grid(month):
    """(first, last, grid_first, grid_last) for "YYYY-MM": the month and
    the whole Sunday..Saturday weeks the month view draws."""
    match = MONTH_RE.match(month or '')
    if not match:
        raise ValueError('month')
    year, number = int(match.group(1)), int(match.group(2))
    first = date(year, number, 1)  # raises ValueError for month 13
    last = date(year, number, month_calendar.monthrange(year, number)[1])
    grid_first = first - timedelta(days=(first.weekday() + 1) % 7)
    grid_last = last + timedelta(days=(5 - last.weekday()) % 7)
    return first, last, grid_first, grid_last


def _holidays(start, end):
    return request.env['resource.calendar.leaves'].sudo().search([
        ('resource_id', '=', False), ('date_from', '<=', end), ('date_to', '>=', start),
        ('company_id', 'in', [False, request.env.company.id]),
    ], order='date_from')


def _local(tz, value):
    return pytz.utc.localize(value).astimezone(tz).replace(tzinfo=None) if value else None


def _item(tz, kind, record_id, title, begin, finish, all_day=False, **extra):
    """One calendar entry: start / end are naive UTC (as everywhere in the
    API), start_local / end_local and date / end_date the school's clock."""
    begin_local, finish_local = _local(tz, begin), _local(tz, finish)
    return dict({
        'type': kind, 'id': record_id, 'title': title,
        'start': date_str(begin), 'end': date_str(finish),
        'start_local': date_str(begin_local), 'end_local': date_str(finish_local),
        'date': date_str(begin_local.date()) if begin_local else None,
        'end_date': date_str(finish_local.date()) if finish_local else None,
        'all_day': all_day, 'color': COLORS[kind],
    }, **extra)


def _float_time(day, hours, tz):
    """A day + float hours (9.5 = 09:30) on the school's clock -> naive UTC."""
    whole = int(hours or 0)
    minutes = int(round(((hours or 0) - whole) * 60))
    local = datetime.combine(day, time(min(whole, 23), 0)) + timedelta(minutes=minutes)
    return tz.localize(local).astimezone(pytz.utc).replace(tzinfo=None)


def _student_events_domain(env, enrollment):
    """Events meant for this student - their class and section, not the
    caller's (a coordinator, or a parent of children in two classes,
    would otherwise get every class's events)."""
    audiences = list(STUDENT_EVENT_AUDIENCES)
    if 'parent' in env.user._bxi_roles(school_context(env)):
        audiences += PARENT_EVENT_AUDIENCES
    domain = Domain('target_audience', 'in', audiences)
    if enrollment:
        domain |= Domain.AND([
            Domain('target_audience', '=', 'specific_class'),
            Domain('course_ids', '=', False) | Domain('course_ids', 'in', enrollment.course_id.ids),
            Domain('batch_ids', '=', False) | Domain('batch_ids', 'in', enrollment.batch_id.ids),
        ])
    return domain


def student_calendar_items(env, student, tz, start, end):
    """The Smart Calendar's own items of one student between start and
    end (naive UTC): holidays, exams, PTMs, labs, homework due, online
    tests and events - unsorted, without other modules' additions."""
    enrollment = running_enrollment(student)
    items = []
    for holiday in _holidays(start, end):
        # A holiday for some classes only (Academic Planner's "Applicable To").
        if holiday.bxi_class_ids and not (enrollment and enrollment.course_id in holiday.bxi_class_ids):
            continue
        item = _item(tz, 'holiday', holiday.id, holiday.name, holiday.date_from, holiday.date_to,
                     all_day=True, description=holiday.description or None)
        items.append(item)

    if enrollment:
        exams = env['op.exam'].sudo().search([
            ('session_id.course_id', '=', enrollment.course_id.id),
            ('session_id.state', 'in', ('schedule', 'held', 'done')),
            '|', ('session_id.batch_id', '=', False), ('session_id.batch_id', '=', enrollment.batch_id.id),
            ('start_time', '<=', end), ('end_time', '>=', start), ('state', '!=', 'cancel'),
        ])
        items += [_item(tz, 'exam', e.id, f'{e.subject_id.name or e.name} exam', e.start_time, e.end_time,
                        session_id=e.session_id.id, subject=e.subject_id.name or None)
                  for e in exams]

        meetings = env['bxi.ptm.meeting'].sudo().search([
            ('class_ids', 'in', enrollment.course_id.id),
            ('start_datetime', '<=', end), ('end_datetime', '>=', start),
        ])
        meetings = meetings.filtered(lambda m: m._bxi_covers(enrollment.course_id, enrollment.batch_id))
        items += [_item(tz, 'ptm', m.id, m.name, m.start_datetime, m.end_datetime, venue=m.venue)
                  for m in meetings]

        # Lab sessions of the section (the Smart Calendar's "Science Lab").
        local_first, local_last = _local(tz, start).date(), _local(tz, end).date()
        labs = env['lab.session'].sudo().search([
            ('batch_id', '=', enrollment.batch_id.id), ('state', 'not in', ('draft', 'cancelled')),
            ('date', '>=', local_first), ('date', '<=', local_last),
            '|', ('student_ids', '=', False), ('student_ids', 'in', student.id),
        ], order='date, start_time')
        for lab in labs:
            subject = lab.subject_id.name
            items.append(_item(
                tz, 'lab', lab.id, f'{subject} lab' if subject else (lab.experiment_id.name or lab.name),
                _float_time(lab.date, lab.start_time, tz), _float_time(lab.date, lab.end_time, tz),
                subject=subject or None, room=lab.room_id.name or None,
                experiment=lab.experiment_id.name or None))

    # Homework due in the range (the Smart Calendar's "History Essay").
    assignments = env['op.assignment'].sudo().search([
        ('allocation_ids', 'in', student.id), ('state', 'in', ('publish', 'finish')),
        ('submission_date', '>=', start), ('submission_date', '<=', end)])
    items += [_item(tz, 'assignment', a.id, a.name, a.submission_date, a.submission_date,
                    subject=a.subject_id.name or None) for a in assignments]

    # Online tests (bxi_assessment_hub) the student is assigned to.
    if 'bxi.assessment.session' in env:
        sessions = env['bxi.assessment.session'].sudo().search([
            ('student_ids', 'in', student.id), ('state', '!=', 'cancelled'),
            ('exam_date', '>=', _local(tz, start).date()), ('exam_date', '<=', _local(tz, end).date())])
        for session in sessions:
            begin = _float_time(session.exam_date, session.exam_time, tz)
            items.append(_item(tz, 'assessment', session.id, session.exam_id.name, begin,
                               begin + timedelta(minutes=session.exam_id.duration or 60),
                               subject=session.exam_id.subject_id.name or None))

    events = env['event.event'].sudo().search(Domain.AND([
        _student_events_domain(env, enrollment),
        Domain('date_begin', '<=', end), Domain('date_end', '>=', start),
    ]))
    items += [_item(tz, 'event', e.id, e.name, e.date_begin, e.date_end, category=e.event_category)
              for e in events]
    return items


class BxiApiSupportCalendarController(http.Controller):

    def _bxi_more_items(self, student, enrollment, tz, start, end):
        """Calendar items of other modules (start..end are naive UTC); they
        override this and add to the list."""
        return []

    @http.route('/api/v1/calendar/holidays', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def holidays(self, date_from=None, date_to=None, **kwargs):
        try:
            start, end = _parse_range(date_from, date_to)
        except ValueError:
            return api_error('date_from/date_to must be YYYY-MM-DD.', status=400, code='invalid_date')
        # start_date / end_date are the school's days (the Edit Holiday
        # screen's dates); date_from / date_to stay the stored UTC bounds.
        return api_response({'holidays': [_holiday_dict(leave) for leave in _holidays(start, end)]})

    @http.route('/api/v1/calendar', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def calendar(self, student_id=None, date_from=None, date_to=None, month=None, **kwargs):
        """Everything on the student's calendar, sorted by start: holiday,
        exam, ptm, event, assignment (homework due), assessment (online
        test) and lab. The range is ?month=YYYY-MM (the whole Sunday-Saturday
        weeks of the month grid) or date_from..date_to (school days, default
        the next 90 days); "Today's Events" is date_from = date_to = today.
        A student's own login may leave student_id out."""
        student, error = get_app_student(request.env, student_id)
        if error:
            return error
        tz = _school_tz(request.env(su=True))  # the school's calendar is staff-only
        grid = None
        try:
            if month:
                first, last, grid_first, grid_last = _month_grid(month)
                grid = {'month': month, 'first_day': date_str(first), 'last_day': date_str(last)}
                start, end = _local_bounds(tz, grid_first, grid_last)
            else:
                start, end = _parse_range(date_from, date_to, tz)
        except ValueError:
            if month:
                return api_error('month must be YYYY-MM.', status=400, code='invalid_month')
            return api_error('date_from/date_to must be YYYY-MM-DD, date_from first.', status=400,
                             code='invalid_date')
        enrollment = running_enrollment(student)
        items = student_calendar_items(request.env, student, tz, start, end)

        items += self._bxi_more_items(student, enrollment, tz, start, end)
        items.sort(key=lambda item: (item['start'] or '', item['type'], item['id']))
        data = {'student_id': student.id, 'timezone': tz.zone,
                'date_from': date_str(_local(tz, start).date()), 'date_to': date_str(_local(tz, end).date()),
                'today': date_str(_local_today(tz)), 'items': items}
        if grid:
            data.update(grid)
        return api_response(data)
