# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""The teacher app's Dashboard, My Classes (cards, class detail and
students) and the Assessment & Evaluation hub's tile counts."""
from collections import Counter
from datetime import timedelta

from odoo import fields, http
from odoo.http import request

from odoo.addons.bxi_api.controllers.auth import api_error, api_response, require_auth

from .common import date_str, parse_date, parse_pagination, ref, running_enrollments
from .assignment import chapter_label
from .planner import _calendar_items
from .teacher_insights import (
    attendance_counts, attendance_rate, forbidden, grade_of, homework_stats, mean, overall_attendance, pct,
    score_rows, section_students, student_averages, teacher_scope, teaches, teaching_pairs,
)

RECENT_ASSIGNMENTS = 5
# Students list filters ("All Students" dropdown).
LOW_ATTENDANCE_PCT = 75.0
NEEDS_ATTENTION_PCT = 50.0
TOP_PERFORMER_PCT = 85.0
STUDENT_FILTERS = ('all', 'low_attendance', 'needs_attention', 'top_performers')
SECTION_STATUS_LABELS = {'active': 'Active', 'upcoming': 'Upcoming', 'completed': 'Completed'}
ATTENDANCE_DAYS = 30
SOON_MINUTES = 60


def _local_day(env, value):
    return fields.Datetime.context_timestamp(env.user, value).date() if value else None


def _period_status(session, now):
    if session.state == 'cancel':
        return 'cancelled'
    if session.state == 'done' or (session.end_datetime and session.end_datetime <= now):
        return 'completed'
    if session.start_datetime and session.start_datetime <= now:
        return 'in_progress'
    return 'upcoming'


def _lesson_topics(env, teacher, sessions, day):
    """{session id: lesson plan} - the plan covering that day for the
    period's class, subject and section (a plan dated that day first)."""
    if not sessions:
        return {}
    plans = env['bxi.lesson.plan'].sudo().search([
        ('teacher_id', '=', teacher.id), ('start_date', '<=', day), ('end_date', '>=', day),
        ('class_id', 'in', sessions.course_id.ids), ('state', '!=', 'rejected')])
    result = {}
    for session in sessions:
        matches = plans.filtered(lambda p, s=session: p.class_id == s.course_id and p.subject_id == s.subject_id
                                 and (not p.batch_id or p.batch_id == s.batch_id))
        best = matches.sorted(lambda p: (p.plan_date != day, not p.batch_id, -p.id))[:1]
        if best:
            result[session.id] = best
    return result


def _staff_meetings(env, teacher, day):
    """Odoo calendar meetings the teacher is invited to on `day`."""
    partners = teacher.partner_id | teacher.user_id.partner_id
    if not partners:
        return []
    start, end = env['bxi.academic.planner'].sudo()._utc_bounds(day, day)
    events = env['calendar.event'].sudo().search([
        ('partner_ids', 'in', partners.ids), ('start', '<=', end), ('stop', '>=', start)], order='start')
    now = fields.Datetime.now()
    return [{
        'kind': 'meeting',
        'id': e.id,
        'title': e.name,
        'start_datetime': date_str(e.start),
        'end_datetime': date_str(e.stop),
        'allday': e.allday,
        'location': e.location or None,
        'organizer': ref(e.user_id),
        'status': 'completed' if e.stop and e.stop <= now else ('in_progress' if e.start <= now else 'upcoming'),
    } for e in events]


def _pending_evaluations(env, teacher):
    homework = env['op.assignment.sub.line'].sudo().search_count([
        ('assignment_id.faculty_id', '=', teacher.id), ('state', '=', 'submit')])
    tests = env['bxi.assessment.submission'].sudo().search_count([
        ('session_id.teacher_id', '=', teacher.id), ('status', '=', 'submitted')])
    exams = env['op.exam'].sudo().search_count([('responsible_id', 'in', teacher.ids), ('state', '=', 'held')])
    return {'total': homework + tests + exams, 'homework': homework, 'online_tests': tests, 'exams_to_mark': exams}


def _score_10(percent):
    """An average percentage as a score out of 10 (the card's "Avg Grade 8.2")."""
    return round(percent / 10.0, 1) if percent is not None else None


def _section_status(batch, today):
    """active, upcoming (the section has not started: "Starts Soon") or
    completed, from the section's start and end dates. A section past its
    end date that still has students enrolled stays active: schools often
    keep using a section without moving its end date."""
    if batch.start_date and batch.start_date > today:
        return 'upcoming'
    if batch.end_date and batch.end_date < today and not batch.env['op.student.course'].sudo().search_count(
            [('batch_id', '=', batch.id), ('state', '=', 'running')], limit=1):
        return 'completed'
    return 'active'


def _usual_room(env, batch, subject):
    """The room the section is most often taught this subject in (its
    timetable periods), else the section's most used room."""
    Session = env['op.session'].sudo()
    for domain in ([('batch_id', '=', batch.id), ('subject_id', '=', subject.id)], [('batch_id', '=', batch.id)]):
        rows = Session._read_group(domain + [('classroom_id', '!=', False)], ['classroom_id'], ['__count'],
                                   order='__count desc', limit=1)
        if rows:
            return rows[0][0]
    return env['op.classroom']


def _card_status(sessions, now):
    """The class card's badge from the pair's periods today."""
    live = sessions.filtered(lambda s: s.state != 'cancel')
    current = live.filtered(lambda s: s.start_datetime <= now < s.end_datetime)
    if current:
        return 'active', current[:1]
    later = live.filtered(lambda s: s.start_datetime > now).sorted('start_datetime')
    if later:
        starts_soon = later[0].start_datetime - now <= timedelta(minutes=SOON_MINUTES)
        return ('starts_soon' if starts_soon else 'upcoming'), later[:1]
    if live:
        return 'done_today', live.sorted('start_datetime')[-1:]
    return 'no_class_today', live


class BxiApiSupportTeacherHomeController(http.Controller):

    @http.route('/api/v1/teacher/dashboard', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def dashboard(self, **kwargs):
        """The Dashboard for ?date (default today): the four cards, quick
        actions, the day's schedule (periods with the lesson topic, room,
        students and status, and staff meetings), upcoming events (exams,
        PTMs, holidays) and school activities (events) for the next 30
        days. Coordinators pass ?teacher_id."""
        env = request.env
        teacher, _staff, error = teacher_scope(env, kwargs)
        if error:
            return error
        today = fields.Date.context_today(env.user)
        day = today
        if kwargs.get('date'):
            day, error = parse_date(kwargs['date'], 'date')
            if error:
                return error
        now = fields.Datetime.now()
        sessions = env['op.session'].sudo().search([
            ('faculty_id', '=', teacher.id), ('session_date', '=', day)], order='start_datetime')
        marked = Counter()
        for attendance in env['hr.attendance'].sudo().search([
                ('session_id', 'in', sessions.ids), ('status', '!=', False)]):
            marked[attendance.session_id.id] += 1
        topics = _lesson_topics(env, teacher, sessions, day)
        schedule = []
        for session in sessions:
            roster = session.student_ids or section_students(env, session.batch_id)
            plan = topics.get(session.id)
            schedule.append({
                'kind': 'class',
                'id': session.id,
                'title': session.subject_id.name,
                'subject': ref(session.subject_id),
                'class': ref(session.course_id),
                'section': ref(session.batch_id),
                'room': ref(session.classroom_id),
                'period': session.timing_id.display_name if session.timing_id else None,
                'start_datetime': date_str(session.start_datetime),
                'end_datetime': date_str(session.end_datetime),
                'student_count': len(roster),
                'attendance_marked': marked[session.id],
                'attendance_complete': bool(roster) and marked[session.id] >= len(roster),
                'topic': plan.topic if plan else None,
                'lesson_plan_id': plan.id if plan else None,
                'chapter': ref(plan.chapter_id) if plan else None,
                'status': _period_status(session, now),
            })
        schedule += _staff_meetings(env, teacher, day)
        schedule.sort(key=lambda item: item['start_datetime'] or '')

        pairs = teaching_pairs(env, teacher)
        batches = env['op.batch'].sudo().browse({b.id for b, _s in pairs}) | env['op.batch'].sudo().search(
            [('class_teacher_id', '=', teacher.id)])
        students = section_students(env, batches)
        counts = attendance_counts(env, batches, date_from=today - timedelta(days=ATTENDANCE_DAYS - 1),
                                   date_to=today, faculty=teacher)
        _total, avg_attendance = overall_attendance(counts)
        pending = _pending_evaluations(env, teacher)
        live_sessions = sessions.filtered(lambda s: s.state != 'cancel')
        unmarked = len([s for s in schedule if s['kind'] == 'class' and s['status'] != 'cancelled'
                        and not s['attendance_complete']])

        scope = {'section': None, 'course': None, 'pairs': {(b.id, s.id) for b, s in pairs},
                 'date_from': day, 'date_to': day + timedelta(days=30), 'today': today}
        items = _calendar_items(env, scope) if pairs else []
        upcoming = [i for i in items if i['kind'] != 'event' and i.get('status') not in ('cancelled', 'completed')]
        activities = [i for i in items if i['kind'] == 'event' and i.get('status') != 'cancelled']
        return api_response({
            'date': date_str(day),
            'teacher': ref(teacher),
            'cards': {
                'classes_today': len(live_sessions),
                'sections': len(batches),
                'total_students': len(students),
                'pending_evaluations': pending['total'],
                'pending_breakdown': pending,
                'avg_attendance': avg_attendance,
                'avg_attendance_days': ATTENDANCE_DAYS,
            },
            'quick_actions': [
                {'key': 'take_attendance', 'label': 'Take Attendance', 'screen': 'attendance', 'badge': unmarked},
                {'key': 'create_assignment', 'label': 'Create Assignment', 'screen': 'assignment_generator',
                 'badge': 0},
                {'key': 'review_submissions', 'label': 'Review Submissions', 'screen': 'submissions',
                 'badge': pending['homework'] + pending['online_tests']},
                {'key': 'enter_marks', 'label': 'Enter Marks', 'screen': 'exam_management',
                 'badge': pending['exams_to_mark']},
                {'key': 'lesson_plan', 'label': 'Lesson Plan', 'screen': 'ai_lesson_planner', 'badge': 0},
                {'key': 'notes', 'label': 'Auto Notes', 'screen': 'auto_notes', 'badge': 0},
            ],
            'schedule': schedule,
            'upcoming_events': upcoming[:10],
            'school_activities': activities[:10],
        })

    # -- My Classes -----------------------------------------------------------

    def _class_card(self, env, teacher, batch, subject, today, now, todays_sessions):
        students = section_students(env, batch)
        counts = attendance_counts(env, batch, subject)
        _total, rate = overall_attendance(counts)
        averages = student_averages(score_rows(env, batch, subject, students=students))
        average = mean([averages[s.id] for s in students if s.id in averages])
        sessions = todays_sessions.filtered(lambda s: s.batch_id == batch and s.subject_id == subject)
        status, session = _card_status(sessions, now)
        section_status = _section_status(batch, today)
        progress = env['bxi.syllabus.progress'].sudo().search([('batch_id', '=', batch.id),
                                                               ('subject_id', '=', subject.id)])
        return {
            'id': '%d-%d' % (batch.id, subject.id),
            'section': ref(batch),
            'class': ref(batch.course_id),
            'subject': ref(subject),
            'is_class_teacher': batch.class_teacher_id == teacher,
            'student_count': len(students),
            'attendance_pct': rate,
            'average_pct': average,
            'average_grade': grade_of(env, average),
            'average_score': _score_10(average),
            'syllabus_pct': pct(len(progress.filtered(lambda r: r.state == 'done')), len(progress)),
            'status': status,
            # The Active / Upcoming badge: the section's own dates.
            'section_status': section_status,
            'section_status_label': SECTION_STATUS_LABELS[section_status],
            'start_date': date_str(batch.start_date),
            'end_date': date_str(batch.end_date),
            'room': ref(_usual_room(env, batch, subject)),
            'next_period': {
                'id': session.id,
                'start_datetime': date_str(session.start_datetime),
                'end_datetime': date_str(session.end_datetime),
                'room': ref(session.classroom_id),
            } if session else None,
        }

    @http.route('/api/v1/teacher/my-classes', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def my_classes(self, **kwargs):
        """One card per section and subject taught: students, attendance %,
        average score (percent, letter grade and out of 10), syllabus done
        %, room, the section's dates and section_status (active, upcoming -
        not started yet - or completed), and the period badge - active (a
        period is on now), starts_soon (within the hour), upcoming (later
        today), done_today or no_class_today. ?q matches the class,
        section, subject or a homework title (matching_assignments);
        ?section_status=active|upcoming|completed."""
        env = request.env
        teacher, _staff, error = teacher_scope(env, kwargs)
        if error:
            return error
        today = fields.Date.context_today(env.user)
        now = fields.Datetime.now()
        todays = env['op.session'].sudo().search([('faculty_id', '=', teacher.id), ('session_date', '=', today)])
        pairs = teaching_pairs(env, teacher)
        section_status = kwargs.get('section_status')
        if section_status and section_status not in SECTION_STATUS_LABELS:
            return api_error('section_status must be active, upcoming or completed.', status=400,
                             code='invalid_section_status')
        if section_status:
            pairs = [(b, s) for b, s in pairs if _section_status(b, today) == section_status]
        q = (kwargs.get('q') or '').strip().lower()
        found = {}
        if q:
            homework = env['op.assignment'].sudo().search([
                ('name', 'ilike', q), ('batch_id', 'in', [b.id for b, _s in pairs]),
                ('subject_id', 'in', [s.id for _b, s in pairs]), ('state', 'in', ('publish', 'finish'))],
                order='submission_date desc, id desc')
            for assignment in homework:
                found.setdefault((assignment.batch_id.id, assignment.subject_id.id), []).append(
                    {'id': assignment.id, 'name': assignment.name, 'due': date_str(assignment.submission_date)})
            pairs = [(b, s) for b, s in pairs if (b.id, s.id) in found or q in ' '.join(
                filter(None, [b.course_id.name, b.name, s.name])).lower()]
        cards = [self._class_card(env, teacher, b, s, today, now, todays) for b, s in pairs]
        for card, (batch, subject) in zip(cards, pairs):
            card['matching_assignments'] = found.get((batch.id, subject.id), [])[:5]
        order = {'active': 0, 'starts_soon': 1, 'upcoming': 2, 'done_today': 3, 'no_class_today': 4}
        cards.sort(key=lambda c: (order[c['status']], c['class']['name'] or '', c['section']['name'] or ''))
        return api_response({
            'summary': {
                'classes': len(cards),
                'students': len(section_students(env, env['op.batch'].sudo().browse({b.id for b, _s in pairs}))),
                'active_now': len([c for c in cards if c['status'] == 'active']),
            },
            'classes': cards,
        })

    def _pair(self, env, kwargs, section_id):
        teacher, staff, error = teacher_scope(env, kwargs, required=False)
        if error:
            return None, None, None, error
        batch = env['op.batch'].sudo().browse(section_id).exists()
        if not batch:
            return None, None, None, api_error('Section not found.', status=404, code='not_found')
        subject = env['op.subject']
        if kwargs.get('subject_id'):
            from .common import resolve_record
            subject, error = resolve_record(env, 'op.subject', kwargs['subject_id'], 'subject_id')
            if error:
                return None, None, None, error
        if not staff and not teaches(env, teacher, batch, subject or None):
            return None, None, None, forbidden()
        if not subject and teacher:
            subjects = [s for b, s in teaching_pairs(env, teacher) if b == batch]
            if len(subjects) == 1:
                subject = subjects[0]
        return teacher, batch, subject, None

    @http.route('/api/v1/teacher/my-classes/<int:section_id>', type='http', auth='public', methods=['GET'],
                csrf=False)
    @require_auth
    def class_detail(self, section_id, **kwargs):
        """The class detail for a section (?subject_id; needed when the
        teacher takes more than one subject there): the card's figures,
        today's periods, and the recent homework and projects with
        "submitted 24/28" and Pending Review / Completed / Open."""
        env = request.env
        teacher, batch, subject, error = self._pair(env, kwargs, section_id)
        if error:
            return error
        today = fields.Date.context_today(env.user)
        now = fields.Datetime.now()
        todays = env['op.session'].sudo().search([('batch_id', '=', batch.id), ('session_date', '=', today)]
                                                 + ([('faculty_id', '=', teacher.id)] if teacher else []))
        card = self._class_card(env, teacher, batch, subject, today, now, todays) if subject else None
        domain = [('batch_id', '=', batch.id), ('state', 'in', ('publish', 'finish'))]
        if subject:
            domain.append(('subject_id', '=', subject.id))
        assignments = env['op.assignment'].sudo().search(domain, order='submission_date desc, id desc',
                                                         limit=RECENT_ASSIGNMENTS)
        recent = []
        for assignment in assignments:
            stats = homework_stats(env, assignment)
            if stats['to_review']:
                status = 'pending_review'
            elif assignment.state == 'finish' or (assignment.submission_date and assignment.submission_date < now):
                status = 'completed'
            else:
                status = 'open'
            recent.append({
                'id': assignment.id,
                'name': assignment.name,
                'chapter': assignment.bxi_chapter or None,
                'exercise': assignment.bxi_exercise or None,
                'chapter_label': chapter_label(assignment),
                'subject': ref(assignment.subject_id),
                'is_project': assignment.bxi_is_project,
                'due': date_str(assignment.submission_date),
                'submitted': stats['submitted'],
                'total': stats['expected'],
                'to_review': stats['to_review'],
                'status': status,
            })
        tests = env['bxi.assessment.session'].sudo().search([
            ('class_id', '=', batch.course_id.id), ('state', '!=', 'cancelled')]
            + ([('exam_id.subject_id', '=', subject.id)] if subject else []), order='exam_date desc', limit=5)
        section_ids = set(section_students(env, batch).ids)
        return api_response({
            'section': ref(batch),
            'class': ref(batch.course_id),
            'subject': ref(subject),
            'card': card,
            'subjects': [ref(s) for b, s in teaching_pairs(env, teacher) if b == batch] if teacher else [],
            'today': [{
                'id': s.id, 'subject': ref(s.subject_id), 'start_datetime': date_str(s.start_datetime),
                'end_datetime': date_str(s.end_datetime), 'room': ref(s.classroom_id),
                'status': _period_status(s, now)} for s in todays.sorted('start_datetime')],
            'recent_assignments': recent,
            # "View All": every homework of the section and subject.
            'all_assignments': {'method': 'GET', 'path': '/api/v1/assignments',
                                'query': dict({'batch_id': batch.id}, **({'subject_id': subject.id} if subject else {}))},
            'recent_tests': [{
                'id': t.id, 'name': t.exam_id.name, 'date': date_str(t.exam_date), 'state': t.state,
                'submitted': len(t.submission_ids.filtered(
                    lambda x: x.status != 'not_submitted' and x.student_id.id in section_ids)),
                'total': len(t.student_ids.filtered(lambda x: x.id in section_ids)),
            } for t in tests if t.student_ids.filtered(lambda x: x.id in section_ids)],
        })

    @http.route('/api/v1/teacher/my-classes/<int:section_id>/students', type='http', auth='public',
                methods=['GET'], csrf=False)
    @require_auth
    def class_students(self, section_id, **kwargs):
        """The section's students with roll number, email, attendance % and
        average score (percent, grade, out of 10) in ?subject_id when
        given; ?q (name, roll number, GR no., email), ?filter=all |
        low_attendance (under 75%) | needs_attention (average under 50%) |
        top_performers (85% and over), ?sort=roll|name|attendance|average,
        paging. View Profile: GET /api/v1/students/<id>/profile."""
        env = request.env
        _teacher, batch, subject, error = self._pair(env, kwargs, section_id)
        if error:
            return error
        limit, offset, error = parse_pagination(kwargs)
        if error:
            return error
        students = section_students(env, batch)
        enrollments = running_enrollments(env, students)
        flt = kwargs.get('filter') or 'all'
        if flt not in STUDENT_FILTERS:
            return api_error('filter must be one of %s.' % ', '.join(STUDENT_FILTERS), status=400,
                             code='invalid_filter')
        q = (kwargs.get('q') or '').strip().lower()
        if q:
            students = students.filtered(lambda s: q in (s.name or '').lower() or q in (s.gr_no or '').lower()
                                         or q in (s.email or '').lower()
                                         or q == str(enrollments.get(s.id) and enrollments[s.id].roll_number or ''))
        counts = attendance_counts(env, batch, subject or None)
        averages = student_averages(score_rows(env, batch, subject or None, students=section_students(env, batch)))
        scale = env['bxi.grade.scale'].sudo()._bxi_scale()
        rows = []
        for student in students:
            average = averages.get(student.id)
            counter = counts.get(student.id, Counter())
            rows.append({
                'id': student.id,
                'student': ref(student),
                'roll_number': enrollments.get(student.id) and enrollments[student.id].roll_number or None,
                'gr_no': student.gr_no or None,
                'email': student.email or None,
                'has_photo': bool(student.image_128),
                'attendance_pct': attendance_rate(counter),
                'periods_marked': sum(counter.values()),
                'average_pct': average,
                'average_score': _score_10(average),
                'grade': grade_of(env, average, scale),
                'profile_path': '/api/v1/students/%d/profile' % student.id,
            })
        if flt == 'low_attendance':
            rows = [r for r in rows if r['attendance_pct'] is not None and r['attendance_pct'] < LOW_ATTENDANCE_PCT]
        elif flt == 'needs_attention':
            rows = [r for r in rows if r['average_pct'] is not None and r['average_pct'] < NEEDS_ATTENTION_PCT]
        elif flt == 'top_performers':
            rows = [r for r in rows if r['average_pct'] is not None and r['average_pct'] >= TOP_PERFORMER_PCT]
        sort = kwargs.get('sort') or 'roll'
        keys = {
            'roll': lambda r: (r['roll_number'] is None, str(r['roll_number'] or '').zfill(6), r['student']['name']),
            'name': lambda r: r['student']['name'] or '',
            'attendance': lambda r: (r['attendance_pct'] is None, -(r['attendance_pct'] or 0)),
            'average': lambda r: (r['average_pct'] is None, -(r['average_pct'] or 0)),
        }
        if sort not in keys:
            return api_error('sort must be roll, name, attendance or average.', status=400, code='invalid_sort')
        rows.sort(key=keys[sort])
        return api_response({'section': ref(batch), 'class': ref(batch.course_id), 'subject': ref(subject),
                             'filter': flt, 'filters': list(STUDENT_FILTERS),
                             'students': rows[offset:offset + limit]},
                            meta={'total': len(rows), 'limit': limit, 'offset': offset})

    @http.route('/api/v1/teacher/assessment-hub', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def assessment_hub(self, **kwargs):
        """The Assessment & Evaluation screen's tile counts."""
        env = request.env
        teacher, _staff, error = teacher_scope(env, kwargs)
        if error:
            return error
        pending = _pending_evaluations(env, teacher)
        Exam = env['bxi.exam'].sudo()
        own_tests = [('teacher_id', '=', teacher.id), ('bxi_generator', '=', True)]
        now = fields.Datetime.now()
        upcoming_exams = env['op.exam'].sudo().search_count([
            ('responsible_id', 'in', teacher.ids), ('state', '=', 'schedule'), ('start_time', '>=', now)])
        late_or_pending = env['op.assignment'].sudo().search([
            ('faculty_id', '=', teacher.id), ('state', '=', 'publish')])
        stats = homework_stats(env, late_or_pending)
        return api_response({'tiles': [
            {'key': 'assignment_generator', 'label': 'AI Assignment Generator',
             'counts': {'drafts': Exam.search_count(own_tests + [('state', '=', 'draft'),
                                                                 ('bxi_is_template', '=', False)]),
                        'templates': Exam.search_count(own_tests + [('bxi_is_template', '=', True)])}},
            {'key': 'submissions', 'label': 'Multimedia Submission Tools',
             'counts': {'to_review': pending['homework'], 'not_handed_in': stats['pending'],
                        'late': stats['late']}},
            {'key': 'instant_report', 'label': 'Instant Report',
             'counts': {'sections': len({b.id for b, _s in teaching_pairs(env, teacher)})}},
            {'key': 'exam_management', 'label': 'Exam Management',
             'counts': {'upcoming': upcoming_exams, 'to_mark': pending['exams_to_mark'],
                        'tests_to_review': pending['online_tests']}},
            {'key': 'performance', 'label': 'Performance Dashboard',
             'counts': {'classes': len(teaching_pairs(env, teacher))}},
        ]})
