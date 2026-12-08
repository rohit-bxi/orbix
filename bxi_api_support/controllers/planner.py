# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""The teacher app's Academic Planner and Academic Calendar Integration
screens (bxi_academic_planner), and the administrator's home tiles.

A teacher sees their own sections and subjects - the timetable's periods,
or the Subject Mapping where the timetable has none. An academic
coordinator or manager, the back office and the system administrator see
every teacher, and can narrow to one with ?teacher_id.

Every /planner read takes the screen's filters: ?academic_year_id (default
the current year), ?term_id, or ?status=active|upcoming|completed (the
term that is running, the next one, or the last one finished), and
?section_id, ?subject_id, ?class_id."""
import base64
import csv
import io
import json
from collections import Counter, defaultdict
from datetime import timedelta

from odoo import fields, http
from odoo.http import request

from odoo.addons.bxi_api.controllers.auth import api_error, api_response, parse_int, require_auth

from ..models.res_users import COORDINATOR_GROUPS, PERMISSION_GROUPS
from .academic import _blank, _exam_schedule_dict, _screen_date
from .academic_admin import _holiday_dict, _ptm_detail
from .common import (
    atomic, date_str, get_own_faculty, is_true, json_body, parse_ids, parse_pagination, ref, resolve_record,
    resolve_records,
)
from .planner_fields import chapter_ref, event_extra

STAFF_GROUPS = COORDINATOR_GROUPS + ('openeducat_core.group_op_back_office_admin', 'base.group_system')
DAYS = ('monday', 'tuesday', 'wednesday', 'thursday', 'friday', 'saturday')
TERM_STATUSES = ('active', 'upcoming', 'completed')
KINDS = ('holiday', 'exam', 'event', 'ptm')
CALENDAR_MODELS = {'holiday': 'resource.calendar.leaves', 'exam': 'bxi.exam.schedule', 'event': 'event.event',
                   'ptm': 'bxi.ptm.meeting'}
PROGRESS_STATES = ('pending', 'in_progress', 'done')
WORKLOAD_LABELS = {'balanced': 'Balanced', 'heavy': 'Heavy', 'overloaded': 'Overloaded'}
# Chapter import columns: header (as in the template) -> key.
IMPORT_COLUMNS = {
    'code': 'code', 'chapter': 'name', 'name': 'name', 'class': 'class', 'subject': 'subject',
    'academic year': 'academic_year', 'planned start': 'planned_start', 'planned end': 'planned_end',
    'planned periods': 'planned_periods', 'sequence': 'sequence', 'description': 'description',
}


def _is_staff(user):
    return any(user.has_group(group) for group in STAFF_GROUPS)


def _forbidden(message='Only a teacher or an academic coordinator can open the planner.'):
    return api_error(message, status=403, code='forbidden')


def _today(env):
    return fields.Date.context_today(env.user)


def _term_status(term, today):
    if term.term_end_date < today:
        return 'completed'
    if term.term_start_date > today:
        return 'upcoming'
    return 'active'


def _span(start, end):
    if start and end:
        return '%s - %s' % (start.strftime('%d %b'), end.strftime('%d %b'))
    return None


# -- who and what the screen covers ---------------------------------------------------

def _teacher_pairs(env, teacher):
    """{(section id, subject id)} a teacher teaches: the timetable's
    periods, and the Subject Mapping for classes and subjects the timetable
    does not give them."""
    pairs = set()
    lines = env['bxi.timetable.line'].sudo().search([('teacher_id', '=', teacher.id), ('subject_id', '!=', False)])
    for line in lines:
        pairs.add((line.timetable_id.batch_id.id, line.subject_id.id))
    timetabled = {(line.timetable_id.course_id.id, line.subject_id.id) for line in lines}
    mappings = env['bxi.subject.mapping'].sudo().search([('teacher_id', '=', teacher.id)])
    untimetabled = mappings.filtered(lambda m: (m.class_id.id, m.subject_id.id) not in timetabled)
    if untimetabled:
        batches = env['op.batch'].sudo().search([('course_id', 'in', untimetabled.class_id.ids)])
        for mapping in untimetabled:
            for batch in batches.filtered(lambda b, m=mapping: b.course_id == m.class_id):
                pairs.add((batch.id, mapping.subject_id.id))
    for row in env['bxi.syllabus.progress'].sudo().search([('teacher_id', '=', teacher.id)]):
        pairs.add((row.batch_id.id, row.subject_id.id))
    return pairs


def _scope(env, kwargs, need_pair=False):
    """(scope, error): the caller's view of the planner from the query.

    scope: staff, teacher (op.faculty, empty for all), year, term, status,
    date_from / date_to (the term's or the year's), pairs ({(section id,
    subject id)}, or None for every one), and section / subject / course
    filters."""
    user = env.user
    staff = _is_staff(user)
    own = get_own_faculty(env)
    teacher = env['op.faculty']
    if kwargs.get('teacher_id'):
        teacher, error = resolve_record(env, 'op.faculty', kwargs['teacher_id'], 'teacher_id')
        if error:
            return None, error
        if not staff and teacher != own:
            return None, _forbidden('A teacher sees only their own planner.')
    elif not staff:
        if not own:
            return None, _forbidden()
        teacher = own
    filters = {}
    for key, model in (('section_id', 'op.batch'), ('subject_id', 'op.subject'), ('class_id', 'op.course')):
        value = kwargs.get(key) or (kwargs.get('batch_id') if key == 'section_id' else None)
        record, error = resolve_record(env, model, value, key)
        if error:
            return None, error
        filters[key] = record
    today = _today(env)
    Year = env['op.academic.year'].sudo()
    Term = env['op.academic.term'].sudo()
    year, error = resolve_record(env, 'op.academic.year', kwargs.get('academic_year_id'), 'academic_year_id')
    if error:
        return None, error
    term, error = resolve_record(env, 'op.academic.term', kwargs.get('term_id'), 'term_id')
    if error:
        return None, error
    status = kwargs.get('status') or None
    if status and status not in TERM_STATUSES:
        return None, api_error('status must be one of %s.' % ', '.join(TERM_STATUSES), status=400,
                               code='invalid_status')
    if term and not year:
        year = term.academic_year_id
    if not year:
        year = Year.search([('start_date', '<=', today), ('end_date', '>=', today)], limit=1) \
            or Year.search([], order='start_date desc', limit=1)
    if term and year and term.academic_year_id and term.academic_year_id != year:
        return None, api_error('%s is not a term of %s.' % (term.name, year.name), status=400,
                               code='term_not_in_year')
    terms = Term.search([('academic_year_id', '=', year.id)], order='term_start_date') if year else Term
    if not term and status:
        matching = terms.filtered(lambda t: _term_status(t, today) == status)
        if status == 'completed':
            matching = matching.sorted('term_end_date', reverse=True)
        # The narrowest term: a quarter wins over the half-year it sits in.
        term = matching.sorted(lambda t: (t.term_end_date - t.term_start_date).days)[:1] if status == 'active' \
            else matching[:1]
    if term:
        date_from, date_to = term.term_start_date, term.term_end_date
    elif year:
        date_from, date_to = year.start_date, year.end_date
    else:
        date_from = date_to = None
    pairs = _teacher_pairs(env, teacher) if teacher else None
    if pairs is not None:
        section, subject, course = filters['section_id'], filters['subject_id'], filters['class_id']
        batches = env['op.batch'].sudo().browse([b for b, _s in pairs])
        pairs = {(b, s) for b, s in pairs
                 if (not section or b == section.id) and (not subject or s == subject.id)
                 and (not course or batches.browse(b).course_id == course)}
        if need_pair and (section and subject) and (section.id, subject.id) not in pairs:
            return None, _forbidden('%s does not teach %s to %s.' % (teacher.name, subject.name, section.display_name))
    return {
        'staff': staff, 'teacher': teacher, 'own': own, 'year': year, 'term': term, 'status': status,
        'terms': terms, 'today': today, 'date_from': date_from, 'date_to': date_to, 'pairs': pairs,
        'section': filters['section_id'], 'subject': filters['subject_id'], 'course': filters['class_id'],
    }, None


def _filters_block(scope):
    today = scope['today']
    return {
        'academic_year': ref(scope['year']),
        'term': ref(scope['term']),
        'status': scope['status'] or (_term_status(scope['term'], today) if scope['term'] else None),
        'date_from': date_str(scope['date_from']),
        'date_to': date_str(scope['date_to']),
        'teacher': ref(scope['teacher']),
        'section': ref(scope['section']),
        'subject': ref(scope['subject']),
        'class': ref(scope['course']),
        'terms': [{'id': t.id, 'name': t.name, 'start_date': date_str(t.term_start_date),
                   'end_date': date_str(t.term_end_date), 'status': _term_status(t, today)}
                  for t in scope['terms']],
        # The administrator's teacher picker (?teacher_id); a teacher sees only their own.
        'teachers': [ref(t) for t in request.env['op.faculty'].sudo().search([], order='name')]
        if scope['staff'] else [],
    }


def _ensure_rows(env, scope):
    """Progress rows for the teacher's sections that a chapter does not have
    yet (a section opened after its chapters were written)."""
    pairs, year = scope['pairs'], scope['year']
    if not pairs or not year:
        return
    batches = env['op.batch'].sudo().browse({b for b, _s in pairs})
    chapters = env['bxi.syllabus.chapter'].sudo().search([
        ('academic_year_id', '=', year.id), ('class_id', 'in', batches.course_id.ids),
        ('subject_id', 'in', list({s for _b, s in pairs}))])
    groups = set()
    for chapter in chapters:
        wanted = batches.filtered(lambda b, c=chapter: b.course_id == c.class_id
                                  and (b.id, c.subject_id.id) in pairs)
        missing = wanted - chapter.progress_ids.batch_id
        if missing:
            chapter._ensure_progress(missing)
            groups |= {(b.id, chapter.subject_id.id, year.id) for b in missing}
    if groups:
        env['bxi.academic.planner'].sudo()._replan_groups(groups)


def _rows(env, scope, in_window=True):
    """The progress rows in scope, in chapter order."""
    if not scope['year']:
        return env['bxi.syllabus.progress'].sudo()
    _ensure_rows(env, scope)
    domain = [('academic_year_id', '=', scope['year'].id), ('chapter_id.active', '=', True)]
    pairs = scope['pairs']
    if pairs is not None:
        if not pairs:
            return env['bxi.syllabus.progress'].sudo()
        domain += [('batch_id', 'in', list({b for b, _s in pairs})), ('subject_id', 'in', list({s for _b, s in pairs}))]
    for key, field in (('section', 'batch_id'), ('subject', 'subject_id'), ('course', 'class_id')):
        if scope[key]:
            domain.append((field, '=', scope[key].id))
    rows = env['bxi.syllabus.progress'].sudo().search(domain)
    if pairs is not None:
        rows = rows.filtered(lambda r: (r.batch_id.id, r.subject_id.id) in pairs)
    if in_window and scope['term']:
        first, last = scope['date_from'], scope['date_to']
        rows = rows.filtered(lambda r: not (r.start_date and r.end_date) or (r.start_date <= last and r.end_date >= first))
    return rows.sorted(lambda r: (r.batch_id.display_name or '', r.subject_id.name or '', r.chapter_id.sequence,
                                  r.chapter_id.id))


def _plans(env, scope):
    """Lesson plans in scope: the teacher's (or everyone's), on a day in the
    term or year, for a section and subject in scope."""
    domain = []
    if scope['teacher']:
        domain.append(('teacher_id', '=', scope['teacher'].id))
    if scope['date_from']:
        domain += [('plan_date', '>=', scope['date_from']), ('plan_date', '<=', scope['date_to'])]
    for key, field in (('subject', 'subject_id'), ('course', 'class_id')):
        if scope[key]:
            domain.append((field, '=', scope[key].id))
    if scope['section']:
        domain += ['|', ('batch_id', '=', scope['section'].id),
                   '&', ('batch_id', '=', False), ('class_id', '=', scope['section'].course_id.id)]
    return env['bxi.lesson.plan'].sudo().search(domain)


def _can_teach(scope, batch, subject):
    """Whether the caller may mark this section's subject: staff, or its
    teacher (scope's pairs are the caller's own when they are not staff)."""
    if scope['staff']:
        return True
    pairs = scope.get('pairs')
    if pairs is None:
        pairs = _teacher_pairs(request.env, scope['own']) if scope['own'] else set()
    return (batch.id, subject.id) in pairs


# -- the screen's blocks ---------------------------------------------------------------

def _row_dict(row, scope, plan_counts=None, reviews=None):
    chapter = row.chapter_id
    status = row.status
    can_edit = _can_teach(scope, row.batch_id, row.subject_id)
    actions = ['view']
    if can_edit and status != 'done':
        actions += ['edit', 'mark_done']
    if (can_edit and status in ('in_progress', 'delayed')) or \
            (scope['staff'] and (status == 'done' or (reviews or {}).get(chapter.id))):
        actions.append('review')
    primary = 'view' if status == 'done' else ('review' if status in ('in_progress', 'delayed') else 'edit')
    counts = (plan_counts or {}).get((chapter.id, row.batch_id.id), (0, 0))
    return {
        'id': row.id,
        'chapter': chapter_ref(chapter),
        'chapter_id': chapter.id,
        'sequence': chapter.sequence,
        'section': ref(row.batch_id),
        'subject': ref(row.subject_id),
        'class': ref(row.class_id),
        'teacher': ref(row.teacher_id),
        'planned_start': date_str(chapter.planned_start),
        'planned_end': date_str(chapter.planned_end),
        'start_date': date_str(row.start_date),
        'end_date': date_str(row.end_date),
        'timeline': _span(row.start_date, row.end_date),
        'planned_periods': chapter.planned_periods,
        'state': row.state,
        'status': status,
        'started_on': date_str(row.started_on),
        'completed_on': date_str(row.completed_on),
        'days_late': (scope['today'] - row.end_date).days if status == 'delayed' else 0,
        'auto_rescheduled': row.auto_rescheduled,
        'shift_days': row.shift_days,
        'adjust_note': row.adjust_note or None,
        'lesson_plans': {'planned': counts[0], 'taught': counts[1]},
        'action': primary if primary in actions else 'view',
        'actions': actions,
    }


def _plan_counts(plans):
    counts = defaultdict(lambda: [0, 0])
    for plan in plans.filtered(lambda p: p.chapter_id and p.batch_id):
        key = (plan.chapter_id.id, plan.batch_id.id)
        counts[key][0] += 1
        counts[key][1] += int(plan.taught)
    return {key: tuple(value) for key, value in counts.items()}


def _percent(part, whole):
    return round(100.0 * part / whole, 1) if whole else 0.0


def _progress_block(rows, scope):
    by_subject = defaultdict(lambda: [0, 0])
    by_section = defaultdict(lambda: [0, 0])
    for row in rows:
        done = int(row.state == 'done')
        by_subject[row.subject_id][0] += done
        by_subject[row.subject_id][1] += 1
        by_section[row.batch_id][0] += done
        by_section[row.batch_id][1] += 1
    delayed = rows.filtered(lambda r: r.status == 'delayed')
    alerts = []
    per_subject = Counter(delayed.mapped('subject_id.name'))
    for subject, count in sorted(per_subject.items()):
        alerts.append('%s chapter%s delayed in %s' % (count, '' if count == 1 else 's', subject))
    moved = rows.filtered(lambda r: r.auto_rescheduled and r.state != 'done')
    if moved:
        alerts.append('%s chapter%s rescheduled by the calendar' % (len(moved), '' if len(moved) == 1 else 's'))
    done = len(rows.filtered(lambda r: r.state == 'done'))
    return {
        'syllabus_completion': _percent(done, len(rows)),
        'chapters': {'total': len(rows), 'done': done,
                     'in_progress': len(rows.filtered(lambda r: r.status == 'in_progress')),
                     'pending': len(rows.filtered(lambda r: r.status == 'pending')), 'delayed': len(delayed)},
        'by_subject': [{'subject': ref(subject), 'done': d, 'total': t, 'percent': _percent(d, t)}
                       for subject, (d, t) in sorted(by_subject.items(), key=lambda i: i[0].name or '')],
        'by_section': [{'section': ref(batch), 'done': d, 'total': t, 'percent': _percent(d, t)}
                       for batch, (d, t) in sorted(by_section.items(), key=lambda i: i[0].display_name or '')],
        'delayed': len(delayed),
        'delayed_chapters': [{
            'progress_id': row.id, 'chapter': chapter_ref(row.chapter_id), 'section': ref(row.batch_id),
            'subject': ref(row.subject_id), 'end_date': date_str(row.end_date),
            'days_late': (scope['today'] - row.end_date).days, 'reason': row.adjust_note or None,
        } for row in delayed],
        'alerts': alerts,
    }


def _workload(env, teacher, today, blocks=None):
    """One teacher's week: periods per weekday, against their limit, with
    what clashes (an unavailable day, a double-booked slot, the limit, and
    this week's periods the calendar takes)."""
    lines = env['bxi.timetable.line'].sudo().search([('teacher_id', '=', teacher.id)])
    by_day = {day: 0 for day in DAYS}
    for line in lines:
        by_day[line.day] = by_day.get(line.day, 0) + 1
    total = len(lines)
    limit = teacher.max_weekly_periods or 0
    ratio = total / limit if limit else 0
    status = 'overloaded' if ratio > 1 else ('heavy' if ratio >= 0.9 else 'balanced')
    conflicts = []
    if limit and total > limit:
        conflicts.append({'type': 'over_limit', 'message': '%s periods a week, above the limit of %s.' % (total, limit)})
    for day in DAYS:
        if by_day[day] and not teacher.is_available_on(day):
            conflicts.append({'type': 'unavailable_day', 'day': day,
                              'message': '%s periods on %s, a day marked unavailable.' % (by_day[day], day.title())})
    slots = Counter((line.day, line.timing_id.id) for line in lines)
    for (day, timing_id), count in slots.items():
        if count > 1:
            timing = env['op.timing'].sudo().browse(timing_id)
            conflicts.append({'type': 'double_booked', 'day': day, 'period': timing.display_label or timing.name,
                              'message': '%s classes at the same time on %s.' % (count, day.title())})
    monday = today - timedelta(days=today.weekday())
    week = [monday + timedelta(days=n) for n in range(6)]
    Planner = env['bxi.academic.planner'].sudo()
    if blocks is None:
        blocks = Planner._blocks(week[0], week[-1])
    this_week = []
    for day in week:
        day_lines = lines.filtered(lambda l, d=DAYS[day.weekday()]: l.day == d)
        lost = []
        for line in day_lines:
            batch = line.timetable_id.batch_id
            labels = Planner._lost_days(blocks, batch.course_id, batch).get(day)
            if labels:
                lost.append({'section': ref(batch), 'subject': ref(line.subject_id),
                             'period': line.timing_id.display_label or line.timing_id.name, 'reasons': labels})
        if lost and day >= today:
            conflicts.append({'type': 'calendar', 'date': date_str(day),
                              'message': '%s period%s on %s fall on %s.' % (
                                  len(lost), '' if len(lost) == 1 else 's', day.strftime('%a %d %b'),
                                  ', '.join(sorted({r for item in lost for r in item['reasons']})))})
        this_week.append({'date': date_str(day), 'day': DAYS[day.weekday()], 'periods': len(day_lines),
                          'periods_lost': len(lost), 'lost': lost})
    periods_per_day = env['op.timing'].sudo().search_count([('is_break', '=', False)])
    return {
        'teacher': ref(teacher),
        'periods_per_day': periods_per_day,
        'by_day': by_day,
        'total': total,
        'max_weekly_periods': limit,
        'busiest_day': max(DAYS, key=lambda d: by_day[d]) if total else None,
        'status': status,
        'status_label': WORKLOAD_LABELS[status],
        'conflicts': conflicts,
        'this_week': this_week,
    }


def _readiness(env, chapters, batches, when):
    """(percent done, on track, alert) for tests covering `chapters` in
    `batches` on `when`."""
    if not chapters or not batches:
        return None, None, 'No chapters linked' if not chapters else None
    rows = env['bxi.syllabus.progress'].sudo().search([('chapter_id', 'in', chapters.ids),
                                                       ('batch_id', 'in', batches.ids)])
    rows = rows.filtered(lambda r: r.batch_id.course_id == r.chapter_id.class_id)
    total = len(rows) or 1
    done = rows.filtered(lambda r: r.state == 'done')
    late = rows.filtered(lambda r: r.state != 'done' and (r.status == 'delayed' or (r.end_date and when and r.end_date > when)))
    alert = None
    if late:
        first = late[:1]
        alert = '%s (%s) may not be finished by %s' % (first.chapter_id.display_name, first.batch_id.display_name,
                                                       when.strftime('%d %b') if when else 'the test')
    return _percent(len(done), total), not late, alert


def _assessments(env, scope):
    """Online tests (class tests) and exams in scope, with the chapters they
    cover and whether those will be taught in time."""
    today = scope['today']
    pairs = scope['pairs']
    Exam = env['bxi.exam'].sudo()
    domain = [('active', '=', True)]
    if scope['teacher']:
        domain.append(('teacher_id', '=', scope['teacher'].id))
    for key, field in (('subject', 'subject_id'), ('course', 'class_id')):
        if scope[key]:
            domain.append((field, '=', scope[key].id))
    if scope['section']:
        domain.append(('class_id', '=', scope['section'].course_id.id))
    tests = Exam.search(domain)
    sessions = env['bxi.assessment.session'].sudo().search([
        ('exam_id', 'in', tests.ids), ('state', '=', 'scheduled'), ('exam_date', '>=', today)], order='exam_date')
    section_ids = {b for b, _s in pairs} if pairs is not None else None
    items = []
    for session in sessions:
        exam = session.exam_id
        batches = env['op.batch'].sudo().search([('course_id', '=', session.class_id.id)])
        if section_ids is not None:
            batches = batches.filtered(lambda b: b.id in section_ids)
        if scope['section']:
            batches = batches & scope['section']
        percent, on_track, alert = _readiness(env, exam.chapter_ids, batches, session.exam_date)
        items.append({'kind': 'class_test', 'id': session.id, 'test_id': exam.id, 'name': exam.name,
                      'date': date_str(session.exam_date), 'class': ref(session.class_id),
                      'sections': [ref(b) for b in batches], 'subjects': [ref(exam.subject_id)],
                      'linked_chapters': [chapter_ref(c) for c in exam.chapter_ids],
                      'readiness': percent, 'on_track': on_track, 'alert': alert})
    exam_domain = [('state', 'not in', ('done', 'cancelled')), ('end_date', '>=', today)]
    if scope['subject']:
        exam_domain.append(('subject_ids', 'in', scope['subject'].ids))
    schedules = env['bxi.exam.schedule'].sudo().search(exam_domain, order='start_date')
    for schedule in schedules:
        batches = schedule.batch_ids
        if section_ids is not None:
            batches = batches.filtered(lambda b: b.id in section_ids)
        if scope['section']:
            batches = batches & scope['section']
        if scope['course']:
            batches = batches.filtered(lambda b: b.course_id == scope['course'])
        if not batches:
            continue
        subjects = schedule.subject_ids & scope['subject'] if scope['subject'] else schedule.subject_ids
        if pairs is not None:
            subjects = subjects.filtered(lambda s: any((b.id, s.id) in pairs for b in batches))
            if not subjects:
                continue
        chapters = schedule.chapter_ids.filtered(lambda c: c.subject_id in subjects)
        percent, on_track, alert = _readiness(env, chapters, batches, schedule.start_date)
        items.append({'kind': 'exam', 'id': schedule.id, 'name': schedule.name,
                      'date': date_str(schedule.start_date), 'end_date': date_str(schedule.end_date),
                      'sections': [ref(b) for b in batches], 'subjects': [ref(s) for s in subjects],
                      'linked_chapters': [chapter_ref(c) for c in chapters], 'teaching_allowed': schedule.teaching_allowed,
                      'readiness': percent, 'on_track': on_track, 'alert': alert})
    items.sort(key=lambda i: i['date'] or '')
    linked = {c['id'] for item in items for c in item['linked_chapters']}
    return {
        'class_tests': len(tests),
        'upcoming': len(items),
        'linked_chapters': len(linked) + len(set(tests.chapter_ids.ids) - linked),
        'on_track': len([i for i in items if i['on_track']]),
        'at_risk': len([i for i in items if i['on_track'] is False]),
        'without_chapters': len([i for i in items if not i['linked_chapters']]),
        'alerts': [i['alert'] for i in items if i['alert']],
        'items': items,
    }


def _lesson_block(env, scope, plans):
    Planner = env['bxi.academic.planner'].sudo()
    open_plans = plans.filtered(lambda p: not p.taught and p.state != 'rejected')
    conflicts = Planner._plan_conflicts(open_plans)
    teacher = scope['teacher']
    weekly = env['bxi.timetable.line'].sudo().search_count([('teacher_id', '=', teacher.id)]) if teacher else None
    return {
        'teacher': ref(teacher),
        'weekly_load': weekly,
        'planned': len(plans),
        'completed': len(plans.filtered('taught')),
        'not_taught': len(plans.filtered(lambda p: not p.taught)),
        'awaiting_review': len(plans.filtered(lambda p: p.state == 'pending')),
        'approved': len(plans.filtered(lambda p: p.state == 'approved')),
        'revise': len(plans.filtered(lambda p: p.state == 'rejected')),
        'without_chapter': len(plans.filtered(lambda p: not p.chapter_id)),
        'conflicts': len(conflicts),
        'conflict_items': [{
            'lesson_plan_id': plan.id, 'topic': plan.topic, 'plan_date': date_str(plan.plan_date),
            'section': ref(plan.batch_id), 'class': ref(plan.class_id), 'subject': ref(plan.subject_id),
            'reasons': conflicts[plan.id],
        } for plan in open_plans.filtered(lambda p: p.id in conflicts).sorted('plan_date')],
    }


def _scope_courses(env, scope):
    """op.course the calendar cards are for: the filter, the teacher's
    classes, or None for all."""
    if scope['section']:
        return scope['section'].course_id
    if scope['course']:
        return scope['course']
    if scope['pairs'] is not None:
        return env['op.batch'].sudo().browse({b for b, _s in scope['pairs']}).course_id
    return None


def _calendar_items(env, scope, kind=None, date_from=None, date_to=None):
    """The integration cards (holiday / exam / event / ptm) in the range
    that touch the classes in scope."""
    Planner = env['bxi.academic.planner'].sudo()
    first = date_from or scope['date_from'] or scope['today']
    last = date_to or scope['date_to'] or first + timedelta(days=90)
    start, end = Planner._utc_bounds(first, last)
    courses = _scope_courses(env, scope)
    kinds = [kind] if kind else list(KINDS)
    items = []
    if 'holiday' in kinds:
        leaves = env['resource.calendar.leaves'].sudo().search([
            ('resource_id', '=', False), ('company_id', 'in', [False, env.company.id]),
            ('date_from', '<=', end), ('date_to', '>=', start)], order='date_from')
        for leave in leaves:
            if courses is not None and leave.bxi_class_ids and not (leave.bxi_class_ids & courses):
                continue
            data = _holiday_dict(leave)
            items.append(dict(data, kind='holiday', date=data['start_date']))
    if 'exam' in kinds:
        schedules = env['bxi.exam.schedule'].sudo().search([
            ('start_date', '<=', last), ('end_date', '>=', first)], order='start_date')
        for schedule in schedules:
            if courses is not None and not (schedule.batch_ids.course_id & courses):
                continue
            data = _exam_schedule_dict(schedule)
            items.append(dict(data, kind='exam', date=data['start_date'],
                              status='locked' if schedule.bxi_locked else data['status']))
    if 'event' in kinds:
        events = env['event.event'].sudo().search([
            ('date_begin', '<=', end), ('date_end', '>=', start)], order='date_begin')
        for event in events:
            touched = event.course_ids | event.batch_ids.course_id
            if courses is not None and event.target_audience == 'specific_class' and touched \
                    and not (touched & courses):
                continue
            days = Planner._local_days(event.date_begin, event.date_end)
            cancelled = event.kanban_state == 'cancel'
            items.append(dict(
                event_extra(event), kind='event', id=event.id, name=event.name,
                date=date_str(days[0]) if days else None, start_date=date_str(days[0]) if days else None,
                end_date=date_str(days[-1]) if days else None,
                date_begin=date_str(event.date_begin), date_end=date_str(event.date_end),
                category=event.event_category, target_audience=event.target_audience,
                classes=[ref(c) for c in event.course_ids], sections=[ref(b) for b in event.batch_ids],
                status='cancelled' if cancelled else ('locked' if event.bxi_locked else (
                    'completed' if event.date_end < fields.Datetime.now() else 'upcoming'))))
    if 'ptm' in kinds:
        meetings = env['bxi.ptm.meeting'].sudo().search([
            ('start_datetime', '<=', end), ('end_datetime', '>=', start)], order='start_datetime')
        for meeting in meetings:
            if courses is not None and not (meeting.class_ids & courses):
                continue
            data = _ptm_detail(meeting)
            items.append(dict(data, kind='ptm'))
    items.sort(key=lambda i: (i.get('date') or '', i['kind']))
    return items


def _calendar_summary(env, scope):
    items = _calendar_items(env, scope)
    counts = Counter(item['kind'] for item in items)
    upcoming = [item for item in items if (item.get('end_date') or item.get('date') or '') >= date_str(scope['today'])]
    return {
        'auto_adjust_lessons': env.company.bxi_auto_adjust_lessons,
        'counts': {kind: counts.get(kind, 0) for kind in KINDS},
        'locked': len([item for item in items if item.get('locked')]),
        'next': upcoming[:5],
    }


# -- chapters -------------------------------------------------------------------------

def _chapter_dict(chapter, detail=False):
    data = {
        'id': chapter.id,
        'code': chapter.code or None,
        'name': chapter.name,
        'title': chapter.display_name,
        'sequence': chapter.sequence,
        'class': ref(chapter.class_id),
        'class_id': chapter.class_id.id,
        'subject': ref(chapter.subject_id),
        'subject_id': chapter.subject_id.id,
        'academic_year': ref(chapter.academic_year_id),
        'academic_year_id': chapter.academic_year_id.id,
        'curriculum': ref(chapter.curriculum_id),
        'planned_start': date_str(chapter.planned_start),
        'planned_end': date_str(chapter.planned_end),
        'planned_periods': chapter.planned_periods,
        'description': chapter.description or None,
        'active': chapter.active,
        'sections_done': chapter.sections_done,
        'sections': len(chapter.progress_ids),
    }
    if detail:
        data['progress'] = [{
            'id': row.id, 'section': ref(row.batch_id), 'teacher': ref(row.teacher_id), 'state': row.state,
            'status': row.status, 'start_date': date_str(row.start_date), 'end_date': date_str(row.end_date),
            'completed_on': date_str(row.completed_on), 'auto_rescheduled': row.auto_rescheduled,
            'adjust_note': row.adjust_note or None,
        } for row in chapter.progress_ids.sorted(lambda r: r.batch_id.display_name or '')]
        data['lesson_plans'] = [{
            'id': plan.id, 'topic': plan.topic, 'section': ref(plan.batch_id), 'plan_date': date_str(plan.plan_date),
            'taught': plan.taught, 'state': plan.state,
        } for plan in chapter.sudo().lesson_plan_ids.sorted('plan_date')]
    return data


def _chapter_vals(env, payload, chapter=None):
    """(vals, error) for a chapter create (every required key) or update."""
    vals = {}
    for key in ('name', 'code', 'description'):
        if key in payload:
            value = payload[key]
            if value is not None and not isinstance(value, str):
                return None, api_error('%s must be text.' % key, status=400, code='invalid_%s' % key)
            value = (value or '').strip()
            if key == 'name' and not value:
                return None, api_error('name is required.', status=400, code='missing_name')
            vals[key] = value or False
    for key, model, field in (('class_id', 'op.course', 'class_id'), ('subject_id', 'op.subject', 'subject_id'),
                              ('academic_year_id', 'op.academic.year', 'academic_year_id'),
                              ('curriculum_id', 'bxi.curriculum', 'curriculum_id')):
        if key in payload:
            record, error = resolve_record(env, model, payload[key], key)
            if error:
                return None, error
            if not record and key != 'curriculum_id':
                return None, api_error('%s is required.' % key, status=400, code='missing_%s' % key)
            vals[field] = record.id or False
    for key in ('planned_start', 'planned_end'):
        if key in payload:
            if _blank(payload[key]):
                vals[key] = False
                continue
            vals[key], error = _screen_date(payload, key)
            if error:
                return None, error
    for key in ('planned_periods', 'sequence'):
        if key in payload:
            value, error = parse_int(payload[key] or 0, key)
            if error:
                return None, error
            if value < 0:
                return None, api_error('%s cannot be negative.' % key, status=400, code='invalid_%s' % key)
            vals[key] = value
    if 'active' in payload:
        if not isinstance(payload['active'], bool):
            return None, api_error('active must be true or false.', status=400, code='invalid_active')
        vals['active'] = payload['active']
    if chapter is None:
        for key in ('name', 'class_id', 'subject_id'):
            if key not in vals:
                return None, api_error('%s is required.' % key, status=400, code='missing_%s' % key)
    start = vals.get('planned_start', chapter.planned_start if chapter else False)
    end = vals.get('planned_end', chapter.planned_end if chapter else False)
    if start and end and end < start:
        return None, api_error('planned_end cannot be before planned_start.', status=400, code='invalid_dates')
    return vals, None


def _import_rows(env, kwargs):
    """(rows as dicts, error) from a JSON "rows" list or an uploaded
    .xlsx / .csv "file" (multipart, or base64 in JSON "file")."""
    payload = json_body() or {} if request.httprequest.mimetype == 'application/json' else {}
    if isinstance(payload.get('rows'), list):
        return payload['rows'], None
    upload = request.httprequest.files.get('file')
    name, data = None, None
    if upload:
        name, data = upload.filename or '', upload.read()
    elif payload.get('file'):
        name = payload.get('filename') or 'chapters.xlsx'
        try:
            data = base64.b64decode(payload['file'])
        except (TypeError, ValueError):
            return None, api_error('file must be base64.', status=400, code='invalid_file')
    if not data:
        return None, api_error('Send "rows" or an .xlsx / .csv "file".', status=400, code='missing_file')
    try:
        if name.lower().endswith('.csv'):
            table = list(csv.reader(io.StringIO(data.decode('utf-8-sig'))))
        else:
            import openpyxl
            sheet = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True).active
            table = [list(row) for row in sheet.iter_rows(values_only=True)]
    except Exception:  # noqa: BLE001 - any unreadable upload is the caller's file, not a server fault
        return None, api_error('This file could not be read: send an .xlsx or .csv file.', status=400,
                               code='invalid_file')
    if not table:
        return None, api_error('The file is empty.', status=400, code='invalid_file')
    headers = [IMPORT_COLUMNS.get(str(h or '').strip().lower()) for h in table[0]]
    rows = []
    for line in table[1:]:
        if not any(cell not in (None, '') for cell in line):
            continue
        rows.append({key: cell for key, cell in zip(headers, line) if key})
    return rows, None


def _find(env, model, value, field='name'):
    """A record by id or by name (ignoring case)."""
    if value in (None, ''):
        return env[model]
    if isinstance(value, int) or (isinstance(value, str) and value.strip().isdigit()):
        return env[model].sudo().browse(int(value)).exists()
    text = str(value).strip()
    found = env[model].sudo().search([(field, '=ilike', text)], limit=2)
    if len(found) != 1 and 'code' in env[model]._fields:
        found = env[model].sudo().search([('code', '=ilike', text)], limit=2)
    return found if len(found) == 1 else env[model]


# -- the controller ---------------------------------------------------------------------

class BxiApiSupportPlannerController(http.Controller):

    # Academic Planner reads ---------------------------------------------------------

    @http.route('/api/v1/planner/overview', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def overview(self, **kwargs):
        """Every card of the Academic Planner screen in one call: filters,
        lesson plan monitoring, assessment planning, progress & alerts,
        timetable & workload (one teacher) and the calendar summary."""
        env = request.env
        scope, error = _scope(env, kwargs)
        if error:
            return error
        rows = _rows(env, scope)
        plans = _plans(env, scope)
        teacher = scope['teacher']
        return api_response({
            'filters': _filters_block(scope),
            'lesson_plans': _lesson_block(env, scope, plans),
            'assessments': _assessments(env, scope),
            'progress': _progress_block(rows, scope),
            'workload': _workload(env, teacher, scope['today']) if teacher else None,
            'calendar': _calendar_summary(env, scope),
            'classes': self._classes(env, scope, rows),
        })

    def _classes(self, env, scope, rows):
        pairs = scope['pairs']
        if pairs is None:
            pairs = {(r.batch_id.id, r.subject_id.id) for r in rows}
        by_pair = defaultdict(lambda: [0, 0])
        for row in rows:
            by_pair[(row.batch_id.id, row.subject_id.id)][0] += int(row.state == 'done')
            by_pair[(row.batch_id.id, row.subject_id.id)][1] += 1
        sections = defaultdict(list)
        for batch_id, subject_id in pairs:
            sections[batch_id].append(subject_id)
        Batch, Subject = env['op.batch'].sudo(), env['op.subject'].sudo()
        result = []
        for batch in Batch.browse(list(sections)).sorted(lambda b: b.display_name or ''):
            subjects = Subject.browse(sections[batch.id]).sorted('name')
            result.append({
                'section': ref(batch), 'class': ref(batch.course_id),
                'subjects': [{
                    'subject': ref(subject),
                    'chapters': by_pair[(batch.id, subject.id)][1],
                    'done': by_pair[(batch.id, subject.id)][0],
                    'percent': _percent(*by_pair[(batch.id, subject.id)]),
                } for subject in subjects],
            })
        return result

    @http.route('/api/v1/planner/classes', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def classes(self, **kwargs):
        """The Classes & Subject list: each section with the subjects taught
        there, and how many of each subject's chapters are done."""
        env = request.env
        scope, error = _scope(env, kwargs)
        if error:
            return error
        return api_response({'filters': _filters_block(scope), 'classes': self._classes(env, scope, _rows(env, scope))})

    @http.route('/api/v1/planner/timeline', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def timeline(self, **kwargs):
        """Curriculum & Lesson Timeline for one section and subject
        (?section_id & ?subject_id): each chapter with its dates, status
        (done / in_progress / pending / delayed), what moved it, and the
        action the row offers (view / review / edit); plus the lesson plans
        planned and taught."""
        env = request.env
        if not (kwargs.get('section_id') or kwargs.get('batch_id')) or not kwargs.get('subject_id'):
            return api_error('section_id and subject_id are required.', status=400, code='missing_section_id')
        scope, error = _scope(env, kwargs, need_pair=True)
        if error:
            return error
        rows = _rows(env, scope)
        plans = _plans(env, scope)
        reviews = Counter(plans.filtered(lambda p: p.state == 'pending' and p.chapter_id).chapter_id.ids)
        counts = _plan_counts(plans)
        return api_response({
            'filters': _filters_block(scope),
            'section': ref(scope['section']),
            'class': ref(scope['section'].course_id),
            'subject': ref(scope['subject']),
            'lesson_plans': {'planned': len(plans), 'completed': len(plans.filtered('taught'))},
            'progress': _percent(len(rows.filtered(lambda r: r.state == 'done')), len(rows)),
            'auto_adjust_lessons': env.company.bxi_auto_adjust_lessons,
            'chapters': [_row_dict(row, scope, counts, reviews) for row in rows],
        })

    @http.route('/api/v1/planner/progress', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def progress(self, **kwargs):
        """Progress & Alert: syllabus completion overall, per subject and per
        section, and the delayed chapters."""
        env = request.env
        scope, error = _scope(env, kwargs)
        if error:
            return error
        return api_response(dict(_progress_block(_rows(env, scope), scope), filters=_filters_block(scope)))

    @http.route('/api/v1/planner/workload', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def workload(self, **kwargs):
        """Timetable & workload: one teacher's periods per weekday, against
        their weekly limit, with conflicts and this week's periods the
        calendar takes. A coordinator without ?teacher_id gets every
        teacher's summary."""
        env = request.env
        scope, error = _scope(env, kwargs)
        if error:
            return error
        if scope['teacher']:
            return api_response(_workload(env, scope['teacher'], scope['today']))
        limit, offset, error = parse_pagination(kwargs)
        if error:
            return error
        Faculty = env['op.faculty'].sudo()
        teachers = Faculty.search([], order='name', limit=limit, offset=offset)
        monday = scope['today'] - timedelta(days=scope['today'].weekday())
        blocks = env['bxi.academic.planner'].sudo()._blocks(monday, monday + timedelta(days=5))
        rows = []
        for teacher in teachers:
            data = _workload(env, teacher, scope['today'], blocks)
            rows.append({key: data[key] for key in ('teacher', 'by_day', 'total', 'max_weekly_periods', 'status',
                                                    'status_label')} | {'conflicts': len(data['conflicts'])})
        return api_response({'teachers': rows}, meta={'total': Faculty.search_count([]), 'limit': limit,
                                                      'offset': offset})

    @http.route('/api/v1/planner/assessments', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def assessments(self, **kwargs):
        """Assessment Planning: class tests and upcoming tests and exams with
        their linked chapters, readiness (share of those chapters done in
        the sections sitting it), on track / at risk, and alerts."""
        env = request.env
        scope, error = _scope(env, kwargs)
        if error:
            return error
        return api_response(dict(_assessments(env, scope), filters=_filters_block(scope)))

    @http.route('/api/v1/planner/calendar', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def calendar(self, kind=None, date_from=None, date_to=None, **kwargs):
        """Academic Calendar Integration cards: ?kind=holiday|exam|event|ptm
        (all when left out), in ?date_from..date_to or the term / year, for
        the classes in scope; each with how it affects lessons and its
        status."""
        env = request.env
        if kind and kind not in KINDS:
            return api_error('kind must be one of %s.' % ', '.join(KINDS), status=400, code='invalid_kind')
        scope, error = _scope(env, kwargs)
        if error:
            return error
        bounds = {}
        for key, value in (('date_from', date_from), ('date_to', date_to)):
            if value:
                bounds[key], error = _screen_date({key: value}, key)
                if error:
                    return error
        items = _calendar_items(env, scope, kind, bounds.get('date_from'), bounds.get('date_to'))
        return api_response({'auto_adjust_lessons': env.company.bxi_auto_adjust_lessons,
                             'can_lock': scope['staff'], 'items': items})

    # Settings and re-planning --------------------------------------------------------

    @http.route('/api/v1/planner/settings', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def get_settings(self, **kwargs):
        env = request.env
        if not _is_staff(env.user) and not get_own_faculty(env):
            return _forbidden()
        return api_response({'auto_adjust_lessons': env.company.bxi_auto_adjust_lessons,
                             'can_change': _is_staff(env.user)})

    @http.route('/api/v1/planner/settings', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def set_settings(self, **kwargs):
        """{"auto_adjust_lessons": true|false}. Turning it on re-plans every
        section's chapters at once."""
        env = request.env
        if not _is_staff(env.user):
            return _forbidden('Only an academic coordinator can change this.')
        payload = json_body() or {}
        value = payload.get('auto_adjust_lessons')
        if not isinstance(value, bool):
            return api_error('auto_adjust_lessons must be true or false.', status=400,
                             code='invalid_auto_adjust_lessons')
        company = env.company.sudo()
        turned_on = value and not company.bxi_auto_adjust_lessons

        def save():
            company.bxi_auto_adjust_lessons = value
            return env['bxi.academic.planner'].sudo()._replan_courses() if turned_on else []

        changes, error = atomic(save)
        if error:
            return error
        return api_response({'auto_adjust_lessons': value, 'chapters_moved': len(changes)})

    @http.route('/api/v1/planner/reschedule', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def reschedule(self, **kwargs):
        """Re-plan chapters from the calendar now, whatever the Auto Adjust
        setting: {"section_id"?, "subject_id"?, "class_id"?, "preview"?}.
        A teacher re-plans one section and subject they teach; a
        coordinator any (all when nothing is sent). "preview": true lists
        the changes without saving them."""
        env = request.env
        payload = json_body() or {}
        preview = payload.get('preview', False)
        if not isinstance(preview, bool):
            return api_error('preview must be true or false.', status=400, code='invalid_preview')
        query = {key: payload.get(key) for key in ('section_id', 'subject_id', 'class_id', 'batch_id')
                 if payload.get(key) not in (None, '')}
        staff = _is_staff(env.user)
        if not staff:
            if not get_own_faculty(env):
                return _forbidden()
            if not ((query.get('section_id') or query.get('batch_id')) and query.get('subject_id')):
                return api_error('section_id and subject_id are required.', status=400, code='missing_section_id')
        scope, error = _scope(env, query, need_pair=not staff)
        if error:
            return error
        course_ids = None
        if scope['course']:
            course_ids = {scope['course'].id}
        changes = env['bxi.academic.planner'].sudo()._replan_courses(
            course_ids, force=True, preview=preview,
            subject_ids=scope['subject'].ids or None, batch_ids=scope['section'].ids or None)
        return api_response({
            'preview': preview,
            'count': len(changes),
            'changes': [{
                'progress_id': change['row'].id,
                'chapter': chapter_ref(change['row'].chapter_id),
                'section': ref(change['row'].batch_id),
                'subject': ref(change['row'].subject_id),
                'from': {'start_date': date_str(change['from'][0]), 'end_date': date_str(change['from'][1])},
                'to': {'start_date': date_str(change['vals']['start_date']),
                       'end_date': date_str(change['vals']['end_date'])},
                'shift_days': change['vals']['shift_days'],
                'note': change['vals']['adjust_note'] or None,
            } for change in changes],
        })

    # Progress and lessons ---------------------------------------------------------------

    @http.route('/api/v1/planner/chapters/<int:chapter_id>/progress', type='http', auth='public', methods=['POST'],
                csrf=False)
    @require_auth
    def set_progress(self, chapter_id, **kwargs):
        """A teacher marks a chapter for one of their sections: {"section_id",
        "state": pending|in_progress|done, "completed_on"? (DD/MM/YYYY or
        YYYY-MM-DD, default today; not in the future)}."""
        env = request.env
        chapter = env['bxi.syllabus.chapter'].sudo().browse(chapter_id).exists()
        if not chapter:
            return api_error('Chapter not found.', status=404, code='not_found')
        payload = json_body() or {}
        key = 'section_id' if 'section_id' in payload else 'batch_id'
        batch, error = resolve_record(env, 'op.batch', payload.get(key), 'section_id')
        if error:
            return error
        if not batch:
            return api_error('section_id is required.', status=400, code='missing_section_id')
        if batch.course_id != chapter.class_id:
            return api_error('%s is not a section of %s.' % (batch.display_name, chapter.class_id.name), status=400,
                             code='section_not_in_class')
        state = payload.get('state')
        if state not in PROGRESS_STATES:
            return api_error('state must be one of %s.' % ', '.join(PROGRESS_STATES), status=400, code='invalid_state')
        on = None
        if not _blank(payload.get('completed_on')):
            on, error = _screen_date(payload, 'completed_on')
            if error:
                return error
            if on > _today(env):
                return api_error('completed_on cannot be in the future.', status=400, code='invalid_completed_on')
        staff = _is_staff(env.user)
        own = get_own_faculty(env)
        if not staff and not (own and (batch.id, chapter.subject_id.id) in _teacher_pairs(env, own)):
            return _forbidden('Only the teacher of this subject in %s can mark it.' % batch.display_name)
        teacher = own or None

        def mark():
            row = chapter._ensure_progress(batch)
            row._bxi_set_state(state, teacher=teacher, on=on)
            # A chapter finished late (or reopened) moves the ones after it.
            env['bxi.academic.planner'].sudo()._replan_groups(
                {(batch.id, chapter.subject_id.id, chapter.academic_year_id.id)})
            return row

        row, error = atomic(mark)
        if error:
            return error
        scope = {'staff': staff, 'own': own, 'today': _today(env),
                 'pairs': {(batch.id, chapter.subject_id.id)}}
        return api_response(_row_dict(row, scope))

    @http.route('/api/v1/lesson-plans/<int:plan_id>/mark-taught', type='http', auth='public', methods=['POST'],
                csrf=False)
    @require_auth
    def mark_taught(self, plan_id, **kwargs):
        """{"taught"? (default true), "taught_on"? (default today)}. A taught
        plan with a chapter and a section starts that chapter there."""
        env = request.env
        plan = env['bxi.lesson.plan'].sudo().browse(plan_id).exists()
        if not plan:
            return api_error('Lesson plan not found.', status=404, code='not_found')
        if not (_is_staff(env.user) or plan.teacher_id.user_id == env.user):
            return api_error('Not authorized for this lesson plan.', status=403, code='forbidden')
        payload = json_body() or {}
        taught = payload.get('taught', True)
        if not isinstance(taught, bool):
            return api_error('taught must be true or false.', status=400, code='invalid_taught')
        on = None
        if not _blank(payload.get('taught_on')):
            on, error = _screen_date(payload, 'taught_on')
            if error:
                return error
        _result, error = atomic(lambda: plan.action_bxi_mark_taught(taught=taught, on=on))
        if error:
            return error
        from .lesson_plan import _plan_dict
        return api_response(_plan_dict(plan))

    # Calendar locks -------------------------------------------------------------------------

    @http.route('/api/v1/planner/calendar/<any("holiday", "exam", "event", "ptm"):kind>/<int:record_id>/'
                '<any("lock", "unlock"):action>', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def lock(self, kind, record_id, action, **kwargs):
        """Lock a calendar item (its date is final: it cannot be changed or
        deleted) or unlock it. Academic coordinators only."""
        env = request.env
        if not _is_staff(env.user):
            return _forbidden('Only an academic coordinator can lock the calendar.')
        Model = env[CALENDAR_MODELS[kind]].sudo().with_context(active_test=False)
        record = Model.browse(record_id).exists()
        if not record or (kind == 'holiday' and record.resource_id):
            return api_error('Not found.', status=404, code='not_found')
        record.with_context(bxi_planner_unlock=True).bxi_locked = action == 'lock'
        return api_response({'kind': kind, 'id': record.id, 'name': record.display_name, 'locked': record.bxi_locked})

    # Chapters ------------------------------------------------------------------------------

    def _chapter_reader(self):
        env = request.env
        if _is_staff(env.user) or get_own_faculty(env):
            return None
        return _forbidden('Only staff can see the syllabus chapters.')

    @http.route('/api/v1/academic/chapters', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def list_chapters(self, q=None, **kwargs):
        """Filters: class_id, subject_id, academic_year_id, curriculum_id, q
        (name or code), ?archived=1."""
        error = self._chapter_reader()
        if error:
            return error
        limit, offset, error = parse_pagination(kwargs, default_limit=100)
        if error:
            return error
        domain = []
        for key in ('class_id', 'subject_id', 'academic_year_id', 'curriculum_id'):
            if kwargs.get(key):
                value, error = parse_int(kwargs[key], key)
                if error:
                    return error
                domain.append((key, '=', value))
        if q:
            domain += ['|', ('name', 'ilike', q), ('code', 'ilike', q)]
        Chapter = request.env['bxi.syllabus.chapter'].sudo().with_context(active_test=not is_true(kwargs.get('archived')))
        if is_true(kwargs.get('archived')):
            domain.append(('active', '=', False))
        total = Chapter.search_count(domain)
        chapters = Chapter.search(domain, limit=limit, offset=offset)
        return api_response({'chapters': [_chapter_dict(c) for c in chapters]},
                            meta={'total': total, 'limit': limit, 'offset': offset})

    @http.route('/api/v1/academic/chapters/<int:chapter_id>', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def get_chapter(self, chapter_id, **kwargs):
        error = self._chapter_reader()
        if error:
            return error
        chapter = request.env['bxi.syllabus.chapter'].sudo().with_context(active_test=False).browse(chapter_id).exists()
        if not chapter:
            return api_error('Chapter not found.', status=404, code='not_found')
        return api_response(_chapter_dict(chapter, detail=True))

    @http.route('/api/v1/academic/chapters', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def create_chapter(self, **kwargs):
        """{"name", "class_id", "subject_id", "academic_year_id"? (default
        the current year), "code"?, "sequence"?, "curriculum_id"?,
        "planned_start"?, "planned_end"? (DD/MM/YYYY or YYYY-MM-DD),
        "planned_periods"?, "description"?}. Every section of the class gets
        the chapter."""
        env = request.env
        if not _is_staff(env.user):
            return _forbidden('Only an academic coordinator can change the syllabus.')
        vals, error = _chapter_vals(env, json_body() or {})
        if error:
            return error
        chapter, error = atomic(lambda: env['bxi.syllabus.chapter'].sudo().create(vals))
        if error:
            return error
        return api_response(_chapter_dict(chapter, detail=True), status=201)

    @http.route('/api/v1/academic/chapters/<int:chapter_id>/update', type='http', auth='public', methods=['POST'],
                csrf=False)
    @require_auth
    def update_chapter(self, chapter_id, **kwargs):
        """Any create key, and "active": false to archive. Only the keys sent
        change; new planned dates re-plan every section."""
        env = request.env
        if not _is_staff(env.user):
            return _forbidden('Only an academic coordinator can change the syllabus.')
        chapter = env['bxi.syllabus.chapter'].sudo().with_context(active_test=False).browse(chapter_id).exists()
        if not chapter:
            return api_error('Chapter not found.', status=404, code='not_found')
        vals, error = _chapter_vals(env, json_body() or {}, chapter)
        if error:
            return error
        if vals:
            _result, error = atomic(lambda: chapter.write(vals))
            if error:
                return error
        return api_response(_chapter_dict(chapter, detail=True))

    @http.route('/api/v1/academic/chapters/<int:chapter_id>/delete', type='http', auth='public', methods=['POST'],
                csrf=False)
    @require_auth
    def delete_chapter(self, chapter_id, **kwargs):
        """Only a chapter nobody has started, linked to no lesson plan or
        test (409 chapter_in_use: archive it instead)."""
        env = request.env
        if not _is_staff(env.user):
            return _forbidden('Only an academic coordinator can change the syllabus.')
        chapter = env['bxi.syllabus.chapter'].sudo().with_context(active_test=False).browse(chapter_id).exists()
        if not chapter:
            return api_error('Chapter not found.', status=404, code='not_found')
        used = chapter.progress_ids.filtered(lambda r: r.state != 'pending') or chapter.lesson_plan_ids \
            or env['bxi.exam'].sudo().with_context(active_test=False).search_count([('chapter_ids', 'in', chapter.ids)]) \
            or env['bxi.exam.schedule'].sudo().with_context(active_test=False).search_count(
                [('chapter_ids', 'in', chapter.ids)])
        if used:
            return api_error('%s has been started or is linked to a lesson plan or test: archive it instead '
                             '("active": false).' % chapter.display_name, status=409, code='chapter_in_use')
        _result, error = atomic(chapter.unlink)
        if error:
            return error
        return api_response({'id': chapter_id, 'deleted': True})

    @http.route('/api/v1/academic/chapters/reorder', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def reorder_chapters(self, **kwargs):
        """{"chapter_ids": [...]} in their new order - all of one class,
        subject and year. Re-plans the sections."""
        env = request.env
        if not _is_staff(env.user):
            return _forbidden('Only an academic coordinator can change the syllabus.')
        payload = json_body() or {}
        ids, error = parse_ids(payload.get('chapter_ids') or [], 'chapter_ids')
        if error:
            return error
        if not ids:
            return api_error('chapter_ids is required.', status=400, code='missing_chapter_ids')
        chapters, error = resolve_records(env, 'bxi.syllabus.chapter', ids, 'chapter_ids')
        if error:
            return error
        if len({(c.class_id.id, c.subject_id.id, c.academic_year_id.id) for c in chapters}) > 1:
            return api_error('Reorder the chapters of one class, subject and year at a time.', status=400,
                             code='mixed_chapters')

        def reorder():
            for index, chapter_id in enumerate(ids, start=1):
                chapters.browse(chapter_id).write({'sequence': index * 10})
            return True

        _result, error = atomic(reorder)
        if error:
            return error
        ordered = chapters.browse(ids)
        return api_response({'chapters': [_chapter_dict(c) for c in ordered]})

    @http.route('/api/v1/academic/chapters/import', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def import_chapters(self, **kwargs):
        """Many chapters at once, all or none: an .xlsx / .csv "file"
        (multipart, or base64 "file" + "filename" in JSON) with the columns
        Code, Chapter, Class, Subject, Academic Year, Planned Start, Planned
        End, Planned Periods, Sequence, Description - or JSON "rows" with
        the create keys (class / subject / academic_year by name or id).
        Returns 400 with every row's problem when any row is wrong."""
        env = request.env
        if not _is_staff(env.user):
            return _forbidden('Only an academic coordinator can change the syllabus.')
        rows, error = _import_rows(env, kwargs)
        if error:
            return error
        if not rows:
            return api_error('No chapters to import.', status=400, code='missing_rows')
        if len(rows) > 1000:
            return api_error('Import at most 1000 chapters at a time.', status=400, code='too_many_rows')
        vals_list, problems = [], []
        for number, row in enumerate(rows, start=1):
            if not isinstance(row, dict):
                problems.append({'row': number, 'error': 'Each row must be an object.'})
                continue
            payload = {key: row[key] for key in ('name', 'code', 'description', 'planned_periods', 'sequence')
                       if key in row and row[key] not in (None, '')}
            for key in ('name', 'code', 'description'):
                if key in payload and not isinstance(payload[key], str):
                    payload[key] = str(int(payload[key]) if isinstance(payload[key], float)
                                       and payload[key].is_integer() else payload[key])
            for key in ('planned_periods', 'sequence'):
                if isinstance(payload.get(key), float) and payload[key].is_integer():
                    payload[key] = int(payload[key])
            for key, model, field in (('class', 'op.course', 'class_id'), ('subject', 'op.subject', 'subject_id'),
                                      ('academic_year', 'op.academic.year', 'academic_year_id'),
                                      ('curriculum', 'bxi.curriculum', 'curriculum_id')):
                value = row.get(field, row.get(key))
                if value in (None, ''):
                    continue
                record = _find(env, model, value)
                if not record:
                    problems.append({'row': number, 'error': '%s "%s" was not found.' % (key.replace('_', ' ').title(),
                                                                                          value)})
                    break
                payload[field] = record.id
            else:
                for key in ('planned_start', 'planned_end'):
                    value = row.get(key)
                    if value in (None, ''):
                        continue
                    payload[key] = value.strftime('%Y-%m-%d') if hasattr(value, 'strftime') else str(value).strip()[:10]
                vals, error = _chapter_vals(env, payload)
                if error:
                    problems.append({'row': number, 'error': json.loads(error.get_data())['error']['message']})
                    continue
                vals_list.append((number, vals))
        if problems:
            return request.make_json_response({'success': False, 'error': {
                'message': 'Nothing was imported: fix these rows.', 'code': 'invalid_rows', 'rows': problems}},
                status=400)
        created = []

        def create():
            Chapter = env['bxi.syllabus.chapter'].sudo()
            for number, vals in vals_list:
                try:
                    with env.cr.savepoint():
                        created.append(Chapter.create(vals))
                except Exception as exc:  # noqa: BLE001 - reported per row, then everything is rolled back
                    problems.append({'row': number, 'error': str(exc.args[0] if exc.args else exc)})
            if problems:
                raise _ImportFailed()
            return True

        try:
            with env.cr.savepoint():
                create()
        except _ImportFailed:
            return request.make_json_response({'success': False, 'error': {
                'message': 'Nothing was imported: fix these rows.', 'code': 'invalid_rows', 'rows': problems}},
                status=400)
        return api_response({'imported': len(created), 'chapters': [_chapter_dict(c) for c in created]}, status=201)

    # The administrator's home ---------------------------------------------------------------

    @http.route('/api/v1/admin/home', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def admin_home(self, **kwargs):
        """The Administrator home tiles: each with whether this school has it
        (available), whether this login may open it (allowed), the API it
        opens and a headline number."""
        env = request.env
        user = env.user
        if not user.has_group('base.group_user'):
            return _forbidden('Only staff have the administrator home.')
        system = user.has_group('base.group_system')

        def allowed(groups):
            return system or any(user.has_group(group) for group in groups)

        today = _today(env)
        planner_rows = env['bxi.syllabus.progress'].sudo().search(
            [('state', '!=', 'done'), ('end_date', '<', today), ('chapter_id.active', '=', True)])
        onboarding = env['bxi.student.onboarding'].sudo().search_count([('state', '!=', 'done')]) \
            if 'bxi.student.onboarding' in env else 0
        admissions = env['op.admission'].sudo().search_count([('state', 'in', ('submit', 'confirm'))]) \
            if 'op.admission' in env else 0
        tiles = [
            {'key': 'academic_planner', 'title': 'Academic Planner', 'available': True,
             'allowed': _is_staff(user) or bool(get_own_faculty(env)), 'route': '/api/v1/planner/overview',
             'count': len(planner_rows), 'count_label': 'chapters delayed'},
            {'key': 'enrolment_admission', 'title': 'Enrolment & Admission', 'available': True,
             'allowed': allowed(PERMISSION_GROUPS['admission_staff'] + STAFF_GROUPS),
             'route': '/api/v1/onboarding', 'count': onboarding + admissions, 'count_label': 'applications open'},
            {'key': 'finance_fees', 'title': 'Finance & Fees', 'available': True,
             'allowed': allowed(PERMISSION_GROUPS['fee_staff']), 'route': '/api/v1/admin/fees',
             'count': None, 'count_label': None},
            {'key': 'teacher_recruitment_training', 'title': 'Teacher Recruitment & Training', 'available': False,
             'allowed': False, 'route': None, 'count': None, 'count_label': None},
            {'key': 'compliance_accreditation', 'title': 'Compliance & Accreditation', 'available': False,
             'allowed': False, 'route': None, 'count': None, 'count_label': None},
        ]
        return api_response({'user': ref(user), 'tiles': tiles})


class _ImportFailed(Exception):
    """Rolls back a chapter import that had a bad row."""
