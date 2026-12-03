# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""The Classroom Lectures screen."""
import base64
import io
import os
import re
import zipfile

from odoo import _, fields, http
from odoo.http import request

from odoo.addons.bxi_api.controllers.auth import api_error, api_file_response, api_response, json_body, require_auth
from odoo.addons.bxi_api_support.controllers.common import (
    atomic, date_str, get_app_student, parse_date, ref, running_enrollment,
)
from odoo.addons.bxi_api_support.controllers.student_social import _doubt_dict, _notify

from ..models.lecture_note import MAX_NOTE
from .common import (
    change_progress, course_materials, find_lesson, header, lesson_row, material_row, open_lesson, own_only,
    progress_of, text_of, totals,
)

BASE = '/api/v1/student/lectures'
MAX_ZIP_BYTES = 100 * 1024 * 1024
MAX_QUESTION = 4000
# Where a shared link opens: the portal's address, else the API's.
SHARE_PARAM = 'bxi_student_lectures.share_base_url'


def _find_course(course_id, student_id=None):
    """(student, course (sudo), error)"""
    student, error = get_app_student(request.env, student_id)
    if error:
        return None, None, error
    course = request.env['slide.channel']._bxi_for_student(student, 'lecture').filtered(lambda c: c.id == course_id)
    if not course:
        return None, None, api_error('Course not found.', status=404, code='not_found')
    return student, course, None


def _course_row(course, lessons, progress):
    pending = [s for s in lessons if not (s.id in progress and progress[s.id].completed)]
    return {
        'id': course.id, 'title': course.name, 'subtitle': text_of(course.description_short),
        'subject': ref(course.bxi_subject_id), 'teacher': ref(course.bxi_teacher_id),
        'progress': totals(lessons, progress),
        'next_lecture': ref(pending[0]) if pending else None,
        'is_live': any(s._bxi_live_status() == 'live' for s in lessons),
    }


def _zip_name(name, used):
    name = re.sub(r'[^\w. ()-]', '_', name).strip('. ') or 'file'
    root, extension = os.path.splitext(name)
    number, result = 1, name
    while result.lower() in used:
        number += 1
        result = '%s (%s)%s' % (root, number, extension)
    used.add(result.lower())
    return result


class BxiStudentLecturesController(http.Controller):

    # -- courses ----------------------------------------------------------------------

    @http.route(BASE + '/courses', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def courses(self, student_id=None, **kwargs):
        """The lecture courses of the student's class and section."""
        student, error = get_app_student(request.env, student_id)
        if error:
            return error
        rows = []
        for course in request.env['slide.channel']._bxi_for_student(student, 'lecture'):
            lessons = course._bxi_lessons()
            rows.append(_course_row(course, lessons, progress_of(student, lessons)))
        return api_response({'student': header(student), 'courses': rows})

    @http.route(BASE + '/courses/<int:course_id>', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def course(self, course_id, student_id=None, date=None, **kwargs):
        """The lecture list and course materials. `date` (YYYY-MM-DD) keeps
        the lectures of that day; `progress` is always the whole course's."""
        student, course, error = _find_course(course_id, student_id)
        if error:
            return error
        day = None
        if date:
            day, error = parse_date(date, 'date')
            if error:
                return error
        lessons = course._bxi_lessons()
        progress = progress_of(student, lessons)
        materials = course_materials(course)
        return api_response(dict(
            _course_row(course, lessons, progress),
            student=header(student),
            description=text_of(course.description),
            today=date_str(fields.Date.context_today(course)),
            date=date_str(day),
            lecture_dates=[date_str(d) for d in sorted({s.bxi_lecture_date for s in lessons if s.bxi_lecture_date})],
            lectures=[lesson_row(s, number, progress.get(s.id)) for number, s in enumerate(lessons, 1)
                      if not day or s.bxi_lecture_date == day],
            materials=[material_row(m, student) for m in materials],
            can_download=any(m.file_size for m in self._downloads(course, lessons)),
        ))

    def _downloads(self, course, lessons):
        """Every file of the course and of its published lectures."""
        return course.bxi_material_ids.filtered(
            lambda m: m.file_size and (not m.slide_id or m.slide_id in lessons))

    @http.route(BASE + '/courses/<int:course_id>/download', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def download(self, course_id, student_id=None, **kwargs):
        """Every file of the course in one ZIP."""
        _student, course, error = _find_course(course_id, student_id)
        if error:
            return error
        materials = self._downloads(course, course._bxi_lessons())
        if not materials:
            return api_error('This course has no files.', status=404, code='no_files')
        if sum(materials.mapped('file_size')) > MAX_ZIP_BYTES:
            return api_error('The files are too large for one download: open them one by one.', status=413,
                             code='too_large')
        out, used = io.BytesIO(), set()
        with zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED) as archive:
            for material in materials:
                archive.writestr(_zip_name(material._file_title(), used), base64.b64decode(material.file))
        return api_file_response(out.getvalue(), '%s.zip' % (_zip_name(course.name, set())), 'application/zip')

    @http.route(BASE + '/courses/<int:course_id>/syllabus', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def syllabus(self, course_id, student_id=None, **kwargs):
        """The syllabus file or link of the course, else the approved
        curriculum of the student's class."""
        student, course, error = _find_course(course_id, student_id)
        if error:
            return error
        material = course_materials(course).filtered(lambda m: m.kind == 'syllabus')[:1]
        if material:
            return api_response({'type': material.link and 'link' or 'file', 'file': material_row(material, student),
                                 'curriculum': None})
        curriculum = request.env['bxi.curriculum'].sudo().search([
            ('class_ids', 'in', running_enrollment(student).course_id.ids), ('approval_status', '=', 'approved')],
            limit=1)
        if not curriculum:
            return api_error('This course has no syllabus yet.', status=404, code='no_syllabus')
        return api_response({'type': 'curriculum', 'file': None, 'curriculum': {
            'id': curriculum.id, 'name': curriculum.name, 'board': ref(curriculum.board_id),
            'description': curriculum.description or None}})

    # -- one lecture --------------------------------------------------------------------

    @http.route(BASE + '/<int:lecture_id>', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def lecture(self, lecture_id, student_id=None, **kwargs):
        """Video, live class, description, what you'll learn, slides."""
        student, lesson, error = find_lesson('lecture', lecture_id, student_id)
        return error or open_lesson(student, lesson)

    @http.route(BASE + '/<int:lecture_id>/progress', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def progress(self, lecture_id, **kwargs):
        """{"position_seconds", "watched_seconds" (played since the last
        report)}, every half minute or so and when the video is closed."""
        return change_progress('lecture', lecture_id, complete=False)

    @http.route(BASE + '/<int:lecture_id>/complete', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def complete(self, lecture_id, **kwargs):
        """Mark the lecture as completed (the student's own login)."""
        return change_progress('lecture', lecture_id, complete=True)

    # -- notes, questions, sharing ----------------------------------------------------------

    def _note(self, student, lesson):
        return request.env['bxi.lecture.note'].sudo().search(
            [('student_id', '=', student.id), ('slide_id', '=', lesson.id)], limit=1)

    def _note_dict(self, lesson, note):
        return {'lecture': ref(lesson), 'note': note.note or None, 'updated_at': date_str(note.write_date),
                'max_length': MAX_NOTE}

    @http.route(BASE + '/<int:lecture_id>/my-notes', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def my_notes(self, lecture_id, student_id=None, **kwargs):
        """The student's own notes: not shown to anyone else."""
        student, lesson, error = find_lesson('lecture', lecture_id, student_id)
        error = error or own_only(student)
        return error or api_response(self._note_dict(lesson, self._note(student, lesson)))

    @http.route(BASE + '/<int:lecture_id>/my-notes', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def save_notes(self, lecture_id, **kwargs):
        """{"note"}: replaces the notes of this lecture; empty removes them."""
        payload = json_body()
        student, lesson, error = find_lesson('lecture', lecture_id, payload.get('student_id'))
        error = error or own_only(student)
        if error:
            return error
        text = payload.get('note')
        if not isinstance(text, str):
            return api_error('note must be text.', status=400, code='invalid_note')
        text = text.replace('\x00', '').strip()
        if len(text) > MAX_NOTE:
            return api_error('Notes are limited to %s characters.' % MAX_NOTE, status=400, code='note_too_long')
        note = self._note(student, lesson)
        if not text:
            note.unlink()
            return api_response(self._note_dict(lesson, note.exists()))
        note = request.env['bxi.lecture.note']._save(student, lesson, text)
        return api_response(self._note_dict(lesson, note))

    @http.route(BASE + '/<int:lecture_id>/questions', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def ask(self, lecture_id, **kwargs):
        """"Ask Question" (the student's own login): {"question"} goes to the
        course's teacher, else the subject or class teacher. The answer
        comes back under /api/v1/doubts."""
        env = request.env
        payload = json_body()
        student, lesson, error = find_lesson('lecture', lecture_id, payload.get('student_id'))
        error = error or own_only(student)
        if error:
            return error
        question = payload.get('question')
        if not isinstance(question, str) or not question.replace('\x00', '').strip():
            return api_error('question is required.', status=400, code='missing_question')
        question = question.replace('\x00', '').strip()
        if len(question) > MAX_QUESTION:
            return api_error('A question is limited to %s characters.' % MAX_QUESTION, status=400,
                             code='question_too_long')
        course = lesson.channel_id
        enrollment = running_enrollment(student)
        Doubt = env['bxi.student.doubt'].sudo()
        teacher = course.bxi_teacher_id or Doubt._bxi_teacher_for(enrollment, course.bxi_subject_id)

        def create():
            doubt = Doubt.create({
                'student_id': student.id, 'subject_id': course.bxi_subject_id.id, 'question': question,
                'course_id': enrollment.course_id.id, 'batch_id': enrollment.batch_id.id,
                'teacher_id': teacher.id, 'bxi_slide_id': lesson.id})
            if teacher.user_id:
                _notify(teacher.user_id, _('New question from %s', student.name),
                        '%s: %s' % (lesson.name, question[:120]), 'doubt', doubt)
            return doubt

        doubt, error = atomic(create)
        if error:
            return error
        return api_response(dict(_doubt_dict(doubt), lecture=ref(lesson)), status=201)

    @http.route(BASE + '/<int:lecture_id>/share', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def share(self, lecture_id, **kwargs):
        """A link to the lecture. It opens only for a signed-in student (or
        family) of a class the lecture is for."""
        payload = json_body()
        _student, lesson, error = find_lesson('lecture', lecture_id, payload.get('student_id'))
        if error:
            return error
        base = request.env['ir.config_parameter'].sudo().get_param(SHARE_PARAM)
        url = '%s/lectures/%s' % (base.rstrip('/'), lesson.id) if base else '%s%s/%s' % (
            request.httprequest.url_root, BASE[1:], lesson.id)
        return api_response({'url': url, 'title': lesson.name,
                             'text': '%s - %s' % (lesson.name, lesson.channel_id.name), 'requires_login': True})
