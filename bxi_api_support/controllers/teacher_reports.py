# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""The teacher's reports: Instant Report (with its PDF, monthly
attendance, assignment-wise and subject analysis), Exam Management and
the Performance / Data Driven dashboard."""
from collections import Counter, defaultdict
from datetime import timedelta

from odoo import fields, http
from odoo.http import request

from odoo.addons.bxi_api.controllers.auth import api_error, api_file_response, api_response, require_auth

from .academic import _screen_date
from .common import date_str, ref, resolve_record, running_enrollments, section_label, teacher_permission
from .teacher_insights import (
    LOW_PERFORMER, MISSED_TOPIC, STRONG_TOPIC, TOP_PERFORMER, attendance_counts, attendance_rate, date_range,
    forbidden, grade_of, homework_stats, mean, overall_attendance, pct, score_rows, section_filters,
    section_students, student_averages, teacher_scope, teaches, teaching_pairs, topic_scores,
)

LOW_ATTENDANCE = 75.0
ATTENDANCE_BANDS = (('90_plus', 'Attendance 90% or more', 90.0, 101.0),
                    ('75_to_90', 'Attendance 75-90%', 75.0, 90.0),
                    ('below_75', 'Attendance below 75%', 0.0, 75.0))
TREND_MONTHS = 6
EXAM_STATUSES = ('upcoming', 'ongoing', 'to_evaluate', 'evaluated', 'cancelled')
EXAM_STATUS_LABELS = {'upcoming': 'Upcoming', 'ongoing': 'Ongoing', 'to_evaluate': 'Pending Evaluation',
                      'evaluated': 'Completed', 'cancelled': 'Cancelled'}
TREND_STEP = 2.0
TREND_LABELS = {'improving': 'Improving', 'declining': 'Declining', 'stable': 'Stable'}


def _trend(latest, earlier):
    """improving / declining / stable between two averages (None without
    both)."""
    if latest is None or earlier is None:
        return None
    change = latest - earlier
    return 'improving' if change > TREND_STEP else 'declining' if change < -TREND_STEP else 'stable'


def _trend_dict(latest, earlier):
    key = _trend(latest, earlier)
    return {'key': key, 'label': TREND_LABELS.get(key),
            'change_pct': round(latest - earlier, 1) if key else None}


def _assessment_trend(rows):
    """Tests and exams in date order: the latest one's class average
    against the average of the ones before it."""
    by_piece = defaultdict(list)
    dates = {}
    for row in rows:
        key = (row['res_model'], row['res_id'])
        by_piece[key].append(row['pct'])
        dates[key] = row['date']
    ordered = sorted(by_piece, key=lambda k: (dates[k], k))
    if len(ordered) < 2:
        return _trend_dict(None, None)
    return _trend_dict(mean(by_piece[ordered[-1]]), mean([mean(by_piece[k]) for k in ordered[:-1]]))


def _best_and_worst(rows):
    """The highest and the lowest single result: score out of the total."""
    def card(row):
        return {'score': row['score'], 'out_of': row['out_of'], 'pct': row['pct'], 'title': row['title'],
                'kind': row['kind']} if row else None
    ordered = sorted(rows, key=lambda r: r['pct'])
    return card(ordered[-1] if ordered else None), card(ordered[0] if ordered else None)


def _attendance_months(env, section, subject, date_from, date_to):
    """({'YYYY-MM': Counter(status)}, {student_id: {'YYYY-MM': Counter}})."""
    domain = [('session_id.batch_id', '=', section.id), ('status', '!=', False), ('student_id', '!=', False),
              ('session_id.session_date', '>=', date_from), ('session_id.session_date', '<=', date_to)]
    if subject:
        domain.append(('session_id.subject_id', '=', subject.id))
    months = defaultdict(Counter)
    per_student = defaultdict(lambda: defaultdict(Counter))
    for attendance in env['hr.attendance'].sudo().search(domain):
        month = attendance.session_id.session_date.strftime('%Y-%m')
        months[month][attendance.status] += 1
        per_student[attendance.student_id.id][month][attendance.status] += 1
    return months, per_student


def _monthly_trend(months):
    keys = sorted(months)
    if len(keys) < 2:
        return _trend_dict(None, None)
    return _trend_dict(attendance_rate(months[keys[-1]]), attendance_rate(months[keys[-2]]))


def _syllabus(env, section, subject):
    """Planned / completed / pending chapters and the delayed ones."""
    progress = env['bxi.syllabus.progress'].sudo().search(
        [('batch_id', '=', section.id)] + ([('subject_id', '=', subject.id)] if subject else []),
        order='sequence, id')
    done = progress.filtered(lambda r: r.state == 'done')
    delayed = progress.filtered(lambda r: r.status == 'delayed')
    names = ', '.join(delayed.chapter_id.mapped('name'))
    return {
        'planned': len(progress),
        'completed': len(done),
        'in_progress': len(progress.filtered(lambda r: r.state == 'in_progress')),
        'pending': len(progress) - len(done),
        'pct': pct(len(done), len(progress)),
        'delayed': [{'id': r.chapter_id.id, 'name': r.chapter_id.name, 'code': r.chapter_id.code or None,
                     'end_date': date_str(r.end_date), 'subject': ref(r.subject_id)} for r in delayed],
        'alert': 'Delayed Topics Alert: %s' % names if delayed else None,
    }


def _syllabus_label(chapters):
    """"Chapter 1-3" when the chapters run in order, else their names."""
    numbers = sorted(c.sequence for c in chapters if c.sequence)
    if chapters and len(numbers) == len(chapters) and numbers == list(range(numbers[0], numbers[-1] + 1)):
        return 'Chapter %d' % numbers[0] if len(numbers) == 1 else 'Chapter %d-%d' % (numbers[0], numbers[-1])
    return ', '.join(chapters.mapped('name')) or None


def _scope(env, kwargs, need_section=True):
    """(teacher, staff, section, subject, date_from, date_to, error)."""
    teacher, staff, error = teacher_scope(env, kwargs, required=False)
    if error:
        return (None,) * 6 + (error,)
    section, subject, error = section_filters(env, kwargs, teacher, staff, need_section=need_section)
    if error:
        return (None,) * 6 + (error,)
    if kwargs.get('date') and not kwargs.get('date_to'):
        # The screen's Date (DD/MM/YYYY): the report as on that day.
        day, error = _screen_date(kwargs, 'date')
        if error:
            return (None,) * 6 + (error,)
        kwargs = dict(kwargs, date_to=str(day))
    date_from, date_to, error = date_range(env, kwargs)
    if error:
        return (None,) * 6 + (error,)
    return teacher, staff, section, subject, date_from, date_to, None


def _homework(env, section, subject, date_from, date_to, project):
    start, end = env['bxi.academic.planner'].sudo()._utc_bounds(date_from, date_to)
    domain = [('batch_id', '=', section.id), ('state', 'in', ('publish', 'finish')),
              ('bxi_is_project', '=', project), ('submission_date', '>=', start), ('submission_date', '<=', end)]
    if subject:
        domain.append(('subject_id', '=', subject.id))
    return env['op.assignment'].sudo().search(domain, order='submission_date')


def _distribution(env, averages, scale):
    counts = Counter(grade_of(env, value, scale) for value in averages.values() if value is not None)
    return [{'grade': letter, 'count': counts.get(letter, 0)} for _low, letter in scale]


def _results(rows):
    values = [r['pct'] for r in rows]
    passes = [r['passed'] for r in rows if r['passed'] is not None]
    return {
        'results': len(rows),
        'average_pct': mean(values),
        'highest_pct': max(values) if values else None,
        'lowest_pct': min(values) if values else None,
        'pass_rate': pct(len([p for p in passes if p]), len(passes)),
    }


def instant_report(env, teacher, section, subject, date_from, date_to):
    students = section_students(env, section)
    counts = attendance_counts(env, section, subject or None, date_from, date_to)
    totals, rate = overall_attendance(counts)
    marked = sum(totals.values())
    session_domain = [('batch_id', '=', section.id), ('session_date', '>=', date_from),
                      ('session_date', '<=', date_to), ('state', '!=', 'cancel')]
    if subject:
        session_domain.append(('subject_id', '=', subject.id))
    rows = score_rows(env, section, subject or None, date_from, date_to, students=students)
    averages = student_averages(rows)
    scale = env['bxi.grade.scale'].sudo()._bxi_scale()
    tests = [r for r in rows if r['kind'] in ('online_test', 'exam')]
    overall_avg = mean([averages.get(s.id) for s in students])
    ranked = sorted([(averages[s.id], s) for s in students if averages.get(s.id) is not None],
                    key=lambda pair: -pair[0])
    attention = []
    for student in students:
        average = averages.get(student.id)
        attendance = attendance_rate(counts.get(student.id, Counter()))
        if (average is not None and average < LOW_PERFORMER) or (attendance is not None and attendance < LOW_ATTENDANCE):
            attention.append({'student': ref(student), 'average_pct': average, 'attendance_pct': attendance})
    projects = _homework(env, section, subject, date_from, date_to, True)
    project_stats = homework_stats(env, projects)
    rates = [attendance_rate(counts.get(s.id, Counter())) for s in students]
    rates = [r for r in rates if r is not None]
    bands = Counter('no_data' if averages.get(s.id) is None else 'top' if averages[s.id] >= TOP_PERFORMER
                    else 'average' if averages[s.id] >= LOW_PERFORMER else 'low' for s in students)
    now = fields.Datetime.now()
    return {
        'summary': {'students': len(students), 'reports_generated': 'real_time',
                    'reports_generated_label': 'Real-Time', 'last_updated': date_str(now)},
        'generated_on': date_str(now),
        'date_from': date_str(date_from),
        'date_to': date_str(date_to),
        'teacher': ref(teacher),
        'class': ref(section.course_id),
        'section': ref(section),
        'section_label': section_label(section),
        'subject': ref(subject),
        'attendance': {
            'sessions': env['op.session'].sudo().search_count(session_domain),
            'marked': marked,
            'present': totals.get('present', 0),
            'absent': totals.get('absent', 0),
            'late': totals.get('late', 0),
            'excused': totals.get('excused', 0),
            'present_pct': rate,
            'absent_pct': pct(totals.get('absent', 0), marked),
            'late_pct': pct(totals.get('late', 0), marked),
            'average_pct': mean(rates),
            'highest_pct': max(rates) if rates else None,
            'lowest_pct': min(rates) if rates else None,
        },
        'assignments': homework_stats(env, _homework(env, section, subject, date_from, date_to, False)),
        'exams': dict(_results(tests),
                      online_tests=len({r['res_id'] for r in tests if r['kind'] == 'online_test'}),
                      exams=len({r['res_id'] for r in tests if r['kind'] == 'exam'}),
                      conducted=len({(r['res_model'], r['res_id']) for r in tests}),
                      improvement_trend=_assessment_trend(tests)),
        'projects': {
            'total': project_stats['total'],
            'submitted': project_stats['submitted'],
            'pending': project_stats['pending'],
            'to_review': project_stats['to_review'],
            'average_pct': project_stats['average_pct'],
            'expected': project_stats['expected'],
            'evaluated': project_stats['submitted'] - project_stats['to_review'],
        },
        'overall': {
            'students': len(students),
            'average_pct': overall_avg,
            'grade': grade_of(env, overall_avg, scale),
            'grade_distribution': _distribution(env, averages, scale),
            # The coloured bar: top (green) / average (amber) / low (red).
            'bands': {key: bands.get(key, 0) for key in ('top', 'average', 'low', 'no_data')},
            'top': [{'student': ref(s), 'average_pct': value} for value, s in ranked[:5]],
            'needs_attention': sorted(attention, key=lambda a: (a['average_pct'] is None, a['average_pct'] or 0))[:10],
        },
    }


def _performance(env, section, subject, date_from, date_to):
    students = section_students(env, section)
    counts = attendance_counts(env, section, subject or None, date_from, date_to)
    rows = score_rows(env, section, subject or None, date_from, date_to, students=students)
    averages = student_averages(rows)
    scale = env['bxi.grade.scale'].sudo()._bxi_scale()
    rates = {s.id: attendance_rate(counts.get(s.id, Counter())) for s in students}
    return students, rows, averages, rates, scale


class BxiApiSupportTeacherReportsController(http.Controller):

    # -- Instant Report -------------------------------------------------------

    @http.route('/api/v1/teacher/reports/instant', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    @teacher_permission('reports')
    def instant(self, **kwargs):
        """?section_id (required), ?subject_id, ?date_from / ?date_to
        (default: this academic year to today): attendance, assignments,
        exams & tests, projects and overall (average, grade, grade
        distribution, top performers, students needing attention)."""
        env = request.env
        teacher, _staff, section, subject, date_from, date_to, error = _scope(env, kwargs)
        if error:
            return error
        return api_response(instant_report(env, teacher, section, subject, date_from, date_to))

    @http.route('/api/v1/teacher/reports/instant/pdf', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    @teacher_permission('reports')
    def instant_pdf(self, **kwargs):
        """The Instant Report as a PDF (same query)."""
        env = request.env
        teacher, _staff, section, subject, date_from, date_to, error = _scope(env, kwargs)
        if error:
            return error
        report = instant_report(env, teacher, section, subject, date_from, date_to)
        pdf, _type = env['ir.actions.report'].sudo()._render_qweb_pdf(
            'bxi_teacher_workspace.action_report_instant', section.ids, data={'report': report})
        name = 'Instant Report - %s %s.pdf' % (section.course_id.name or '', section.name or '')
        return api_file_response(pdf, name.replace('/', '-'))

    @http.route('/api/v1/teacher/reports/instant/attendance-monthly', type='http', auth='public', methods=['GET'],
                csrf=False)
    @require_auth
    @teacher_permission('reports')
    def attendance_monthly(self, **kwargs):
        """Attendance by month for the section (and subject): the class's
        totals per month and each student's % per month."""
        env = request.env
        _teacher, _staff, section, subject, date_from, date_to, error = _scope(env, kwargs)
        if error:
            return error
        months, per_student = _attendance_months(env, section, subject, date_from, date_to)
        keys = sorted(months)
        students = section_students(env, section)
        return api_response({
            'section': ref(section), 'subject': ref(subject),
            'date_from': date_str(date_from), 'date_to': date_str(date_to),
            'months': [dict({k: months[m].get(k, 0) for k in ('present', 'absent', 'late', 'excused')},
                            month=m, marked=sum(months[m].values()), present_pct=attendance_rate(months[m]))
                       for m in keys],
            'students': [{
                'student': ref(s),
                'months': {m: attendance_rate(per_student[s.id][m]) for m in keys},
                'overall_pct': attendance_rate(sum(per_student[s.id].values(), Counter())),
            } for s in students],
        })

    @http.route('/api/v1/teacher/reports/instant/assignment-wise', type='http', auth='public', methods=['GET'],
                csrf=False)
    @require_auth
    @teacher_permission('reports')
    def assignment_wise(self, **kwargs):
        """Each homework and project due in the range: hand-in figures and
        average score."""
        env = request.env
        _teacher, _staff, section, subject, date_from, date_to, error = _scope(env, kwargs)
        if error:
            return error
        assignments = _homework(env, section, subject, date_from, date_to, False) | _homework(
            env, section, subject, date_from, date_to, True)
        return api_response({
            'section': ref(section), 'subject': ref(subject),
            'date_from': date_str(date_from), 'date_to': date_str(date_to),
            'assignments': [dict(homework_stats(env, a), id=a.id, name=a.name, is_project=a.bxi_is_project,
                                 subject=ref(a.subject_id), due=date_str(a.submission_date), max_marks=a.marks)
                            for a in assignments.sorted('submission_date')],
        })

    @http.route('/api/v1/teacher/reports/instant/subject-analysis', type='http', auth='public', methods=['GET'],
                csrf=False)
    @require_auth
    @teacher_permission('reports')
    def subject_analysis(self, **kwargs):
        """The section by subject: the subjects the teacher takes there
        (coordinators: every subject with marks or attendance), each with
        average score, grade, attendance % and how many pieces of work."""
        env = request.env
        teacher, staff, section, _subject, date_from, date_to, error = _scope(env, dict(kwargs, subject_id=None))
        if error:
            return error
        rows = score_rows(env, section, None, date_from, date_to)
        if teacher:
            subjects = env['op.subject'].sudo().browse(sorted({s.id for b, s in teaching_pairs(env, teacher)
                                                               if b == section}))
        else:
            subjects = env['op.subject']
        if staff and not subjects:
            subjects = env['op.subject'].sudo().browse(sorted({r['subject_id'] for r in rows if r['subject_id']}))
        scale = env['bxi.grade.scale'].sudo()._bxi_scale()
        result = []
        for subject in subjects:
            mine = [r for r in rows if r['subject_id'] == subject.id]
            _totals, rate = overall_attendance(attendance_counts(env, section, subject, date_from, date_to))
            average = mean(list(student_averages(mine).values()))
            result.append({
                'subject': ref(subject),
                'average_pct': average,
                'grade': grade_of(env, average, scale),
                'attendance_pct': rate,
                'pieces_of_work': len({(r['res_model'], r['res_id']) for r in mine}),
                'by_kind': {kind: mean([r['pct'] for r in mine if r['kind'] == kind])
                            for kind in ('homework', 'project', 'online_test', 'exam')},
            })
        return api_response({'section': ref(section), 'date_from': date_str(date_from), 'date_to': date_str(date_to),
                             'subjects': result})

    # -- Exam Management --------------------------------------------------------

    def _exam_scope(self, env, kwargs):
        teacher, staff, error = teacher_scope(env, kwargs, required=False)
        if error:
            return None, None, None, None, error
        section, subject, error = section_filters(env, kwargs, teacher, staff, need_section=False)
        if error:
            return None, None, None, None, error
        return teacher, staff, section, subject, None

    @staticmethod
    def _exam_status(exam, now):
        if exam.state == 'cancel':
            return 'cancelled'
        if exam.state in ('result_updated', 'done'):
            return 'evaluated'
        if exam.state == 'held' or exam.end_time <= now:
            return 'to_evaluate'
        if exam.start_time <= now:
            return 'ongoing'
        return 'upcoming'

    @staticmethod
    def _test_status(session, today):
        if session.state == 'cancelled':
            return 'cancelled'
        submissions = session.submission_ids
        if submissions.filtered(lambda s: s.status == 'submitted'):
            return 'to_evaluate'
        if session.state == 'completed' or (session.exam_date < today and submissions):
            return 'evaluated'
        if session.exam_date == today:
            return 'ongoing'
        return 'upcoming' if session.exam_date > today else 'evaluated'

    @http.route('/api/v1/teacher/exam-management', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def exam_management(self, **kwargs):
        """The teacher's exams (papers they are responsible for, or in the
        sections and subjects they teach) and online tests: the overview
        counts and the list with each one's status (upcoming, ongoing,
        to_evaluate, evaluated, cancelled) and how many are evaluated.
        ?section_id, ?subject_id, ?status."""
        env = request.env
        status = kwargs.get('status')
        if status and status not in EXAM_STATUSES:
            return api_error('status must be one of %s.' % ', '.join(EXAM_STATUSES), status=400,
                             code='invalid_status')
        teacher, staff, section, subject, error = self._exam_scope(env, kwargs)
        if error:
            return error
        now = fields.Datetime.now()
        today = fields.Date.context_today(env.user)
        domain = []
        if section:
            domain.append(('batch_id', '=', section.id))
        if subject:
            domain.append(('subject_id', '=', subject.id))
        Exam = env['op.exam'].sudo()
        exams = Exam.search(domain, order='start_time desc')
        if teacher:
            pairs = {(b.id, s.id) for b, s in teaching_pairs(env, teacher)}
            exams = exams.filtered(lambda e: teacher in e.responsible_id or (e.batch_id.id, e.subject_id.id) in pairs)
        items = []
        for exam in exams:
            attendees = exam.attendees_line
            evaluated = len(attendees) if exam.state in ('result_updated', 'done') else 0
            items.append({
                'kind': 'exam', 'id': exam.id, 'name': exam.name, 'exam_code': exam.exam_code,
                'exam_type': ref(exam.session_id.exam_type), 'subject': ref(exam.subject_id),
                'class': ref(exam.course_id), 'section': ref(exam.batch_id),
                'start_datetime': date_str(exam.start_time), 'end_datetime': date_str(exam.end_time),
                'total_marks': exam.total_marks, 'passing_marks': exam.min_marks,
                'students': len(attendees), 'evaluated': evaluated, 'pending': len(attendees) - evaluated,
                'status': self._exam_status(exam, now), 'state': exam.state,
                'mode': 'written', 'date': date_str(exam.start_time),
            })
        test_domain = [('teacher_id', '=', teacher.id)] if teacher else []
        if section:
            test_domain.append(('class_id', '=', section.course_id.id))
        if subject:
            test_domain.append(('exam_id.subject_id', '=', subject.id))
        section_ids = set(section_students(env, section).ids) if section else None
        for session in env['bxi.assessment.session'].sudo().search(test_domain, order='exam_date desc'):
            students = session.student_ids if section_ids is None else session.student_ids.filtered(
                lambda s: s.id in section_ids)
            if not students:
                continue
            submissions = session.submission_ids.filtered(lambda s: s.student_id in students)
            evaluated = len(submissions.filtered(lambda s: s.status in ('auto_graded', 'reviewed')))
            items.append({
                'kind': 'online_test', 'id': session.id, 'name': session.exam_id.name, 'exam_code': None,
                'exam_type': None, 'subject': ref(session.exam_id.subject_id), 'class': ref(session.class_id),
                'section': ref(section) if section else None, 'start_datetime': date_str(session.exam_date),
                'end_datetime': None, 'total_marks': session.total_marks, 'passing_marks': None,
                'students': len(students), 'evaluated': evaluated, 'pending': len(students) - evaluated,
                'status': self._test_status(session, today), 'state': session.state,
                'mode': 'online', 'date': date_str(session.exam_date),
            })
        for item in items:
            item['status_label'] = EXAM_STATUS_LABELS[item['status']]
        overview = Counter(item['status'] for item in items)
        if status:
            items = [i for i in items if i['status'] == status]
        items.sort(key=lambda i: i['start_datetime'] or '', reverse=True)
        return api_response({
            'overview': {'total': sum(overview.values()), 'upcoming': overview['upcoming'],
                         'ongoing': overview['ongoing'], 'to_evaluate': overview['to_evaluate'],
                         'evaluated': overview['evaluated'], 'cancelled': overview['cancelled'],
                         # The screen's Exam Overview: Completed and Pending Evaluation.
                         'completed': overview['evaluated'], 'pending_evaluation': overview['to_evaluate']},
            'exams': items,
        })

    @http.route('/api/v1/teacher/exam-management/exams/<int:exam_id>', type='http', auth='public',
                methods=['GET'], csrf=False)
    @require_auth
    def exam_detail(self, exam_id, **kwargs):
        """One paper: details, syllabus covered (the exam schedule's
        chapters in this subject), each student's marks, grade and whether
        evaluated, the result summary and the trend against the section's
        earlier papers in the subject. Marks are entered with POST
        /api/v1/exams/<id>/marks."""
        env = request.env
        teacher, staff, _error = teacher_scope(env, kwargs, required=False)
        if _error:
            return _error
        exam = env['op.exam'].sudo().browse(exam_id).exists()
        if not exam:
            return api_error('Exam not found.', status=404, code='not_found')
        if not staff and not (teacher in exam.responsible_id or teaches(env, teacher, exam.batch_id, exam.subject_id)):
            return forbidden('Not authorized for this exam.')
        now = fields.Datetime.now()
        scale = env['bxi.grade.scale'].sudo()._bxi_scale()
        evaluated = exam.state in ('result_updated', 'done')
        enrollments = running_enrollments(env, exam.attendees_line.student_id)
        students, present = [], []
        for attendee in exam.attendees_line.sorted(lambda a: (
                str(enrollments.get(a.student_id.id) and enrollments[a.student_id.id].roll_number or '').zfill(6),
                a.student_id.name)):
            share = pct(attendee.marks, exam.total_marks) if attendee.status == 'present' else None
            if attendee.status == 'present' and evaluated:
                present.append(attendee)
            students.append({
                'student': ref(attendee.student_id),
                'roll_number': enrollments.get(attendee.student_id.id) and enrollments[
                    attendee.student_id.id].roll_number or None,
                'status': attendee.status,
                'evaluation_label': 'Evaluated' if evaluated else 'Pending',
                'total_marks': exam.total_marks,
                'marks': attendee.marks if evaluated or attendee.marks else None,
                'pct': share if evaluated else None,
                'grade': grade_of(env, share, scale) if evaluated and share is not None else None,
                'passed': (attendee.marks >= exam.min_marks) if evaluated and attendee.status == 'present' else None,
                'evaluated': evaluated,
                'note': attendee.note or None,
            })
        # Students of the section without a marks line yet (lines are made
        # when marks are entered) are listed as not evaluated.
        unmarked = section_students(env, exam.batch_id) - exam.attendees_line.student_id
        more = running_enrollments(env, unmarked)
        for student in unmarked:
            students.append({
                'student': ref(student),
                'roll_number': more.get(student.id) and more[student.id].roll_number or None,
                'status': None, 'marks': None, 'pct': None, 'grade': None, 'passed': None,
                'evaluated': False, 'note': None, 'evaluation_label': 'Pending', 'total_marks': exam.total_marks,
            })
        marks = [a.marks for a in present]
        schedule = exam.session_id.bxi_schedule_id
        chapters = schedule.chapter_ids.filtered(lambda c: c.subject_id == exam.subject_id) if schedule else []
        earlier = env['op.exam'].sudo().search([
            ('batch_id', '=', exam.batch_id.id), ('subject_id', '=', exam.subject_id.id), ('id', '!=', exam.id),
            ('state', 'in', ('result_updated', 'done')), ('start_time', '<', exam.start_time)],
            order='start_time desc', limit=5)
        trend = [{
            'id': e.id, 'name': e.name, 'date': date_str(e.start_time),
            'average_pct': mean([pct(a.marks, e.total_marks) for a in e.attendees_line if a.status == 'present']),
        } for e in earlier.sorted('start_time')]
        average_pct = mean([pct(m, exam.total_marks) for m in marks])
        previous = trend[-1]['average_pct'] if trend else None
        return api_response({
            'exam': {
                'id': exam.id, 'name': exam.name, 'exam_code': exam.exam_code,
                'exam_type': ref(exam.session_id.exam_type), 'session': ref(exam.session_id),
                'subject': ref(exam.subject_id), 'class': ref(exam.course_id), 'section': ref(exam.batch_id),
                'start_datetime': date_str(exam.start_time), 'end_datetime': date_str(exam.end_time),
                'total_marks': exam.total_marks, 'passing_marks': exam.min_marks, 'state': exam.state,
                'status': self._exam_status(exam, now), 'note': exam.note or None,
                'status_label': EXAM_STATUS_LABELS[self._exam_status(exam, now)],
                'can_enter_marks': exam.state in ('held', 'result_updated'),
                'mode': 'written', 'mode_label': 'Written',
                'duration_minutes': int((exam.end_time - exam.start_time).total_seconds() // 60)
                if exam.start_time and exam.end_time else None,
            },
            'syllabus_covered': [{'id': c.id, 'name': c.display_name} for c in chapters],
            'syllabus_label': _syllabus_label(chapters) if chapters else None,
            'evaluation': {'students': len(students), 'evaluated': len([s for s in students if s['evaluated']]),
                           'pending': len([s for s in students if not s['evaluated']]),
                           'absent': len([s for s in students if s['status'] == 'absent'])},
            'result_summary': {
                'average_marks': round(sum(marks) / len(marks), 1) if marks else None,
                'average_pct': average_pct,
                'highest': max(marks) if marks else None,
                'lowest': min(marks) if marks else None,
                'passed': len([m for m in marks if m >= exam.min_marks]),
                'failed': len([m for m in marks if m < exam.min_marks]),
                'pass_rate': pct(len([m for m in marks if m >= exam.min_marks]), len(marks)),
                'grade_distribution': _distribution(env, {i: s['pct'] for i, s in enumerate(students)
                                                          if s['pct'] is not None}, scale),
            } if evaluated else None,
            'trend': {
                'previous': trend,
                'change_pct': round(average_pct - previous, 1) if average_pct is not None and previous is not None
                else None,
                # Performance Trend: this paper's average against the last one.
                'performance': _trend_dict(average_pct, previous),
            },
            'students': students,
        })

    @http.route('/api/v1/teacher/exam-management/online-tests/<int:session_id>', type='http', auth='public',
                methods=['GET'], csrf=False)
    @require_auth
    def online_test_detail(self, session_id, **kwargs):
        """One online test: each student's status, score and grade, and the
        result summary. ?section_id narrows it to one section."""
        env = request.env
        teacher, staff, error = teacher_scope(env, kwargs, required=False)
        if error:
            return error
        session = env['bxi.assessment.session'].sudo().browse(session_id).exists()
        if not session:
            return api_error('Online test not found.', status=404, code='not_found')
        if not staff and session.teacher_id != teacher:
            return forbidden('Not authorized for this test.')
        section, error = resolve_record(env, 'op.batch', kwargs.get('section_id'), 'section_id')
        if error:
            return error
        students = session.student_ids
        if section:
            students &= section_students(env, section)
        scale = env['bxi.grade.scale'].sudo()._bxi_scale()
        by_student = {s.student_id.id: s for s in session.submission_ids}
        rows, scores = [], []
        for student in students.sorted('name'):
            submission = by_student.get(student.id)
            graded = bool(submission and submission.status in ('auto_graded', 'reviewed') and submission.max_score)
            share = pct(submission.total_score, submission.max_score) if graded else None
            if graded:
                scores.append(share)
            rows.append({'student': ref(student), 'submission_id': submission.id if submission else None,
                         'status': submission.status if submission else 'not_submitted',
                         'score': submission.total_score if graded else None, 'pct': share,
                         'grade': grade_of(env, share, scale) if graded else None})
        return api_response({
            'test': {'id': session.id, 'name': session.exam_id.name, 'exam_id': session.exam_id.id,
                     'subject': ref(session.exam_id.subject_id), 'class': ref(session.class_id),
                     'date': date_str(session.exam_date), 'total_marks': session.total_marks,
                     'state': session.state, 'status': self._test_status(session, fields.Date.context_today(env.user)),
                     'mode': 'online', 'mode_label': 'Online',
                     'duration_minutes': session.exam_id.duration or None,
                     'chapters': [{'id': c.id, 'name': c.display_name} for c in session.exam_id.chapter_ids]},
            'result_summary': dict(
                average_pct=mean(scores), highest_pct=max(scores) if scores else None,
                lowest_pct=min(scores) if scores else None,
                submitted=len([r for r in rows if r['status'] != 'not_submitted']),
                to_review=len([r for r in rows if r['status'] == 'submitted']), students=len(rows)),
            'students': rows,
        })

    # -- Performance / Data Driven ----------------------------------------------

    @http.route('/api/v1/teacher/performance', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    @teacher_permission('reports')
    def performance(self, **kwargs):
        """?section_id (required), ?subject_id, ?date_from / ?date_to: the
        cards (students, average score, attendance, syllabus done), top /
        average / low performers, strong and commonly missed topics (from
        online test answers, by chapter), attendance impact, the monthly
        trend and suggestions."""
        env = request.env
        _teacher, _staff, section, subject, date_from, date_to, error = _scope(env, kwargs)
        if error:
            return error
        students, rows, averages, rates, scale = _performance(env, section, subject, date_from, date_to)
        bands = {'top': [], 'average': [], 'low': [], 'no_data': []}
        for student in students:
            value = averages.get(student.id)
            band = 'no_data' if value is None else 'top' if value >= TOP_PERFORMER else (
                'average' if value >= LOW_PERFORMER else 'low')
            bands[band].append({'student': ref(student), 'average_pct': value, 'attendance_pct': rates[student.id]})
        for key in ('top', 'average'):
            bands[key].sort(key=lambda r: -r['average_pct'])
        bands['low'].sort(key=lambda r: r['average_pct'])
        topics = topic_scores(env, section, subject or None, date_from, date_to)
        impact = []
        for key, label, low, high in ATTENDANCE_BANDS:
            ids = [s.id for s in students if rates[s.id] is not None and low <= rates[s.id] < high]
            impact.append({'band': key, 'label': label, 'students': len(ids),
                           'average_pct': mean([averages.get(i) for i in ids])})
        progress = env['bxi.syllabus.progress'].sudo().search([('batch_id', '=', section.id)]
                                                              + ([('subject_id', '=', subject.id)] if subject else []))
        delayed = progress.filtered(lambda r: r.status == 'delayed')
        today = fields.Date.context_today(env.user)
        trend = []
        for back in range(TREND_MONTHS - 1, -1, -1):
            month = today.replace(day=1)
            for _i in range(back):
                month = (month - timedelta(days=1)).replace(day=1)
            key = month.strftime('%Y-%m')
            trend.append({'month': key, 'average_pct': mean([r['pct'] for r in rows
                                                             if r['date'] and r['date'].strftime('%Y-%m') == key])})
        class_avg = mean([averages.get(s.id) for s in students])
        _totals, attendance = overall_attendance(attendance_counts(env, section, subject or None, date_from, date_to))
        with_data = [r for r in trend if r['average_pct'] is not None]
        performance_trend = _trend_dict(with_data[-1]['average_pct'] if with_data else None,
                                        with_data[-2]['average_pct'] if len(with_data) > 1 else None)
        best, worst = _best_and_worst(rows)
        months, _per_student = _attendance_months(env, section, subject, date_from, date_to)
        syllabus = _syllabus(env, section, subject)
        low_attendance = [s for s in students if rates[s.id] is not None and rates[s.id] < LOW_ATTENDANCE]
        to_review = env['op.assignment.sub.line'].sudo().search_count([
            ('assignment_id.batch_id', '=', section.id), ('state', '=', 'submit')]
            + ([('assignment_id.subject_id', '=', subject.id)] if subject else []))
        missed = [t for t in topics if t['pct'] < MISSED_TOPIC]
        suggestions = []
        if bands['low']:
            suggestions.append({'type': 'remedial', 'text': '%d student(s) are below %d%%: plan a remedial session '
                                'or extra practice.' % (len(bands['low']), LOW_PERFORMER)})
        for topic in missed[:3]:
            suggestions.append({'type': 'revise_topic', 'text': 'Revise "%s": the class scored %s%% on it.'
                                % (topic['topic'], topic['pct'])})
        if low_attendance:
            suggestions.append({'type': 'attendance', 'text': '%d student(s) have attendance below %d%%: talk to '
                                'their parents.' % (len(low_attendance), LOW_ATTENDANCE)})
        if delayed:
            suggestions.append({'type': 'syllabus', 'text': '%d chapter(s) are behind schedule: see the Academic '
                                'Planner.' % len(delayed)})
        if to_review:
            suggestions.append({'type': 'review', 'text': '%d hand-in(s) are waiting for your review.' % to_review})
        if class_avg is not None and class_avg >= TOP_PERFORMER:
            suggestions.append({'type': 'enrichment', 'text': 'The class is doing well: consider enrichment or '
                                'project work.'})
        observations = []
        for topic in sorted(missed, key=lambda t: t['pct'])[:2]:
            observations.append('Lower scores in %s (%s%%)' % (topic['topic'], topic['pct']))
        regular = [i for i in impact if i['band'] != 'below_75' and i['average_pct'] is not None]
        irregular = next((i for i in impact if i['band'] == 'below_75' and i['average_pct'] is not None), None)
        if irregular and regular and mean([i['average_pct'] for i in regular]) - irregular['average_pct'] > 10:
            observations.append('Attendance impacts assessment results: students below %d%% attendance average '
                                '%s%%' % (LOW_ATTENDANCE, irregular['average_pct']))
        if bands['low']:
            observations.append('%d student(s) need support' % len(bands['low']))
        if syllabus['delayed']:
            observations.append('%d chapter(s) behind schedule' % len(syllabus['delayed']))
        return api_response({
            'section': ref(section), 'class': ref(section.course_id), 'subject': ref(subject),
            'section_label': section_label(section),
            'date_from': date_str(date_from), 'date_to': date_str(date_to),
            'insights': {
                'top_performers': len(bands['top']), 'average_performers': len(bands['average']),
                'low_performers': len(bands['low']), 'needing_support': len(bands['low']),
                'performance_trend': performance_trend,
                'highest': best, 'lowest': worst,
            },
            'assessment_analysis': {
                'conducted': len({(r['res_model'], r['res_id']) for r in rows if r['kind'] in ('online_test', 'exam')}),
                'all_work': len({(r['res_model'], r['res_id']) for r in rows}),
                'highest': _best_and_worst([r for r in rows if r['kind'] in ('online_test', 'exam')])[0],
                'lowest': _best_and_worst([r for r in rows if r['kind'] in ('online_test', 'exam')])[1],
            },
            'attendance_insights': {
                'regular': len([s for s in students if rates[s.id] is not None and rates[s.id] >= LOW_ATTENDANCE]),
                'irregular': len(low_attendance),
                'no_data': len([s for s in students if rates[s.id] is None]),
                'monthly_trend': _monthly_trend(months),
            },
            'syllabus': syllabus,
            'observations': observations,
            'cards': {
                'students': len(students),
                'average_pct': class_avg,
                'average_grade': grade_of(env, class_avg, scale),
                'attendance_pct': attendance,
                'syllabus_pct': pct(len(progress.filtered(lambda r: r.state == 'done')), len(progress)),
                'assessments': len({(r['res_model'], r['res_id']) for r in rows}),
            },
            'performers': {key: {'count': len(value), 'students': value[:5]} for key, value in bands.items()},
            'topics': {
                'strong': [t for t in topics if t['pct'] >= STRONG_TOPIC][:5],
                'commonly_missed': sorted(missed, key=lambda t: t['pct'])[:5],
            },
            'attendance_impact': impact,
            'trend': trend,
            'grade_distribution': _distribution(env, averages, scale),
            'suggestions': suggestions,
        })

    @http.route('/api/v1/teacher/performance/students', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    @teacher_permission('reports')
    def performance_students(self, **kwargs):
        """View Student-wise Details: each student's attendance, average and
        grade, the average per kind of work, the band and whether they are
        improving (the latest two results against the earlier ones).
        ?sort=average|attendance|name, ?band=top|average|low|no_data."""
        env = request.env
        _teacher, _staff, section, subject, date_from, date_to, error = _scope(env, kwargs)
        if error:
            return error
        students, rows, averages, rates, scale = _performance(env, section, subject, date_from, date_to)
        enrollments = running_enrollments(env, students)
        by_student = defaultdict(list)
        for row in rows:
            by_student[row['student_id']].append(row)
        result = []
        for student in students:
            mine = sorted(by_student.get(student.id, []), key=lambda r: r['date'])
            value = averages.get(student.id)
            recent, earlier = mine[-2:], mine[:-2]
            change = None
            if recent and earlier:
                change = round(mean([r['pct'] for r in recent]) - mean([r['pct'] for r in earlier]), 1)
            result.append({
                'student': ref(student),
                'roll_number': enrollments.get(student.id) and enrollments[student.id].roll_number or None,
                'attendance_pct': rates[student.id],
                'average_pct': value,
                'grade': grade_of(env, value, scale),
                'band': 'no_data' if value is None else 'top' if value >= TOP_PERFORMER else (
                    'average' if value >= LOW_PERFORMER else 'low'),
                'by_kind': {kind: mean([r['pct'] for r in mine if r['kind'] == kind])
                            for kind in ('homework', 'project', 'online_test', 'exam')},
                'results': len(mine),
                'trend': None if change is None else ('improving' if change > 2 else (
                    'declining' if change < -2 else 'steady')),
                'trend_change_pct': change,
            })
        band = kwargs.get('band')
        if band:
            if band not in ('top', 'average', 'low', 'no_data'):
                return api_error('band must be top, average, low or no_data.', status=400, code='invalid_band')
            result = [r for r in result if r['band'] == band]
        sort = kwargs.get('sort') or 'average'
        keys = {'average': lambda r: (r['average_pct'] is None, -(r['average_pct'] or 0)),
                'attendance': lambda r: (r['attendance_pct'] is None, -(r['attendance_pct'] or 0)),
                'name': lambda r: r['student']['name'] or ''}
        if sort not in keys:
            return api_error('sort must be average, attendance or name.', status=400, code='invalid_sort')
        result.sort(key=keys[sort])
        return api_response({'section': ref(section), 'subject': ref(subject), 'students': result})
