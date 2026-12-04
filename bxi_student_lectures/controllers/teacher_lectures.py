# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""Teacher app - the Classroom Lectures a student watches: the courses a
teacher looks after, their lectures (video links and live classes, no video
uploads), files, publishing, and who has watched what.

Who manages a lecture course: its teacher, the eLearning officer
responsible for it, and eLearning managers (any course). Teachers add
courses only for the classes they teach."""
import base64

from odoo import _, http
from odoo.http import request
from odoo.tools import plaintext2html

from odoo.addons.bxi_api.controllers.auth import (
    api_error, api_response, json_body, parse_request, require_auth,
)
from odoo.addons.bxi_api_support.controllers.common import (
    atomic, date_str, parse_date, parse_datetime, parse_ids, ref, resolve_record, running_enrollment,
    school_context,
)
from odoo.addons.bxi_api_support.controllers.file_links import send_stream
from odoo.addons.bxi_api_support.models.push_triggers import _notify

from ..models.learning_material import MATERIAL_KINDS
from ..models.slide_slide import ICONS
from .common import STATUS_LABELS, _status, text_of

BASE = '/api/v1/teacher/lectures'
MANAGER = 'website_slides.group_website_slides_manager'
OFFICER = 'website_slides.group_website_slides_officer'
MAX_FILE_BYTES = 20 * 1024 * 1024
MAX_TEXT = 20000


# -- access -----------------------------------------------------------------------


def _is_manager(user):
    return user.has_group('base.group_system') or user.has_group(MANAGER)


def _staff():
    """(faculty or empty, error): 403 for anyone who is neither a teacher
    nor an eLearning officer or manager."""
    env = request.env
    faculty = school_context(env)['faculty']
    if not (faculty or env.user.has_group(OFFICER) or _is_manager(env.user)):
        return None, api_error('Only teachers and eLearning staff manage lectures.', status=403, code='forbidden')
    return faculty, None


def _managed_domain(env):
    domain = [('bxi_kind', '=', 'lecture')]
    if _is_manager(env.user):
        return domain
    return domain + ['|', ('user_id', '=', env.uid), ('bxi_teacher_id.user_id', '=', env.uid)]


def _course(course_id):
    """(course (sudo), error): a lecture course the caller manages, else 404."""
    _faculty, error = _staff()
    if error:
        return None, error
    env = request.env
    course = env['slide.channel'].sudo().search(_managed_domain(env) + [('id', '=', course_id)])
    if not course:
        return None, api_error('Course not found.', status=404, code='not_found')
    return course, None


def _lecture(lecture_id):
    lecture = request.env['slide.slide'].sudo().browse(lecture_id).exists()
    if not lecture or lecture.is_category:
        return None, None, api_error('Lecture not found.', status=404, code='not_found')
    course, error = _course(lecture.channel_id.id)
    if error:
        return None, None, api_error('Lecture not found.', status=404, code='not_found')
    return course, lecture, None


def _taught_classes(faculty):
    """The classes a teacher may add a course for: their sections' classes
    and the classes they teach a subject in (Subject Mapping)."""
    env = request.env(su=True)
    mapped = env['bxi.subject.mapping'].search([('teacher_id', '=', faculty.id)]).class_id
    return school_context(request.env)['teaching_courses'] | mapped


# -- response shapes -------------------------------------------------------------


def _lessons(course):
    """All lectures, drafts too, in order."""
    return request.env['slide.slide'].sudo().search(
        [('channel_id', '=', course.id), ('is_category', '=', False)], order='sequence, id')


def _material_row(material):
    row = {
        'id': material.id, 'name': material.name, 'description': material.description or None,
        'kind': {'key': material.kind, 'label': dict(MATERIAL_KINDS)[material.kind]},
        'lecture': ref(material.slide_id),
    }
    if material.link:
        return dict(row, type='link', url=material.link, size=None)
    return dict(row, type='file', file_name=material.file_name or None, size=material.file_size,
                url='%s/materials/%s/file' % (BASE, material.id))


def _course_row(course):
    lessons = _lessons(course)
    return {
        'id': course.id, 'title': course.name, 'subtitle': text_of(course.description_short),
        'classes': [ref(c) for c in course.bxi_class_ids], 'sections': [ref(s) for s in course.bxi_section_ids],
        'subject': ref(course.bxi_subject_id), 'teacher': ref(course.bxi_teacher_id),
        'responsible': ref(course.user_id), 'published': course.is_published,
        'lectures': len(lessons), 'published_lectures': len(lessons.filtered('is_published')),
        'students': len(course._bxi_audience()),
    }


def _lecture_row(lecture, number=None):
    live = lecture._bxi_live_status()
    return {
        'id': lecture.id, 'number': number, 'title': lecture.name, 'published': lecture.is_published,
        'date': date_str(lecture.bxi_lecture_date), 'minutes': round(lecture.completion_time * 60) or None,
        'icon': lecture.bxi_icon or 'other', 'video_url': lecture._bxi_video_link() or None,
        'live': {'status': live, 'url': lecture.bxi_live_url, 'starts_at': date_str(lecture.bxi_live_start),
                 'ends_at': date_str(lecture.bxi_live_end)} if lecture.bxi_live_url else None,
        'views': request.env['bxi.learning.progress'].sudo().search_count([('slide_id', '=', lecture.id)]),
    }


def _lecture_detail(lecture):
    lessons = _lessons(lecture.channel_id)
    data = _lecture_row(lecture, lessons.ids.index(lecture.id) + 1)
    data.update({
        'course': ref(lecture.channel_id),
        'description': text_of(lecture.description),
        'description_html': lecture.description or None,
        'learning_objectives': [line.strip(' -•\t') for line in (lecture.bxi_learning_objectives or '').splitlines()
                                if line.strip(' -•\t')],
        'files': [_material_row(m) for m in lecture.bxi_material_ids],
        'can_delete': not data['views'],
    })
    return data


def _course_detail(course):
    lessons = _lessons(course)
    return dict(_course_row(course), **{
        'description': text_of(course.description),
        'lectures_list': [_lecture_row(s, n) for n, s in enumerate(lessons, 1)],
        'materials': [_material_row(m) for m in course.bxi_material_ids.filtered(lambda m: not m.slide_id)],
    })


# -- payload parsing --------------------------------------------------------------


def _text(payload, key, required=False, limit=200):
    value = payload.get(key)
    if value is None or value == '':
        if required:
            return None, api_error('%s is required.' % key, status=400, code='missing_%s' % key)
        return False, None
    if not isinstance(value, str) or not value.strip():
        return None, api_error('%s must be text.' % key, status=400, code='invalid_%s' % key)
    if len(value) > limit:
        return None, api_error('%s is at most %d characters.' % (key, limit), status=400, code='invalid_%s' % key)
    return value.strip(), None


def _course_vals(payload, faculty, create):
    """(vals, error) for slide.channel."""
    env = request.env(su=True)
    vals = {}
    if create or 'title' in payload:
        vals['name'], error = _text(payload, 'title', required=True)
        if error:
            return None, error
    for key, field in (('subtitle', 'description_short'), ('description', 'description')):
        if key in payload:
            value, error = _text(payload, key, limit=MAX_TEXT)
            if error:
                return None, error
            vals[field] = plaintext2html(value) if value else False
    if create or 'class_ids' in payload:
        classes, error = parse_ids(payload.get('class_ids'), 'class_ids')
        if error:
            return None, error
        classes = env['op.course'].browse(classes).exists()
        if not classes:
            return None, api_error('class_ids: choose at least one class.', status=400, code='invalid_class_ids')
        if faculty and not _is_manager(request.env.user) and not request.env.user.has_group(OFFICER):
            if classes - _taught_classes(faculty):
                return None, api_error('You can add lectures only for the classes you teach.', status=403,
                                       code='not_your_class')
        vals['bxi_class_ids'] = [(6, 0, classes.ids)]
    if 'section_ids' in payload:
        sections, error = parse_ids(payload.get('section_ids') or [], 'section_ids')
        if error:
            return None, error
        vals['bxi_section_ids'] = [(6, 0, env['op.batch'].browse(sections).exists().ids)]
    if 'subject_id' in payload:
        subject, error = resolve_record(env, 'op.subject', payload['subject_id'], 'subject_id')
        if error:
            return None, error
        vals['bxi_subject_id'] = subject.id or False
    if 'teacher_id' in payload:
        if faculty and not (_is_manager(request.env.user) or request.env.user.has_group(OFFICER)):
            return None, api_error('Only eLearning staff choose the teacher.', status=403, code='forbidden')
        teacher, error = resolve_record(env, 'op.faculty', payload['teacher_id'], 'teacher_id')
        if error:
            return None, error
        vals['bxi_teacher_id'] = teacher.id or False
    elif create and faculty:
        vals['bxi_teacher_id'] = faculty.id
    if 'published' in payload:
        vals['is_published'] = bool(payload['published'])
    return vals, None


def _lecture_vals(payload, create):
    """(vals, error) for slide.slide."""
    vals = {}
    if create or 'title' in payload:
        vals['name'], error = _text(payload, 'title', required=True)
        if error:
            return None, error
    if 'description' in payload:
        value, error = _text(payload, 'description', limit=MAX_TEXT)
        if error:
            return None, error
        vals['description'] = plaintext2html(value) if value else False
    for key, field in (('video_url', 'bxi_video_url'), ('live_url', 'bxi_live_url')):
        if key in payload:
            vals[field], error = _text(payload, key, limit=1000)
            if error:
                return None, error
    for key, field in (('live_start', 'bxi_live_start'), ('live_end', 'bxi_live_end')):
        if key in payload:
            if payload[key] in (None, ''):
                vals[field] = False
                continue
            vals[field], error = parse_datetime(payload[key], key)
            if error:
                return None, error
    if 'date' in payload:
        if payload['date'] in (None, ''):
            vals['bxi_lecture_date'] = False
        else:
            vals['bxi_lecture_date'], error = parse_date(payload['date'], 'date')
            if error:
                return None, error
    if 'minutes' in payload:
        minutes = payload['minutes']
        if minutes is not None and (isinstance(minutes, bool) or not isinstance(minutes, (int, float))
                                    or not 0 <= minutes <= 600):
            return None, api_error('minutes must be between 0 and 600.', status=400, code='invalid_minutes')
        vals['completion_time'] = (minutes or 0) / 60
    if 'learning_objectives' in payload:
        rows = payload['learning_objectives'] or []
        if not isinstance(rows, list) or not all(isinstance(r, str) for r in rows) or len(rows) > 30:
            return None, api_error('learning_objectives must be a list of at most 30 lines.', status=400,
                                   code='invalid_learning_objectives')
        vals['bxi_learning_objectives'] = '\n'.join(r.strip()[:300] for r in rows if r.strip()) or False
    if 'icon' in payload:
        if payload['icon'] not in dict(ICONS):
            return None, api_error('icon must be one of %s.' % ', '.join(dict(ICONS)), status=400,
                                   code='invalid_icon')
        vals['bxi_icon'] = payload['icon']
    if 'sequence' in payload:
        if isinstance(payload['sequence'], bool) or not isinstance(payload['sequence'], int):
            return None, api_error('sequence must be a whole number.', status=400, code='invalid_sequence')
        vals['sequence'] = payload['sequence']
    return vals, None


def _announce(lectures):
    """Tell the course's students about lectures just published."""
    for lecture in lectures:
        users = lecture.channel_id._bxi_audience().user_id
        if users:
            when = date_str(lecture.bxi_live_start) if lecture.bxi_live_url else None
            body = _('Live class at %s (UTC)', when) if when else lecture.channel_id.name
            _notify(request.env, users, _('New lecture: %s', lecture.name), body, 'lecture', lecture)


class BxiTeacherLecturesController(http.Controller):

    # -- courses ----------------------------------------------------------------

    @http.route(BASE + '/courses', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def courses(self, class_id=None, **kwargs):
        """The lecture courses the caller looks after (managers: all).
        Filter: `class_id`."""
        faculty, error = _staff()
        if error:
            return error
        env = request.env
        domain = _managed_domain(env)
        cls, error = resolve_record(env(su=True), 'op.course', class_id, 'class_id')
        if error:
            return error
        if cls:
            domain.append(('bxi_class_ids', 'in', cls.ids))
        courses = env['slide.channel'].sudo().search(domain, order='sequence, name, id')
        classes = env['op.course'].sudo().search([]) if _is_manager(env.user) or env.user.has_group(OFFICER) \
            else _taught_classes(faculty)
        return api_response({
            'courses': [_course_row(c) for c in courses],
            'can_add_for_classes': [ref(c) for c in classes.sorted('name')],
            'icons': [{'key': k, 'label': v} for k, v in ICONS],
            'material_kinds': [{'key': k, 'label': v} for k, v in MATERIAL_KINDS],
        })

    @http.route(BASE + '/courses', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def create_course(self, **kwargs):
        """{"title", "subtitle"?, "description"?, "class_ids": [..],
        "section_ids"?, "subject_id"?, "teacher_id"? (eLearning staff;
        a teacher is the course's teacher), "published"? (default true)}."""
        faculty, error = _staff()
        if error:
            return error
        payload = json_body()
        vals, error = _course_vals(payload, faculty, create=True)
        if error:
            return error
        vals.update({'bxi_kind': 'lecture', 'channel_type': 'training', 'publish_template_id': False,
                     'is_published': vals.get('is_published', True), 'user_id': request.env.uid})
        course, error = atomic(lambda: request.env['slide.channel'].sudo().create(vals))
        if error:
            return error
        return api_response(_course_detail(course), status=201)

    @http.route(BASE + '/courses/<int:course_id>', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def course(self, course_id, **kwargs):
        """A course with all its lectures (drafts too) and its files."""
        course, error = _course(course_id)
        if error:
            return error
        return api_response(_course_detail(course))

    @http.route(BASE + '/courses/<int:course_id>/update', type='http', auth='public', methods=['POST'],
                csrf=False)
    @require_auth
    def update_course(self, course_id, **kwargs):
        """Any of the create fields; send only what changes."""
        course, error = _course(course_id)
        if error:
            return error
        vals, error = _course_vals(json_body(), school_context(request.env)['faculty'], create=False)
        if error:
            return error
        if not vals:
            return api_error('Nothing to update.', status=400, code='nothing_to_update')
        _result, error = atomic(lambda: course.write(vals))
        if error:
            return error
        return api_response(_course_detail(course))

    # -- lectures ----------------------------------------------------------------

    @http.route(BASE + '/courses/<int:course_id>/lectures', type='http', auth='public', methods=['POST'],
                csrf=False)
    @require_auth
    def create_lecture(self, course_id, **kwargs):
        """{"title", "description"?, "video_url"? (YouTube/Vimeo link),
        "live_url"?, "live_start"?, "live_end"? (UTC, with a live_url),
        "date"?, "minutes"?, "learning_objectives"?: [..], "icon"?,
        "sequence"?, "published"? (default false: a draft)}. Publishing
        tells the course's students."""
        course, error = _course(course_id)
        if error:
            return error
        payload = json_body()
        vals, error = _lecture_vals(payload, create=True)
        if error:
            return error
        last = _lessons(course)[-1:]
        vals.setdefault('sequence', (last.sequence + 1) if last else 1)
        vals.update({'channel_id': course.id, 'slide_category': 'video',
                     'is_published': bool(payload.get('published'))})
        lecture, error = atomic(lambda: request.env['slide.slide'].sudo().create(vals))
        if error:
            return error
        if lecture.is_published:
            _announce(lecture)
        return api_response(_lecture_detail(lecture), status=201)

    @http.route(BASE + '/<int:lecture_id>', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def lecture(self, lecture_id, **kwargs):
        _course_, lecture, error = _lecture(lecture_id)
        if error:
            return error
        return api_response(_lecture_detail(lecture))

    @http.route(BASE + '/<int:lecture_id>/update', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def update_lecture(self, lecture_id, **kwargs):
        """Any of the create fields but "published"; send only what changes."""
        _course_, lecture, error = _lecture(lecture_id)
        if error:
            return error
        vals, error = _lecture_vals(json_body(), create=False)
        if error:
            return error
        if not vals:
            return api_error('Nothing to update.', status=400, code='nothing_to_update')
        _result, error = atomic(lambda: lecture.write(vals))
        if error:
            return error
        return api_response(_lecture_detail(lecture))

    @http.route(BASE + '/<int:lecture_id>/publish', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def publish_lecture(self, lecture_id, **kwargs):
        """{"published": true|false}. Publishing tells the students."""
        _course_, lecture, error = _lecture(lecture_id)
        if error:
            return error
        published = json_body().get('published', True)
        if not isinstance(published, bool):
            return api_error('published must be true or false.', status=400, code='invalid_published')
        newly = published and not lecture.is_published
        _result, error = atomic(lambda: lecture.write({'is_published': published}))
        if error:
            return error
        if newly:
            _announce(lecture)
        return api_response(_lecture_detail(lecture))

    @http.route(BASE + '/<int:lecture_id>/delete', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def delete_lecture(self, lecture_id, **kwargs):
        """Only while no student has opened it; otherwise unpublish it."""
        _course_, lecture, error = _lecture(lecture_id)
        if error:
            return error
        if request.env['bxi.learning.progress'].sudo().search_count([('slide_id', '=', lecture.id)], limit=1):
            return api_error('Students have opened this lecture: unpublish it instead.', status=400,
                             code='has_views')
        _result, error = atomic(lambda: lecture.unlink())
        if error:
            return error
        return api_response({'id': lecture_id, 'deleted': True})

    @http.route(BASE + '/<int:lecture_id>/progress', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def lecture_progress(self, lecture_id, section_id=None, **kwargs):
        """Every student the course is for: status, % watched, minutes
        watched, completed at. Filter: `section_id`."""
        course, lecture, error = _lecture(lecture_id)
        if error:
            return error
        students = course._bxi_audience()
        section, error = resolve_record(request.env(su=True), 'op.batch', section_id, 'section_id')
        if error:
            return error
        if section:
            students = students.filtered(lambda s: running_enrollment(s).batch_id == section)
        progress = {p.student_id.id: p for p in request.env['bxi.learning.progress'].sudo().search(
            [('slide_id', '=', lecture.id), ('student_id', 'in', students.ids)])}
        rows = []
        for student in students.sorted('name'):
            row = progress.get(student.id)
            key = _status(lecture, row)
            enrollment = running_enrollment(student)
            rows.append({
                'student': {'id': student.id, 'name': student.name, 'roll_number': enrollment.roll_number or None},
                'section': ref(enrollment.batch_id),
                'status': {'key': key, 'label': STATUS_LABELS[key]},
                'percent': row.percent if row else 0.0,
                'watched_minutes': (row.watched_seconds // 60) if row else 0,
                'opened_at': date_str(row.opened_at) if row else None,
                'completed_at': date_str(row.completed_at) if row else None,
            })
        counts = {key: len([r for r in rows if r['status']['key'] == key]) for key in STATUS_LABELS}
        return api_response({
            'lecture': _lecture_row(lecture),
            'summary': dict(counts, students=len(rows),
                            completion=round(100.0 * counts['completed'] / len(rows)) if rows else 0),
            'students': rows,
        })

    # -- files ------------------------------------------------------------------

    @http.route(BASE + '/courses/<int:course_id>/materials', type='http', auth='public', methods=['POST'],
                csrf=False)
    @require_auth
    def add_material(self, course_id, **kwargs):
        """One file (multipart, or JSON "attachments": [{name, data
        (base64)}]) or {"link"}; with "name"?, "kind"?, "description"?,
        "lecture_id"? (empty: for the whole course). Files up to 20 MB."""
        course, error = _course(course_id)
        if error:
            return error
        payload, files, error = parse_request(max_bytes=MAX_FILE_BYTES)
        if error:
            return error
        link = (payload.get('link') or '').strip()
        if bool(files) == bool(link) or len(files) > 1:
            return api_error('Send one file or a link.', status=400, code='invalid_material')
        kind = payload.get('kind') or 'other'
        if kind not in dict(MATERIAL_KINDS):
            return api_error('kind must be one of %s.' % ', '.join(dict(MATERIAL_KINDS)), status=400,
                             code='invalid_kind')
        vals = {'channel_id': course.id, 'kind': kind,
                'description': (payload.get('description') or '')[:200] or False}
        if payload.get('lecture_id'):
            lecture, error = resolve_record(request.env(su=True), 'slide.slide', payload['lecture_id'], 'lecture_id')
            if error:
                return error
            if lecture.channel_id != course:
                return api_error('The lecture belongs to another course.', status=400, code='invalid_lecture_id')
            vals['slide_id'] = lecture.id
        if files:
            if not files[0]['content']:
                return api_error('The file is empty.', status=400, code='invalid_material')
            vals.update(file=base64.b64encode(files[0]['content']), file_name=files[0]['name'][:200])
        else:
            vals['link'] = link[:1000]
        vals['name'] = (payload.get('name') or (files[0]['name'] if files else link)).strip()[:200]
        material, error = atomic(lambda: request.env['bxi.learning.material'].sudo().create(vals))
        if error:
            return error
        return api_response(_material_row(material), status=201)

    def _material(self, material_id):
        material = request.env['bxi.learning.material'].sudo().browse(material_id).exists()
        if not material:
            return None, api_error('File not found.', status=404, code='not_found')
        _course_, error = _course(material.channel_id.id)
        if error:
            return None, api_error('File not found.', status=404, code='not_found')
        return material, None

    @http.route(BASE + '/materials/<int:material_id>/file', type='http', auth='public', methods=['GET'],
                csrf=False)
    @require_auth
    def material_file(self, material_id, download=None, **kwargs):
        material, error = self._material(material_id)
        if error:
            return error
        if not material.file:
            return api_error('This is a link, not a file.', status=404, code='not_found')
        stream = request.env['ir.binary'].sudo()._get_stream_from(material, 'file', filename=material._file_title())
        return send_stream(stream, download)

    @http.route(BASE + '/materials/<int:material_id>/delete', type='http', auth='public', methods=['POST'],
                csrf=False)
    @require_auth
    def delete_material(self, material_id, **kwargs):
        material, error = self._material(material_id)
        if error:
            return error
        material.unlink()
        return api_response({'id': material_id, 'deleted': True})
