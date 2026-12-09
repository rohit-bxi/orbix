# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""Shared figures for the teacher app's screens: who the teacher is, which
sections and subjects they teach, and each student's attendance and
scores (homework, projects, online tests and exams) in one of them."""
from collections import Counter, defaultdict
from datetime import timedelta

from odoo import fields

from odoo.addons.bxi_api.controllers.auth import api_error

from .common import get_own_faculty, parse_date, ref, resolve_record
from .planner import _is_staff, _teacher_pairs

GRADED_TEST_STATES = ('auto_graded', 'reviewed')
MARKED_EXAM_STATES = ('result_updated', 'done')
STRONG_TOPIC = 75.0
MISSED_TOPIC = 50.0
TOP_PERFORMER = 75.0
# An online test has no pass mark of its own: the board pass mark.
TEST_PASS_PCT = 33.0
LOW_PERFORMER = 50.0


def mean(values):
    values = [v for v in values if v is not None]
    return round(sum(values) / len(values), 1) if values else None


def pct(part, whole):
    return round(100.0 * part / whole, 1) if whole else None


def forbidden(message='You do not teach this class and subject.'):
    return api_error(message, status=403, code='forbidden')


def teacher_scope(env, kwargs, required=True):
    """(teacher, staff, error): the caller's own teacher record, or - for
    coordinators and the office - ?teacher_id. `required`: a staff caller
    without ?teacher_id gets 400 missing_teacher_id."""
    staff = _is_staff(env.user)
    own = get_own_faculty(env)
    if kwargs.get('teacher_id'):
        teacher, error = resolve_record(env, 'op.faculty', kwargs['teacher_id'], 'teacher_id')
        if error:
            return None, staff, error
        if not staff and teacher != own:
            return None, staff, forbidden('A teacher sees only their own screens.')
        return teacher, staff, None
    if own:
        return own, staff, None
    if staff:
        if required:
            return None, staff, api_error('teacher_id is required.', status=400, code='missing_teacher_id')
        return env['op.faculty'], staff, None
    return None, staff, api_error('No teacher profile is linked to this account.', status=403, code='not_a_teacher')


def teaching_pairs(env, teacher):
    """[(section, subject)] the teacher teaches, sorted by class and section."""
    if not teacher:
        return []
    pairs = _teacher_pairs(env, teacher)
    batches = env['op.batch'].sudo().browse({b for b, _s in pairs})
    subjects = env['op.subject'].sudo().browse({s for _b, s in pairs})
    by_batch = {b.id: b for b in batches}
    by_subject = {s.id: s for s in subjects}
    result = [(by_batch[b], by_subject[s]) for b, s in pairs if b in by_batch and s in by_subject]
    return sorted(result, key=lambda p: (p[0].course_id.name or '', p[0].name or '', p[1].name or ''))


def teacher_sections(env, teacher):
    """The sections a teacher takes a subject in or is class teacher of."""
    Batch = env['op.batch'].sudo()
    if not teacher:
        return Batch
    return Batch.browse({batch.id for batch, _subject in teaching_pairs(env, teacher)}) | \
        Batch.search([('class_teacher_id', '=', teacher.id)])


def teaches(env, teacher, batch, subject=None):
    """Whether the teacher takes this section (and subject), or is its class
    teacher."""
    if not teacher:
        return False
    if subject is None and batch.class_teacher_id == teacher:
        return True
    pairs = _teacher_pairs(env, teacher)
    if subject is None:
        return any(b == batch.id for b, _s in pairs)
    return (batch.id, subject.id) in pairs


def section_filters(env, kwargs, teacher, staff, need_section=True):
    """(section, subject, error) from ?section_id (or batch_id) and
    ?subject_id, checked against what the teacher teaches."""
    section, error = resolve_record(env, 'op.batch', kwargs.get('section_id') or kwargs.get('batch_id'),
                                    'section_id')
    if error:
        return None, None, error
    subject, error = resolve_record(env, 'op.subject', kwargs.get('subject_id'), 'subject_id')
    if error:
        return None, None, error
    if need_section and not section:
        return None, None, api_error('section_id is required.', status=400, code='missing_section_id')
    if section and not staff and not teaches(env, teacher, section, subject or None):
        return None, None, forbidden()
    return section, subject or env['op.subject'], None


def date_range(env, kwargs, default_days=None):
    """(date_from, date_to, error): ?date_from / ?date_to, by default the
    current academic year up to today (or the last `default_days`)."""
    today = fields.Date.context_today(env.user)
    date_from, error = parse_date(kwargs.get('date_from'), 'date_from') if kwargs.get('date_from') else (None, None)
    if error:
        return None, None, error
    date_to, error = parse_date(kwargs.get('date_to'), 'date_to') if kwargs.get('date_to') else (None, None)
    if error:
        return None, None, error
    date_to = date_to or today
    if not date_from:
        if default_days:
            date_from = date_to - timedelta(days=default_days - 1)
        else:
            year = env['bxi.syllabus.chapter'].sudo()._default_academic_year()
            date_from = year.start_date if year and year.start_date <= date_to else date_to - timedelta(days=364)
    if date_from > date_to:
        return None, None, api_error('date_from must be on or before date_to.', status=400, code='invalid_date_range')
    return date_from, date_to, None


def section_students(env, batch):
    return env['op.student.course'].sudo().search([
        ('batch_id', 'in', batch.ids), ('state', '=', 'running')], order='roll_number, id').student_id


def _utc_bounds(env, date_from, date_to):
    return env['bxi.academic.planner'].sudo()._utc_bounds(date_from, date_to)


def attendance_counts(env, batches, subject=None, date_from=None, date_to=None, faculty=None):
    """{student id: Counter(status)} of the marked periods."""
    domain = [('session_id.batch_id', 'in', batches.ids), ('status', '!=', False), ('student_id', '!=', False)]
    if subject:
        domain.append(('session_id.subject_id', '=', subject.id))
    if faculty:
        domain.append(('session_id.faculty_id', '=', faculty.id))
    if date_from:
        domain.append(('session_id.session_date', '>=', date_from))
    if date_to:
        domain.append(('session_id.session_date', '<=', date_to))
    counts = defaultdict(Counter)
    for attendance in env['hr.attendance'].sudo().search(domain):
        counts[attendance.student_id.id][attendance.status] += 1
    return counts


def attendance_rate(counter):
    """Present out of all marked periods (the admin attendance screens'
    rule), or None when nothing was marked."""
    return pct(counter.get('present', 0), sum(counter.values()))


def overall_attendance(counts):
    total = Counter()
    for counter in counts.values():
        total.update(counter)
    return total, attendance_rate(total)


def score_rows(env, batch, subject=None, date_from=None, date_to=None, students=None):
    """Every marked piece of work in the section (and subject): [{student_id,
    kind (homework / project / online_test / exam), pct, passed (tests and
    exams only), date, title, subject_id, res_model, res_id, score, out_of}]."""
    students = students if students is not None else section_students(env, batch)
    rows = []

    def keep(day):
        return day and (not date_from or day >= date_from) and (not date_to or day <= date_to)

    domain = [('assignment_id.batch_id', '=', batch.id), ('state', '=', 'accept')]
    if subject:
        domain.append(('assignment_id.subject_id', '=', subject.id))
    for line in env['op.assignment.sub.line'].sudo().search(domain):
        assignment = line.assignment_id
        day = (assignment.submission_date or line.submission_date)
        day = day and fields.Datetime.context_timestamp(line, day).date()
        if assignment.marks and keep(day):
            rows.append({'student_id': line.student_id.id, 'kind': 'project' if assignment.bxi_is_project else 'homework',
                         'pct': round(100.0 * line.marks / assignment.marks, 1), 'passed': None, 'date': day,
                         'score': line.marks, 'out_of': assignment.marks,
                         'title': assignment.name,
                         'subject_id': assignment.subject_id.id, 'res_model': assignment._name, 'res_id': assignment.id})

    domain = [('session_id.class_id', '=', batch.course_id.id), ('status', 'in', GRADED_TEST_STATES),
              ('student_id', 'in', students.ids)]
    if subject:
        domain.append(('exam_id.subject_id', '=', subject.id))
    for submission in env['bxi.assessment.submission'].sudo().search(domain):
        day = submission.session_id.exam_date
        if submission.max_score and keep(day):
            score = round(100.0 * submission.total_score / submission.max_score, 1)
            rows.append({'student_id': submission.student_id.id, 'kind': 'online_test', 'pct': score,
                         'passed': score >= TEST_PASS_PCT, 'date': day,
                         'score': submission.total_score, 'out_of': submission.max_score,
                         'title': submission.exam_id.name, 'subject_id': submission.exam_id.subject_id.id,
                         'res_model': 'bxi.assessment.session', 'res_id': submission.session_id.id})

    domain = [('exam_id.batch_id', '=', batch.id), ('exam_id.state', 'in', MARKED_EXAM_STATES),
              ('status', '=', 'present')]
    if subject:
        domain.append(('exam_id.subject_id', '=', subject.id))
    for attendee in env['op.exam.attendees'].sudo().search(domain):
        exam = attendee.exam_id
        day = exam.start_time and fields.Datetime.context_timestamp(exam, exam.start_time).date()
        if exam.total_marks and keep(day):
            rows.append({'student_id': attendee.student_id.id, 'kind': 'exam',
                         'pct': round(100.0 * attendee.marks / exam.total_marks, 1),
                         'passed': attendee.marks >= exam.min_marks, 'date': day,
                         'score': attendee.marks, 'out_of': exam.total_marks,
                         'title': exam.name, 'subject_id': exam.subject_id.id, 'res_model': 'op.exam',
                         'res_id': exam.id})
    return rows


def student_averages(rows):
    by_student = defaultdict(list)
    for row in rows:
        by_student[row['student_id']].append(row['pct'])
    return {student_id: mean(values) for student_id, values in by_student.items()}


def grade_of(env, percent, scale=None):
    return env['bxi.grade.scale'].sudo()._bxi_letter(percent, scale) or None


def topic_scores(env, batch, subject=None, date_from=None, date_to=None):
    """[{topic, chapter, pct, answers}] from the online tests' marked
    answers: by the question's chapter, else the test's chapter or topic."""
    domain = [('submission_id.session_id.class_id', '=', batch.course_id.id),
              ('submission_id.status', 'in', GRADED_TEST_STATES),
              ('submission_id.student_id', 'in', section_students(env, batch).ids)]
    if subject:
        domain.append(('submission_id.exam_id.subject_id', '=', subject.id))
    if date_from:
        domain.append(('submission_id.session_id.exam_date', '>=', date_from))
    if date_to:
        domain.append(('submission_id.session_id.exam_date', '<=', date_to))
    totals = {}
    for answer in env['bxi.assessment.submission.answer'].sudo().search(domain):
        question = answer.question_id
        exam = answer.submission_id.exam_id
        chapter = question.chapter_id or exam.bxi_chapter_id or exam.chapter_ids[:1]
        key = ('chapter', chapter.id) if chapter else ('topic', exam.bxi_topic or exam.name)
        entry = totals.setdefault(key, {'topic': chapter.name if chapter else (exam.bxi_topic or exam.name),
                                        'chapter': ref(chapter), 'awarded': 0.0, 'marks': 0.0, 'answers': 0})
        entry['awarded'] += answer.awarded_marks
        entry['marks'] += answer.marks
        entry['answers'] += 1
    result = []
    for entry in totals.values():
        if entry['marks']:
            result.append({'topic': entry['topic'], 'chapter': entry['chapter'],
                           'pct': pct(entry['awarded'], entry['marks']), 'answers': entry['answers']})
    return sorted(result, key=lambda e: -e['pct'])


def homework_stats(env, assignments, now=None):
    """Hand-in figures for homework: expected, submitted, on time, late,
    pending (not handed in yet), to review and the average score."""
    now = now or fields.Datetime.now()
    stats = Counter()
    scores = []
    for assignment in assignments:
        lines = {line.student_id.id: line for line in assignment.assignment_sub_line}
        for student in assignment.allocation_ids:
            stats['expected'] += 1
            line = lines.get(student.id)
            if line and line.state in ('submit', 'accept', 'reject', 'change'):
                stats['submitted'] += 1
                stats['late' if line.bxi_is_late else 'on_time'] += 1
                if line.state == 'submit':
                    stats['to_review'] += 1
                if line.state == 'accept' and assignment.marks:
                    scores.append(100.0 * line.marks / assignment.marks)
            else:
                stats['pending'] += 1
    return {
        'total': len(assignments),
        'expected': stats['expected'],
        'submitted': stats['submitted'],
        'on_time': stats['on_time'],
        'late': stats['late'],
        'pending': stats['pending'],
        'to_review': stats['to_review'],
        'submission_rate': pct(stats['submitted'], stats['expected']),
        'average_pct': mean(scores),
    }
