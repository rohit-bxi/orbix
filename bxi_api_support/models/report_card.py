# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""The figures of the Academic Report Card, from published results only
(validated marksheet registers), for the screen and the PDF alike."""
from collections import defaultdict

from odoo import _, api, fields, models

# A percentile of a few classmates would give away their marks.
MIN_CLASS_FOR_PERCENTILE = 10
HONOR_ROLL_GPA = 3.5
TOP_PERCENTILE = 90
# A perfect week is not a perfect year.
MIN_PERIODS_FOR_PERFECT = 20
SCORE_LABELS = ((90, 'Excellent'), (75, 'Very Good'), (60, 'Good'), (40, 'Average'), (0, 'Needs Improvement'))


def _score_label(score):
    return next(label for minimum, label in SCORE_LABELS if score >= minimum) if score is not None else None


def _mean(values):
    values = [value for value in values if value is not None]
    return sum(values) / len(values) if values else None


def _rounded(value, digits=1):
    return round(value, digits) if value is not None else None


def _percentile(own, others):
    """Share of `others` below `own`."""
    return round(100.0 * len([o for o in others if o < own]) / len(others)) if others else None


class OpStudent(models.Model):
    _inherit = 'op.student'

    @api.model
    def _bxi_result_domain(self, year):
        domain = [('marksheet_line_id.marksheet_reg_id.state', '=', 'validated'),
                  ('marksheet_line_id.active', '=', True), ('marksheet_line_id.marksheet_reg_id.active', '=', True)]
        if year:
            domain += [('session_id.start_date', '>=', year.start_date), ('session_id.start_date', '<=', year.end_date)]
        return domain

    @api.model
    def _bxi_report_scores(self, lines):
        """{subject: percentage} of some result lines."""
        marks, totals = defaultdict(float), defaultdict(float)
        for line in lines:
            marks[line.exam_id.subject_id] += line.marks
            totals[line.exam_id.subject_id] += line.exam_id.total_marks
        return {subject: 100.0 * marks[subject] / totals[subject] for subject in marks if totals[subject]}

    @api.model
    def _bxi_grade_scale(self, lines):
        """The grades of the newest result that has any, else the school's."""
        for line in lines.sorted(lambda l: (l.session_id.start_date, l.id), reverse=True):
            grades = line.marksheet_line_id.marksheet_reg_id.result_template_id.grade_ids
            if grades:
                return grades
        return self.env['op.grade.configuration'].sudo().search([])

    def _bxi_report_card(self, year):
        """The report card of `year` (op.academic.year; empty = all years).
        The caller has checked who may see it."""
        self.ensure_one()
        student = self.sudo()
        Line = self.env['op.result.line'].sudo()
        lines = Line.search([('student_id', '=', student.id)] + self._bxi_result_domain(year))
        lines = lines.sorted(lambda l: (l.session_id.start_date, l.session_id.id, l.id))
        scale = self._bxi_grade_scale(lines)
        has_gpa = scale._has_grade_points()

        def grade_of(score):
            return scale._for_percentage(score) if score is not None else scale.browse()

        def gpa_of(score):
            grade = grade_of(score)
            return grade.grade_point if has_gpa and grade else None

        absent = set(self.env['op.exam.attendees'].sudo().search([
            ('student_id', '=', student.id), ('status', '=', 'absent'),
            ('exam_id', 'in', lines.exam_id.ids)]).exam_id.ids)
        sessions = lines.session_id.sorted(lambda s: (s.start_date, s.id))
        scores = self._bxi_report_scores(lines)
        subjects = []
        for subject in sorted(scores, key=lambda s: (s.name or '', s.id)):
            tests = []
            for line in lines.filtered(lambda l, s=subject: l.exam_id.subject_id == s):
                total = line.exam_id.total_marks
                tests.append({
                    'exam_id': line.exam_id.id, 'exam': line.exam_id.name, 'session_id': line.session_id.id,
                    'session': line.session_id.name, 'exam_type': line.session_id.exam_type.name or None,
                    'date': fields.Date.to_string(line.session_id.start_date),
                    'marks': line.marks, 'total_marks': total,
                    'percentage': _rounded(100.0 * line.marks / total) if total else None,
                    'absent': line.exam_id.id in absent, 'passed': line.status == 'pass',
                })
            grade = grade_of(scores[subject])
            subjects.append({
                'subject': {'id': subject.id, 'name': subject.name, 'code': subject.code or None},
                'grade': grade.result or None, 'gpa': gpa_of(scores[subject]),
                'percentage': _rounded(scores[subject]), 'tests': tests,
            })

        average = _mean(scores.values())
        gpa = _mean([gpa_of(score) for score in scores.values()])
        trend = {
            'labels': [{'session_id': s.id, 'label': s.name, 'date': fields.Date.to_string(s.start_date)}
                       for s in sessions],
            'series': [{'subject': row['subject'], 'values': [
                _rounded(_mean([t['percentage'] for t in row['tests'] if t['session_id'] == s.id])) for s in sessions]}
                for row in subjects],
        }
        grades = defaultdict(int)
        for row in subjects:
            grades[row['grade'] or _('No grade')] += 1
        breakdown = []
        for session in sessions:
            rows = lines.filtered(lambda l, s=session: l.session_id == s)
            total = sum(row.exam_id.total_marks for row in rows)
            breakdown.append({
                'session_id': session.id, 'name': session.name, 'exam_type': session.exam_type.name or None,
                'percentage': _rounded(100.0 * sum(rows.mapped('marks')) / total) if total else None,
            })
        percentile, top_subjects, class_size = self._bxi_class_standing(year, scores, average)
        remarks = self.env['bxi.student.remark'].sudo().search(
            [('student_id', '=', student.id)] + ([('academic_year_id', '=', year.id)] if year else []))
        return {
            'summary': {
                'overall_gpa': _rounded(gpa, 2), 'overall_grade': grade_of(average).result or None,
                'average_score': _rounded(average), 'average_label': _score_label(average),
                'exams_completed': len(sessions), 'exams_total': len(sessions | self._bxi_class_sessions(year)),
            },
            'subjects': subjects,
            'trend': trend,
            'grade_summary': {
                'total_subjects': len(subjects),
                'grades': [{'grade': key, 'count': count} for key, count in sorted(grades.items())],
                'cumulative_gpa': self._bxi_cumulative_gpa(),
                'class_percentile': percentile,
                'class_percentile_note': None if percentile is not None or not subjects else _(
                    'Shown when at least %s students of the section have results.', MIN_CLASS_FOR_PERCENTILE),
                'class_size': class_size,
            },
            'exam_breakdown': breakdown,
            'achievements': self._bxi_achievements(year, gpa, top_subjects),
            'remarks': [{
                'id': remark.id, 'remark': remark.remark,
                'teacher': {'id': remark.faculty_id.id, 'name': remark.faculty_id.name},
                'subject': {'id': remark.subject_id.id, 'name': remark.subject_id.name} if remark.subject_id else None,
                'date': fields.Date.to_string(remark.remark_date),
            } for remark in remarks],
            'generated_on': fields.Date.to_string(max(lines.mapped('marksheet_line_id.generated_date')))
            if lines else None,
        }

    def _bxi_class_sessions(self, year):
        """Exam sessions of the student's section in `year`, planned or held."""
        enrollment = self.sudo().course_detail_ids.filtered(lambda line: line.state == 'running')[:1]
        domain = [('batch_id', '=', enrollment.batch_id.id), ('state', 'in', ('schedule', 'held', 'done'))]
        if year:
            domain += [('start_date', '>=', year.start_date), ('start_date', '<=', year.end_date)]
        return self.env['op.exam.session'].sudo().search(domain) if enrollment else self.env['op.exam.session']

    def _bxi_class_standing(self, year, scores, average):
        """(percentile or None, subjects the student tops, students with
        results or None) - nothing for a small section."""
        enrollment = self.sudo().course_detail_ids.filtered(lambda line: line.state == 'running')[:1]
        if average is None or not enrollment:
            return None, [], None
        classmates = self.env['op.student.course'].sudo().search([
            ('batch_id', '=', enrollment.batch_id.id), ('state', '=', 'running')]).student_id
        by_student = defaultdict(lambda: self.env['op.result.line'].sudo())
        for line in self.env['op.result.line'].sudo().search(
                [('student_id', 'in', classmates.ids)] + self._bxi_result_domain(year)):
            by_student[line.student_id.id] |= line
        if len(by_student) < MIN_CLASS_FOR_PERCENTILE:
            return None, [], None
        others = [self._bxi_report_scores(lines) for sid, lines in by_student.items() if sid != self.id]
        averages = [value for value in (_mean(other.values()) for other in others) if value is not None]
        top = []
        for subject, score in scores.items():
            rivals = [other[subject] for other in others if subject in other]
            if len(rivals) + 1 >= MIN_CLASS_FOR_PERCENTILE and _percentile(score, rivals) >= TOP_PERCENTILE:
                top.append(subject)
        return _percentile(average, averages), top, len(by_student)

    def _bxi_cumulative_gpa(self):
        """Mean grade point of every subject of every school year."""
        self.ensure_one()
        lines = self.env['op.result.line'].sudo().search([('student_id', '=', self.id)] + self._bxi_result_domain(False))
        years = self.env['op.academic.year'].sudo().search([])
        by_year = defaultdict(lambda: self.env['op.result.line'].sudo())
        for line in lines:
            day = line.session_id.start_date
            by_year[years.filtered(lambda y, d=day: y.start_date <= d <= y.end_date)[:1].id] |= line
        points = []
        for rows in by_year.values():
            scale = self._bxi_grade_scale(rows)
            if scale._has_grade_points():
                points += [grade.grade_point for grade in map(
                    scale._for_percentage, self._bxi_report_scores(rows).values()) if grade]
        return _rounded(_mean(points), 2)

    def _bxi_achievements(self, year, gpa, top_subjects):
        result = []
        if gpa is not None and gpa >= HONOR_ROLL_GPA:
            result.append({'key': 'honor_roll', 'title': _('Honor Roll'),
                           'detail': _('GPA of %s or above', HONOR_ROLL_GPA)})
        if year:
            today = fields.Date.context_today(self)
            rows = self.sudo()._get_attendance_rows(year.start_date, min(year.end_date, today))
            if len(rows) >= MIN_PERIODS_FOR_PERFECT and all(row['status'] == 'present' for row in rows):
                result.append({'key': 'perfect_attendance', 'title': _('Perfect Attendance'),
                               'detail': _('Present in every period this year')})
        for subject in sorted(top_subjects, key=lambda s: s.name or ''):
            result.append({'key': 'top_performer', 'title': _('Top Performer'),
                           'detail': _('Top 10%% of the section in %s', subject.name)})
        return result
