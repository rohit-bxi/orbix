# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""The teacher's Smart Calendar - their sections' exams, the homework they
set, their online tests and labs, PTMs, events and holidays (and, when
asked, their own periods) - with Today's Events, the announcement banner
and Work Areas; and Export Schedule for the timetable (PDF or .ics)."""
from datetime import timedelta

from odoo import fields, http
from odoo.fields import Domain
from odoo.http import request

from odoo.addons.bxi_api.controllers.auth import api_error, api_file_response, api_response, require_auth

from .academic_admin import _school_tz
from .announcement import AUDIENCES_BY_ROLE, _author
from .calendar import _float_time, _holidays, _item, _local, _local_bounds, _local_today, _month_grid, _parse_range
from .common import audience_domain, date_str, section_label
from .teacher_attendance import holiday_days
from .teacher_insights import teacher_scope, teacher_sections

TEACHER_EVENT_AUDIENCES = ('everyone', 'all_teachers')
BANNER_DAYS = 14
BANNER_PRIORITIES = ('high', 'urgent')
EXAM_SOON_DAYS = 14
UNMARKED_DAYS = 7
MAX_EXPORT_DAYS = 92
TRUE = ('1', 'true', 'True', 'yes')


def _period_title(session):
    return ' · '.join(part for part in (session.subject_id.name, section_label(session.batch_id)
                                        if session.batch_id else None) if part)


def _section_exams_domain(sections, start, end):
    return [
        ('session_id.course_id', 'in', sections.course_id.ids),
        ('session_id.state', 'in', ('schedule', 'held', 'done')),
        '|', ('session_id.batch_id', '=', False), ('session_id.batch_id', 'in', sections.ids),
        ('start_time', '<=', end), ('end_time', '>=', start), ('state', '!=', 'cancel'),
    ]


def _in_days(days):
    return 'today' if days == 0 else 'tomorrow' if days == 1 else 'in %s days' % days


def _ics_text(value):
    return (value or '').replace('\\', '\\\\').replace(';', '\\;').replace(',', '\\,').replace('\n', '\\n')


def _ics_stamp(value):
    return value.strftime('%Y%m%dT%H%M%SZ')


class BxiApiSupportTeacherCalendarController(http.Controller):

    def _bxi_teacher_more_items(self, teacher, sections, tz, start, end):
        """Calendar items of other modules for the teacher (start..end are
        naive UTC); they override this and add to the list."""
        return []

    def _teacher_items(self, env, teacher, sections, tz, start, end, periods=False):
        courses = sections.course_id
        items = []
        for holiday in _holidays(start, end):
            if holiday.bxi_class_ids and not holiday.bxi_class_ids & courses:
                continue
            items.append(_item(tz, 'holiday', holiday.id, holiday.name, holiday.date_from, holiday.date_to,
                               all_day=True, description=holiday.description or None))

        if sections:
            for exam in env['op.exam'].sudo().search(_section_exams_domain(sections, start, end)):
                batch = exam.session_id.batch_id
                items.append(_item(tz, 'exam', exam.id, '%s exam' % (exam.subject_id.name or exam.name),
                                   exam.start_time, exam.end_time, session_id=exam.session_id.id,
                                   subject=exam.subject_id.name or None, class_name=exam.session_id.course_id.name,
                                   section=section_label(batch) if batch else None))
            meetings = env['bxi.ptm.meeting'].sudo().search([
                ('start_datetime', '<=', end), ('end_datetime', '>=', start),
                '|', ('teacher_ids', 'in', teacher.id), ('class_ids', 'in', courses.ids)])
            meetings = meetings.filtered(lambda m: teacher in m.teacher_ids or m._bxi_covers(courses, sections))
            items += [_item(tz, 'ptm', m.id, m.name, m.start_datetime, m.end_datetime, venue=m.venue)
                      for m in meetings]

        for assignment in env['op.assignment'].sudo().search([
                ('faculty_id', '=', teacher.id), ('state', 'in', ('publish', 'finish')),
                ('submission_date', '>=', start), ('submission_date', '<=', end)]):
            items.append(_item(tz, 'assignment', assignment.id, assignment.name, assignment.submission_date,
                               assignment.submission_date, subject=assignment.subject_id.name or None,
                               section=section_label(assignment.batch_id) if assignment.batch_id else None))

        first, last = _local(tz, start).date(), _local(tz, end).date()
        if 'bxi.assessment.session' in env:
            for session in env['bxi.assessment.session'].sudo().search([
                    ('teacher_id', '=', teacher.id), ('state', '!=', 'cancelled'),
                    ('exam_date', '>=', first), ('exam_date', '<=', last)]):
                begin = _float_time(session.exam_date, session.exam_time, tz)
                items.append(_item(tz, 'assessment', session.id, session.exam_id.name, begin,
                                   begin + timedelta(minutes=session.exam_id.duration or 60),
                                   subject=session.exam_id.subject_id.name or None,
                                   class_name=session.class_id.name or None))
        if 'lab.session' in env:
            for lab in env['lab.session'].sudo().search([
                    ('faculty_id', '=', teacher.id), ('state', 'not in', ('draft', 'cancelled')),
                    ('date', '>=', first), ('date', '<=', last)], order='date, start_time'):
                subject = lab.subject_id.name
                items.append(_item(
                    tz, 'lab', lab.id, '%s lab' % subject if subject else (lab.experiment_id.name or lab.name),
                    _float_time(lab.date, lab.start_time, tz), _float_time(lab.date, lab.end_time, tz),
                    subject=subject or None, room=lab.room_id.name or None,
                    section=section_label(lab.batch_id) if lab.batch_id else None))

        event_domain = Domain('target_audience', 'in', list(TEACHER_EVENT_AUDIENCES))
        if sections:
            event_domain |= Domain.AND([
                Domain('target_audience', '=', 'specific_class'),
                Domain('course_ids', '=', False) | Domain('course_ids', 'in', courses.ids),
                Domain('batch_ids', '=', False) | Domain('batch_ids', 'in', sections.ids),
            ])
        events = env['event.event'].sudo().search(Domain.AND([
            event_domain, Domain('date_begin', '<=', end), Domain('date_end', '>=', start)]))
        items += [_item(tz, 'event', e.id, e.name, e.date_begin, e.date_end, category=e.event_category)
                  for e in events]

        if periods:
            for session in env['op.session'].sudo().search([
                    ('faculty_id', '=', teacher.id), ('state', '!=', 'cancel'),
                    ('start_datetime', '<=', end), ('end_datetime', '>=', start)], order='start_datetime'):
                items.append(_item(tz, 'period', session.id, _period_title(session), session.start_datetime,
                                   session.end_datetime, subject=session.subject_id.name or None,
                                   section=section_label(session.batch_id) if session.batch_id else None,
                                   room=session.classroom_id.name or None))

        items += self._bxi_teacher_more_items(teacher, sections, tz, start, end)
        items.sort(key=lambda item: (item['start'] or '', item['type'], item['id']))
        return items

    def _banner(self, env):
        """The latest important announcement the caller is meant to see,
        from the last two weeks."""
        if 'bxi.announcement' not in env:
            return None
        announcement = env['bxi.announcement'].sudo().search(Domain.AND([
            Domain('state', '=', 'published'), Domain('priority', 'in', list(BANNER_PRIORITIES)),
            Domain('published_date', '>=', fields.Datetime.now() - timedelta(days=BANNER_DAYS)),
            audience_domain(env, AUDIENCES_BY_ROLE),
        ]), order='published_date desc, id desc', limit=1)
        if not announcement:
            return None
        return {
            'id': announcement.id, 'title': announcement.title, 'body': announcement.body,
            'priority': announcement.priority, 'category': announcement.category,
            'published_date': date_str(announcement.published_date), 'author': _author(announcement),
        }

    def _work_areas(self, env, teacher, sections, tz, today):
        """Short to-dos: periods left unmarked this past week, hand-ins to
        review, homework due today, the next exam of their sections and
        today's periods."""
        areas = []
        now = fields.Datetime.now()
        Session = env['op.session'].sudo()
        past = Session.search([('faculty_id', '=', teacher.id), ('state', '!=', 'cancel'),
                               ('session_date', '>=', today - timedelta(days=UNMARKED_DAYS)),
                               ('session_date', '<=', today), ('end_datetime', '<=', now)])
        if past:
            marked = {session.id for (session,) in env['hr.attendance'].sudo()._read_group(
                [('session_id', 'in', past.ids), ('status', '!=', False)], ['session_id'])}
            unmarked = len(past.filtered(lambda s: s.id not in marked))
            if unmarked:
                areas.append({'key': 'unmarked_periods', 'count': unmarked, 'action': 'attendance',
                              'text': '%s period%s not marked in the last %s days'
                                      % (unmarked, '' if unmarked == 1 else 's', UNMARKED_DAYS)})
        reviews = env['op.assignment.sub.line'].sudo().search_count([
            ('assignment_id.faculty_id', '=', teacher.id), ('state', '=', 'submit')])
        if reviews:
            areas.append({'key': 'to_review', 'count': reviews, 'action': 'review',
                          'text': '%s hand-in%s to review' % (reviews, '' if reviews == 1 else 's')})
        day_start, day_end = _local_bounds(tz, today, today)
        due = env['op.assignment'].sudo().search_count([
            ('faculty_id', '=', teacher.id), ('state', '=', 'publish'),
            ('submission_date', '>=', day_start), ('submission_date', '<=', day_end)])
        if due:
            areas.append({'key': 'due_today', 'count': due, 'action': 'homework',
                          'text': '%s homework due today' % due})
        if sections:
            soon_end = _local_bounds(tz, today, today + timedelta(days=EXAM_SOON_DAYS))[1]
            exam = env['op.exam'].sudo().search(_section_exams_domain(sections, now, soon_end) +
                                                [('start_time', '>=', now)], order='start_time', limit=1)
            if exam:
                days = (_local(tz, exam.start_time).date() - today).days
                batch = exam.session_id.batch_id
                where = section_label(batch) if batch else exam.session_id.course_id.name
                areas.append({'key': 'exam_soon', 'count': days, 'action': 'exam', 'exam_id': exam.id,
                              'text': '%s exam for %s %s' % (exam.subject_id.name or exam.name, where,
                                                             _in_days(days))})
        periods = Session.search_count([('faculty_id', '=', teacher.id), ('session_date', '=', today),
                                        ('state', '!=', 'cancel')])
        if periods:
            areas.append({'key': 'periods_today', 'count': periods, 'action': 'timetable',
                          'text': '%s period%s today' % (periods, '' if periods == 1 else 's')})
        return areas

    @http.route('/api/v1/teacher/calendar', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def teacher_calendar(self, date_from=None, date_to=None, month=None, include_periods=None, **kwargs):
        """The teacher's Smart Calendar, sorted by start: holiday, exam (of
        their sections), assignment (homework they set, on its due date),
        assessment (their online tests), lab, ptm, event, orientation and -
        with ?include_periods=1 - period. The range is ?month=YYYY-MM (the
        whole Sunday-Saturday weeks of the month grid) or date_from..date_to
        (default the next 90 days). Also `today` (Today's Events), `banner`
        (the latest high/urgent announcement of the last 14 days) and
        `work_areas`. Coordinators and the office pass ?teacher_id."""
        env = request.env
        teacher, _staff, error = teacher_scope(env, kwargs)
        if error:
            return error
        tz = _school_tz(env(su=True))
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
        periods = include_periods in TRUE
        sections = teacher_sections(env, teacher)
        today = _local_today(tz)
        day_start, day_end = _local_bounds(tz, today, today)
        data = {
            'teacher_id': teacher.id, 'timezone': tz.zone,
            'date_from': date_str(_local(tz, start).date()), 'date_to': date_str(_local(tz, end).date()),
            'today': date_str(today),
            'items': self._teacher_items(env, teacher, sections, tz, start, end, periods),
            'today_items': self._teacher_items(env, teacher, sections, tz, day_start, day_end, periods),
            'banner': self._banner(env),
            'work_areas': self._work_areas(env, teacher, sections, tz, today),
        }
        if grid:
            data.update(grid)
        return api_response(data)

    @http.route('/api/v1/teacher/timetable/export', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def export_timetable(self, format=None, date_from=None, date_to=None, **kwargs):  # noqa: A002 - query name
        """Export Schedule: the teacher's periods date_from..date_to (default
        this week, Monday to Sunday; 92 days at most) as a PDF (?format=pdf,
        default) or a calendar file (?format=ics) with the holidays as
        all-day entries. Coordinators and the office pass ?teacher_id."""
        env = request.env
        teacher, _staff, error = teacher_scope(env, kwargs)
        if error:
            return error
        kind = format or 'pdf'
        if kind not in ('pdf', 'ics'):
            return api_error('format must be pdf or ics.', status=400, code='invalid_format')
        tz = _school_tz(env(su=True))
        today = _local_today(tz)
        try:
            first = fields.Date.to_date(date_from) if date_from else today - timedelta(days=today.weekday())
            last = fields.Date.to_date(date_to) if date_to else first + timedelta(days=6)
        except ValueError:
            return api_error('date_from/date_to must be YYYY-MM-DD.', status=400, code='invalid_date')
        if last < first or (last - first).days >= MAX_EXPORT_DAYS:
            return api_error('date_to must be on or after date_from, %s days at most.' % MAX_EXPORT_DAYS,
                             status=400, code='invalid_date')
        sessions = env['op.session'].sudo().search([
            ('faculty_id', '=', teacher.id), ('session_date', '>=', first), ('session_date', '<=', last),
            ('state', '!=', 'cancel')], order='start_datetime')
        holidays = holiday_days(env, tz, first, last, teacher_sections(env, teacher).course_id)
        name = 'Timetable - %s - %s to %s' % (teacher.name, first, last)
        if kind == 'ics':
            return api_file_response(self._ics(teacher, sessions, holidays).encode(), name + '.ics',
                                     'text/calendar; charset=utf-8')
        report = self._report(teacher, sessions, holidays, tz, first, last)
        pdf, _type = env['ir.actions.report'].sudo()._render_qweb_pdf(
            'bxi_teacher_workspace.action_report_teacher_timetable', teacher.ids, data={'report': report})
        return api_file_response(pdf, name + '.pdf')

    @staticmethod
    def _report(teacher, sessions, holidays, tz, first, last):
        by_day = {}
        for session in sessions:
            by_day.setdefault(session.session_date, []).append(session)
        days, day = [], first
        while day <= last:
            days.append({
                'date': date_str(day), 'weekday': day.strftime('%A'), 'holiday': holidays.get(day),
                'periods': [{
                    'time': '%s - %s' % (_local(tz, s.start_datetime).strftime('%H:%M'),
                                         _local(tz, s.end_datetime).strftime('%H:%M')),
                    'subject': s.subject_id.name or '', 'section': section_label(s.batch_id) if s.batch_id else '',
                    'room': s.classroom_id.name or '',
                } for s in by_day.get(day, [])],
            })
            day += timedelta(days=1)
        return {'teacher': teacher.name, 'date_from': date_str(first), 'date_to': date_str(last),
                'generated_on': date_str(_local_today(tz)), 'days': days}

    @staticmethod
    def _ics(teacher, sessions, holidays):
        stamp = _ics_stamp(fields.Datetime.now())
        lines = ['BEGIN:VCALENDAR', 'VERSION:2.0', 'PRODID:-//Orbix//Teacher Timetable//EN', 'CALSCALE:GREGORIAN',
                 'X-WR-CALNAME:%s' % _ics_text('Timetable - %s' % teacher.name)]
        for session in sessions:
            lines += ['BEGIN:VEVENT', 'UID:period-%s@orbix' % session.id, 'DTSTAMP:%s' % stamp,
                      'DTSTART:%s' % _ics_stamp(session.start_datetime),
                      'DTEND:%s' % _ics_stamp(session.end_datetime),
                      'SUMMARY:%s' % _ics_text(_period_title(session) or 'Period')]
            if session.classroom_id:
                lines.append('LOCATION:%s' % _ics_text(session.classroom_id.name))
            lines.append('END:VEVENT')
        for day, name in sorted(holidays.items()):
            lines += ['BEGIN:VEVENT', 'UID:holiday-%s@orbix' % day.strftime('%Y%m%d'), 'DTSTAMP:%s' % stamp,
                      'DTSTART;VALUE=DATE:%s' % day.strftime('%Y%m%d'),
                      'DTEND;VALUE=DATE:%s' % (day + timedelta(days=1)).strftime('%Y%m%d'),
                      'SUMMARY:%s' % _ics_text('Holiday: %s' % name), 'TRANSP:TRANSPARENT', 'END:VEVENT']
        lines.append('END:VCALENDAR')
        return '\r\n'.join(lines) + '\r\n'
