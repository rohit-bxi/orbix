# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""What the Orientation Program and the Classroom Lectures screens share:
which lessons a student may see, how one is shown, and its progress."""
import os
import re
from urllib.parse import quote

from odoo.http import request
from odoo.tools import html2plaintext

from odoo.addons.bxi_api.controllers.auth import api_error, api_response, json_body
from odoo.addons.bxi_api_support.controllers.common import date_str, get_app_student, ref, running_enrollment
from odoo.addons.bxi_api_support.controllers.file_links import signed_link

FILE_SCOPE = 'bxi_student_lectures.file'
IMAGE_SCOPE = 'bxi_student_lectures.image'
FILES = 'api/v1/student/learning/files/%s'
IMAGES = 'api/v1/student/learning/images/%s'
MAX_SECONDS = 24 * 60 * 60
TYPE_LABELS = {'video': 'Video', 'article': 'Article', 'document': 'Document', 'infographic': 'Image', 'quiz': 'Quiz'}
STATUS_LABELS = {'completed': 'Completed', 'in_progress': 'In Progress', 'not_started': 'Not Started',
                 'upcoming': 'Upcoming'}


def text_of(html):
    return html2plaintext(html).strip() or None if html else None


def is_own(student):
    """The student's own login: only it moves progress, notes and questions."""
    return student.user_id == request.env.user


def own_only(student):
    return None if is_own(student) else api_error('Only the student can do this.', status=403, code='students_only')


def find_lesson(kind, lesson_id, student_id=None):
    """(student, lesson (sudo), error): a published lesson of a program or
    course meant for the student."""
    student, error = get_app_student(request.env, student_id or None)
    if error:
        return None, None, error
    channels = request.env['slide.channel']._bxi_for_student(student, kind)
    lesson = channels._bxi_lessons().filtered(lambda s: s.id == lesson_id)
    if not lesson:
        return None, None, api_error(
            'Module not found.' if kind == 'orientation' else 'Lecture not found.', status=404, code='not_found')
    return student, lesson, None


def progress_of(student, lessons):
    """{lesson id: the student's progress}"""
    return {p.slide_id.id: p for p in request.env['bxi.learning.progress'].sudo().search(
        [('student_id', '=', student.id), ('slide_id', 'in', lessons.ids)])}


def totals(lessons, progress):
    done = len([s for s in lessons if s.id in progress and progress[s.id].completed])
    seconds = sum(p.watched_seconds for p in progress.values())
    return {
        'completed': done, 'total': len(lessons),
        'completion': round(100.0 * done / len(lessons)) if lessons else 0,
        'time_spent_minutes': seconds // 60, 'time_spent_hours': round(seconds / 3600, 1),
    }


def _minutes(lesson):
    return round(lesson.completion_time * 60) or None


def _status(lesson, progress):
    if progress and progress.completed:
        return 'completed'
    if lesson._bxi_not_started():
        return 'upcoming'
    return 'in_progress' if progress and progress.watched_seconds else 'not_started'


def lesson_row(lesson, number, progress):
    key = _status(lesson, progress)
    live = lesson._bxi_live_status()
    return {
        'id': lesson.id, 'number': number, 'title': lesson.name, 'minutes': _minutes(lesson),
        'type': {'key': lesson.slide_category, 'label': TYPE_LABELS.get(lesson.slide_category, 'Lesson')},
        'icon': lesson.bxi_icon or 'other',
        'date': date_str(lesson.bxi_lecture_date),
        'percent': progress.percent if progress else 0.0,
        'status': {'key': key, 'label': STATUS_LABELS[key]},
        'is_live': live == 'live',
    }


def _video(lesson):
    link = lesson._bxi_video_link()
    if not link:
        return None
    youtube = re.search(r'(?:youtu\.be/|youtube\.com/(?:watch\?(?:.*&)?v=|embed/|live/|shorts/))([\w-]{6,})', link)
    vimeo = re.search(r'vimeo\.com/(?:video/)?(\d+)', link)
    if youtube:
        return {'provider': 'youtube', 'video_id': youtube[1], 'url': link,
                'embed_url': 'https://www.youtube.com/embed/%s' % youtube[1]}
    if vimeo:
        return {'provider': 'vimeo', 'video_id': vimeo[1], 'url': link,
                'embed_url': 'https://player.vimeo.com/video/%s' % vimeo[1]}
    return {'provider': 'link', 'video_id': None, 'url': link, 'embed_url': None}


def _image(lesson, student, video):
    if lesson.image_1920:
        return signed_link(IMAGE_SCOPE, IMAGES % lesson.id, student, lesson.channel_id.id, lesson.id)['view_url']
    if video and video['provider'] == 'youtube':
        return 'https://img.youtube.com/vi/%s/hqdefault.jpg' % quote(video['video_id'])
    return None


def material_row(material, student):
    row = {
        'id': material.id, 'name': material.name, 'description': material.description or None,
        'kind': {'key': material.kind, 'label': dict(material._fields['kind'].selection)[material.kind]},
    }
    if material.link:
        return dict(row, type='link', format=None, size=None, view_url=material.link, download_url=material.link,
                    expires_at=None)
    return dict(row, type='file', size=material.file_size,
                format=os.path.splitext(material.file_name or '')[1].lstrip('.').upper() or None,
                **signed_link(FILE_SCOPE, FILES % material.id, student, material.channel_id.id, material.id))


def course_materials(channel):
    """Those of the whole course, not of one lecture."""
    return channel.bxi_material_ids.filtered(lambda m: not m.slide_id)


def lesson_detail(student, lesson, progress):
    lessons = lesson.channel_id._bxi_lessons()
    ids = lessons.ids
    index = ids.index(lesson.id)
    video = _video(lesson)
    live = lesson._bxi_live_status()
    own = is_own(student)
    return dict(
        lesson_row(lesson, index + 1, progress),
        course=ref(lesson.channel_id),
        description=text_of(lesson.description),
        description_html=lesson.description or None,
        learning_objectives=[line.strip(' -•\t') for line in (lesson.bxi_learning_objectives or '').splitlines()
                             if line.strip(' -•\t')],
        # One view for each student who opened it.
        views=request.env['bxi.learning.progress'].sudo().search_count([('slide_id', '=', lesson.id)]),
        video=video,
        image_url=_image(lesson, student, video),
        article_html=lesson.html_content or None if lesson.slide_category == 'article' else None,
        live={
            'status': live, 'starts_at': date_str(lesson.bxi_live_start), 'ends_at': date_str(lesson.bxi_live_end),
            'join_url': lesson._bxi_join_url(),
        } if live else None,
        position_seconds=progress.position_seconds if progress else 0,
        completed_at=date_str(progress.completed_at) if progress else None,
        can_complete=own and not (progress and progress.completed) and not lesson._bxi_not_started(),
        previous=ref(lessons[index - 1]) if index else None,
        next=ref(lessons[index + 1]) if index + 1 < len(ids) else None,
        files=[material_row(m, student) for m in lesson.bxi_material_ids],
    )


def open_lesson(student, lesson):
    """The details; a student opening it counts as a view."""
    Progress = request.env['bxi.learning.progress']
    progress = Progress._get(student, lesson) if is_own(student) else progress_of(student, lesson).get(lesson.id)
    return api_response(lesson_detail(student, lesson, progress))


def _seconds(payload, key, default=None):
    value = payload.get(key, default)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= MAX_SECONDS:
        return None, api_error('%s must be a number of seconds.' % key, status=400, code='invalid_%s' % key)
    return int(value), None


def change_progress(kind, lesson_id, complete):
    """POST .../progress and .../complete."""
    payload = json_body()
    student, lesson, error = find_lesson(kind, lesson_id, payload.get('student_id'))
    if error:
        return error
    error = own_only(student)
    if error:
        return error
    if lesson._bxi_not_started():
        return api_error('This class has not started yet.', status=400, code='not_started')
    Progress = request.env['bxi.learning.progress']
    if complete:
        progress = Progress._get(student, lesson)
        progress._complete()
    else:
        position, error = _seconds(payload, 'position_seconds')
        if error:
            return error
        watched, error = _seconds(payload, 'watched_seconds', 0)
        if error:
            return error
        progress = Progress._get(student, lesson)
        progress._report(position, watched)
    lessons = lesson.channel_id._bxi_lessons()
    return api_response(dict(
        lesson_row(lesson, lessons.ids.index(lesson.id) + 1, progress),
        position_seconds=progress.position_seconds, completed_at=date_str(progress.completed_at),
        course_progress=totals(lessons, progress_of(student, lessons))))


def header(student):
    enrollment = running_enrollment(student)
    return {'id': student.id, 'name': student.name, 'student_number': student.gr_no or None,
            'class': ref(enrollment.course_id), 'section': ref(enrollment.batch_id)}
