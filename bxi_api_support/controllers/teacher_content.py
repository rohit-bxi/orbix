# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""Teaching content: the Smart Book Curriculum cards (and their export and
the office's set-up), the Auto Notes Generator, and Interactive Visual
Content for teachers and students."""
import io
import json
import re
from datetime import timedelta

from odoo import _, fields, http
from odoo.http import request

from odoo.addons.bxi_api.controllers.auth import (
    api_error, api_file_response, api_response, parse_request, require_auth,
)
from odoo.addons.bxi_teacher_workspace.models.study_note import DOWNLOAD_FORMATS, FORMAT_STYLES
from odoo.addons.bxi_teacher_workspace.models.visual_content import CONTENT_TYPES

from .academic import _is_coordinator_or_manager, _screen_date
from .common import (
    atomic, date_str, get_app_student, is_true, json_body, parse_datetime, parse_pagination, ref, resolve_record,
    resolve_records, running_enrollment, school_context,
)
from .planner import _is_staff
from .study_notes import BxiApiSupportStudyNotesController, _note_dict, _teaches, note_pdf_response
from .teacher_ai import ai_atomic, check_files, check_images, run_ai, store_files
from .teacher_insights import forbidden, teacher_scope, teaching_pairs

STYLES = tuple(key for key, _label in FORMAT_STYLES)
# The Notes Generator's four radio buttons (the other styles stay accepted).
SCREEN_STYLES = ('simple', 'exam_ready', 'bullet', 'concept_examples')
STYLE_ALIASES = {'simple_explanation': 'simple', 'exam_oriented': 'exam_ready', 'bullet_summary': 'bullet',
                 'concept_and_examples': 'concept_examples'}
FORMATS = tuple(key for key, _label in DOWNLOAD_FORMATS)
FORMAT_ALIASES = {'pdf_online': 'both', 'pdf_and_online': 'both', 'view_online': 'online'}
INSTRUCTIONS_HINT = ('Describe what was covered in today\'s class (key concepts, examples, experiments, doubts)')
INSTRUCTIONS_EXAMPLE = 'Explain atomic structure, Rutherford model, and solved numerical problems.'
PUBLISH_KEYS = ('visible_to_students', 'session_id', 'lecture_id', 'taught_on', 'download_format')
TYPES = tuple(key for key, _label in CONTENT_TYPES)
MODES = ('view_only', 'interactive')
MAX_FILE_BYTES = 25 * 1024 * 1024
MAX_LABELS = 50


# -- Smart Book Curriculum ------------------------------------------------------


def _flag(value):
    """A JSON boolean, or "1" / "true" from a multipart form."""
    return value is True or is_true(value)

def _duration_label(minutes):
    if not minutes:
        return None
    hours, rest = divmod(minutes, 60)
    if not hours:
        return '%d Minutes' % rest
    label = '%d Hour%s' % (hours, '' if hours == 1 else 's')
    return label + (' %d Minutes' % rest if rest else '')


def _card(env, card, course, subject, year, chapters, books, sections):
    """One subject card; `card` may be empty (chapters only)."""
    progress = env['bxi.syllabus.progress'].sudo().search([
        ('chapter_id', 'in', chapters.ids), ('batch_id', 'in', sections.ids)]) if sections else []
    done = {row.chapter_id.id for row in progress if row.state == 'done'} if progress else set()
    return {
        'id': card.id or None,
        'has_details': bool(card),
        'curriculum': {'id': card.curriculum_id.id, 'name': card.curriculum_id.name,
                       'board': ref(card.curriculum_id.board_id)} if card else None,
        'class': ref(course),
        'subject': ref(subject),
        'academic_year': ref(year),
        'code': card.code or None if card else (subject.code or None),
        'syllabus_year': card.syllabus_year or None if card else None,
        'total_time_minutes': card.exam_duration or None if card else None,
        'total_time_label': _duration_label(card.exam_duration) if card else None,
        'total_marks': card.total_marks or None if card else None,
        'theory_marks': card.theory_marks or None if card else None,
        'internal_marks': card.internal_marks or None if card else None,
        'exam_date': date_str(card.exam_date) if card else None,
        'exam_weekday': card.exam_date.strftime('%A') if card and card.exam_date else None,
        'description': card.description or None if card else None,
        'topics': [{'id': c.id, 'name': c.name, 'code': c.code or None, 'done': c.id in done} for c in chapters],
        'chapter_count': len(chapters),
        'smart_books': [{'id': b.id, 'title': b.name} for b in books],
    }


def curriculum_cards(env, kwargs):
    """(cards, filters, error) for the Smart Book Curriculum screen."""
    teacher, staff, error = teacher_scope(env, kwargs, required=False)
    if error:
        return None, None, error
    filters = {}
    for key, model in (('academic_year_id', 'op.academic.year'), ('class_id', 'op.course'),
                       ('subject_id', 'op.subject'), ('curriculum_id', 'bxi.curriculum')):
        filters[key], error = resolve_record(env, model, kwargs.get(key), key)
        if error:
            return None, None, error
    year = filters['academic_year_id'] or env['bxi.syllabus.chapter'].sudo()._default_academic_year()
    pairs = teaching_pairs(env, teacher) if teacher else None
    taught = {(b.course_id.id, s.id) for b, s in pairs} if pairs is not None else None
    sections_of = {}
    for batch, subject in pairs or []:
        sections_of.setdefault((batch.course_id.id, subject.id), env['op.batch'])
        sections_of[(batch.course_id.id, subject.id)] |= batch
    domain = []
    if year:
        domain.append(('academic_year_id', 'in', [year.id, False]))
    for key, field in (('class_id', 'class_id'), ('subject_id', 'subject_id'), ('curriculum_id', 'curriculum_id')):
        if filters[key]:
            domain.append((field, '=', filters[key].id))
    records = env['bxi.curriculum.subject'].sudo().search(domain)
    if taught is not None:
        records = records.filtered(lambda c: (c.class_id.id, c.subject_id.id) in taught)
    q = (kwargs.get('q') or '').strip().lower()
    Media = env['op.media'].sudo()
    cards, seen = [], set()
    for card in records:
        key = (card.class_id.id, card.subject_id.id)
        seen.add(key)
        chapters = card._bxi_chapters()
        books = Media.search([('curriculum_id', '=', card.curriculum_id.id), ('course_ids', 'in', card.class_id.ids),
                              ('subject_ids', 'in', card.subject_id.ids)])
        cards.append(_card(env, card, card.class_id, card.subject_id, card.academic_year_id or year, chapters, books,
                           sections_of.get(key, env['op.batch'])))
    # A taught subject the office has not described yet: its chapters only.
    if taught is not None and not filters['curriculum_id']:
        Chapter = env['bxi.syllabus.chapter'].sudo()
        for course_id, subject_id in sorted(taught - seen):
            if filters['class_id'] and filters['class_id'].id != course_id:
                continue
            if filters['subject_id'] and filters['subject_id'].id != subject_id:
                continue
            course, subject = env['op.course'].sudo().browse(course_id), env['op.subject'].sudo().browse(subject_id)
            chapters = Chapter.search([('class_id', '=', course_id), ('subject_id', '=', subject_id)]
                                      + ([('academic_year_id', '=', year.id)] if year else []), order='sequence, id')
            books = Media.search([('curriculum_id', '!=', False), ('course_ids', 'in', [course_id]),
                                  ('subject_ids', 'in', [subject_id])])
            cards.append(_card(env, env['bxi.curriculum.subject'], course, subject, year, chapters, books,
                               sections_of.get((course_id, subject_id), env['op.batch'])))
    if q:
        cards = [c for c in cards if q in ' '.join(filter(None, [
            c['subject']['name'], c['class']['name'], c['code'] or '', ' '.join(t['name'] for t in c['topics'])
        ])).lower()]
    cards.sort(key=lambda c: (c['class']['name'] or '', c['subject']['name'] or ''))
    options = {
        'academic_years': [ref(y) for y in env['op.academic.year'].sudo().search([], order='start_date desc')],
    }
    options.update(_curriculum_options(env, year, taught, filters['class_id']))
    return cards, dict(options, academic_year=ref(year)), None


def _curriculum_options(env, year, taught, course):
    """The Class and Subject dropdowns, whatever is picked: the classes you
    teach (the office: every class), and the subjects of the picked class
    (or of them all)."""
    Course, Subject = env['op.course'].sudo(), env['op.subject'].sudo()
    if taught is not None:
        classes = Course.browse({c for c, _s in taught})
        subjects = Subject.browse({s for c, s in taught if not course or c == course.id})
    else:
        classes = Course.search([])
        domain = [('class_id', '=', course.id)] if course else []
        year_domain = [('academic_year_id', 'in', [year.id, False])] if year else []
        subjects = env['bxi.curriculum.subject'].sudo().search(domain + year_domain).subject_id
        subjects |= env['bxi.syllabus.chapter'].sudo().search(
            domain + ([('academic_year_id', '=', year.id)] if year else [])).subject_id
    return {
        'classes': [ref(c) for c in classes.sorted(lambda c: (c.name or '', c.id))],
        'subjects': [ref(s) for s in subjects.sorted(lambda s: (s.name or '', s.id))],
    }


def _curriculum_subject_dict(card):
    return {
        'id': card.id,
        'curriculum': ref(card.curriculum_id),
        'board': ref(card.board_id),
        'class': ref(card.class_id),
        'subject': ref(card.subject_id),
        'academic_year': ref(card.academic_year_id),
        'code': card.code or None,
        'syllabus_year': card.syllabus_year or None,
        'exam_duration': card.exam_duration or None,
        'total_marks': card.total_marks or None,
        'theory_marks': card.theory_marks or None,
        'internal_marks': card.internal_marks or None,
        'exam_date': date_str(card.exam_date),
        'description': card.description or None,
        'sequence': card.sequence,
        'active': card.active,
    }


CARD_FIELDS = {'code': str, 'syllabus_year': str, 'description': str, 'exam_duration': int, 'total_marks': float,
               'theory_marks': float, 'internal_marks': float, 'sequence': int}


def _curriculum_subject_vals(env, payload):
    vals = {}
    for key, model in (('curriculum_id', 'bxi.curriculum'), ('class_id', 'op.course'), ('subject_id', 'op.subject'),
                       ('academic_year_id', 'op.academic.year')):
        if key in payload:
            record, error = resolve_record(env, model, payload[key], key)
            if error:
                return None, error
            if not record and key != 'academic_year_id':
                return None, api_error('%s is required.' % key, status=400, code='missing_%s' % key)
            vals[key] = record.id or False
    for key, kind in CARD_FIELDS.items():
        if key in payload:
            value = payload[key]
            if value in (None, ''):
                vals[key] = False if kind is str else 0
                continue
            try:
                vals[key] = kind(value) if kind is not str else str(value).strip()
            except (TypeError, ValueError):
                return None, api_error('%s must be a %s.' % (key, 'number' if kind is not str else 'text'),
                                       status=400, code='invalid_%s' % key)
    if 'exam_date' in payload:
        if payload['exam_date']:
            from .common import parse_date
            vals['exam_date'], error = parse_date(payload['exam_date'], 'exam_date')
            if error:
                return None, error
        else:
            vals['exam_date'] = False
    return vals, None


# -- Auto Notes -------------------------------------------------------------------


def note_extra(note):
    return {
        'source': note.bxi_source,
        'format_style': note.bxi_format_style or None,
        'topic': note.bxi_topic or None,
        'instructions': note.bxi_instructions or None,
        'syllabus_chapter': ref(note.bxi_chapter_id),
        'lecture': {
            'id': note.bxi_session_id.id,
            'label': lecture_label(note.bxi_session_id),
            'subject': ref(note.bxi_session_id.subject_id),
            'section': ref(note.bxi_session_id.batch_id),
            'start_datetime': date_str(note.bxi_session_id.start_datetime),
        } if note.bxi_session_id else None,
        'taught_on': date_str(note.bxi_taught_on),
        'approved': note.bxi_approved,
        'approved_by': ref(note.bxi_approved_by),
        'approved_on': date_str(note.bxi_approved_on),
        'visible_to_students': note.bxi_visible_to_students,
        'download_format': note.bxi_download_format,
        'download_format_label': dict(DOWNLOAD_FORMATS)[note.bxi_download_format],
        'in_library': note.bxi_in_library,
        'preview_text': note_preview_text(note),
        'references': [{'id': a.id, 'name': a.name, 'mimetype': a.mimetype} for a in note.bxi_reference_ids],
    }


def _lesson_topic(env, session):
    """The topic of the lesson plan for this period's day, class and subject."""
    if not session or 'bxi.lesson.plan' not in env:
        return None
    plan = env['bxi.lesson.plan'].sudo().search([
        ('teacher_id', '=', session.faculty_id.id), ('subject_id', '=', session.subject_id.id),
        ('plan_date', '=', session.session_date), '|', ('batch_id', '=', session.batch_id.id),
        '&', ('batch_id', '=', False), ('class_id', '=', session.course_id.id)], limit=1)
    return plan.topic or None


def lecture_label(session, today=None):
    """How the "Attached to" list names a period: Today's Lecture, else the
    lesson planned for it ("Lecture - Atomic Models"), else its date and
    time."""
    if not session:
        return None
    env = session.env
    today = today or fields.Date.context_today(session)
    if session.session_date == today:
        return _("Today's Lecture")
    topic = _lesson_topic(env, session)
    if topic:
        return _('Lecture - %s', topic)
    start = fields.Datetime.context_timestamp(session, session.start_datetime) if session.start_datetime else None
    return _('Lecture - %s', start.strftime('%d %b, %I:%M %p') if start else session.session_date)


def note_preview_text(note):
    """The Notes Preview box: "Topic: ..." and the key points as dashes."""
    lines = ['Topic: %s' % (note.bxi_topic or note.name)]
    lines += ['- %s' % point.strip() for point in (note.key_points or '').splitlines() if point.strip()]
    return '\n'.join(lines)


def note_settings_vals(env, payload, note=None):
    """(vals, error) for the Auto Notes keys of a note."""
    vals = {}
    if 'lecture_id' in payload and 'session_id' not in payload:
        payload = dict(payload, session_id=payload['lecture_id'])
    if 'format_style' in payload:
        payload = dict(payload, format_style=STYLE_ALIASES.get(payload['format_style'], payload['format_style']))
        if payload['format_style'] not in STYLES:
            return None, api_error('format_style must be one of %s.' % ', '.join(STYLES), status=400,
                                   code='invalid_format_style')
        vals['bxi_format_style'] = payload['format_style']
    if 'download_format' in payload:
        value = FORMAT_ALIASES.get(payload['download_format'], payload['download_format'])
        if value not in FORMATS:
            return None, api_error('download_format must be one of %s.' % ', '.join(FORMATS), status=400,
                                   code='invalid_download_format')
        vals['bxi_download_format'] = value
    if 'visible_to_students' in payload:
        if not isinstance(payload['visible_to_students'], bool):
            return None, api_error('visible_to_students must be true or false.', status=400,
                                   code='invalid_visible_to_students')
        vals['bxi_visible_to_students'] = payload['visible_to_students']
    if 'taught_on' in payload:
        taught = None
        if payload['taught_on']:
            taught, error = parse_datetime(payload['taught_on'], 'taught_on')
            if error:
                return None, error
        vals['bxi_taught_on'] = taught or False
    if 'syllabus_chapter_id' in payload:
        chapter, error = resolve_record(env, 'bxi.syllabus.chapter', payload['syllabus_chapter_id'],
                                        'syllabus_chapter_id')
        if error:
            return None, error
        vals['bxi_chapter_id'] = chapter.id or False
        if chapter:
            vals.setdefault('chapter', chapter.name)
    if 'session_id' in payload:
        session, error = resolve_record(env, 'op.session', payload['session_id'], 'session_id')
        if error:
            return None, error
        if session:
            teacher = school_context(env)['faculty']
            if not _is_coordinator_or_manager(env.user) and session.faculty_id != teacher:
                return None, api_error('session_id is not one of your periods.', status=400,
                                       code='invalid_session_id')
            vals['bxi_session_id'] = session.id
            vals.setdefault('bxi_taught_on', session.start_datetime)
        else:
            vals['bxi_session_id'] = False
    if 'topic' in payload:
        vals['bxi_topic'] = str(payload.get('topic') or '').strip()[:200] or False
    if 'instructions' in payload:
        vals['bxi_instructions'] = str(payload.get('instructions') or '').strip() or False
    return vals, None


def _check_note_links(note):
    """An error when the note's chapter or period is not from its class and
    subject."""
    chapter, session = note.bxi_chapter_id, note.bxi_session_id
    if chapter and (chapter.class_id, chapter.subject_id) != (note.course_id, note.subject_id):
        return api_error('The syllabus chapter must be from the note\'s class and subject.', status=400,
                         code='chapter_mismatch')
    if session and (session.course_id != note.course_id or session.subject_id != note.subject_id
                    or (note.batch_ids and session.batch_id not in note.batch_ids)):
        return api_error('The lecture must be a period of the note\'s class, section and subject.', status=400,
                         code='session_mismatch')
    return None


def _match_period(env, teacher, course, subject, sections, day, time_text=None):
    """The teacher's period of this class and subject on `day` (and at
    `time_text`'s start, e.g. "10:00 am - 11:00 am", when there are
    several): the lecture the notes are for, or an empty record."""
    if not teacher:
        return env['op.session']
    domain = [('faculty_id', '=', teacher.id), ('course_id', '=', course.id), ('subject_id', '=', subject.id),
              ('session_date', '=', day), ('state', '!=', 'cancel')]
    if sections:
        domain.append(('batch_id', 'in', sections.ids))
    sessions = env['op.session'].sudo().search(domain, order='start_datetime')
    if len(sessions) > 1 and time_text:
        found = re.search(r'(\d{1,2})[:.](\d{2})\s*([ap]\.?m)?', str(time_text).lower())
        if found:
            hour, minute = int(found.group(1)), int(found.group(2))
            if found.group(3) and found.group(3).startswith('p') and hour < 12:
                hour += 12
            elif found.group(3) and found.group(3).startswith('a') and hour == 12:
                hour = 0
            sessions = sessions.filtered(lambda s: (lambda t: (t.hour, t.minute) == (hour, minute))(
                fields.Datetime.context_timestamp(s, s.start_datetime)))
    return sessions if len(sessions) == 1 else env['op.session']


def _note_spec(note, reference_files=None):
    from odoo.addons.bxi_teacher_workspace.models.ai_writer import attachment_text
    return {
        'class_name': note.course_id.name, 'subject_name': note.subject_id.name,
        'chapter': note.bxi_chapter_id.name or note.chapter or None, 'topic': note.bxi_topic or note.name,
        'format_style': note.bxi_format_style or 'detailed', 'instructions': note.bxi_instructions,
        'reference_text': '\n\n'.join(filter(None, (attachment_text(a) for a in note.bxi_reference_ids)))[:12000],
    }


def _apply_generated(note, generated, keep_title):
    vals = {
        'summary': generated['summary'] or False,
        'key_points': '\n'.join(generated['key_points']) or False,
        'content': generated['content_html'] or False,
        'bxi_approved': False, 'bxi_approved_by': False, 'bxi_approved_on': False,
    }
    if not keep_title:
        vals['name'] = generated['title']
    note.write(vals)


def _full_note(note):
    return dict(_note_dict(note, detail=True), **note_extra(note))


# -- Visual content ---------------------------------------------------------------


def _visual_dict(content, detail=True):
    attachment = content.attachment_id
    data = {
        'id': content.id,
        'title': content.name,
        'content_type': content.content_type,
        'class': ref(content.class_id),
        'sections': [ref(b) for b in content.batch_ids],
        'subject': ref(content.subject_id),
        'chapter': ref(content.chapter_id),
        'topic': content.topic or None,
        'teacher': ref(content.teacher_id),
        'source': {
            'kind': 'file' if attachment else ('url' if content.url else None),
            'url': '/api/v1/visual-content/%d/file' % content.id if attachment else (content.url or None),
            'file': {'name': attachment.name, 'mimetype': attachment.mimetype, 'size': attachment.file_size}
            if attachment else None,
        },
        'mode': content.mode,
        'state': content.state,
        'publish_date': date_str(content.publish_date),
        'updated_at': date_str(content.write_date),
        'label_count': len(content.label_ids),
    }
    if detail:
        data.update({
            'explanation': content.explanation or None,
            'labels': [{'id': l.id, 'text': l.text, 'description': l.description or None, 'x': l.x, 'y': l.y,
                        'sequence': l.sequence} for l in content.label_ids],
            'interactions': {'zoom': content.enable_zoom, 'show_labels': content.show_labels,
                             'step_through': content.enable_step_through},
        })
    return data


def _visual_vals(env, payload, content=None):
    vals = {}
    if 'title' in payload:
        title = str(payload.get('title') or '').strip()
        if not title:
            return None, api_error('title cannot be empty.', status=400, code='missing_title')
        vals['name'] = title[:200]
    for key, model, field in (('class_id', 'op.course', 'class_id'), ('subject_id', 'op.subject', 'subject_id'),
                              ('chapter_id', 'bxi.syllabus.chapter', 'chapter_id')):
        if key in payload:
            record, error = resolve_record(env, model, payload[key], key)
            if error:
                return None, error
            if not record and key != 'chapter_id':
                return None, api_error('%s is required.' % key, status=400, code='missing_%s' % key)
            vals[field] = record.id or False
    if 'section_ids' in payload:
        sections, error = resolve_records(env, 'op.batch', payload['section_ids'] or [], 'section_ids')
        if error:
            return None, error
        vals['batch_ids'] = [(6, 0, sections.ids)]
    if 'content_type' in payload:
        if payload['content_type'] not in TYPES:
            return None, api_error('content_type must be one of %s.' % ', '.join(TYPES), status=400,
                                   code='invalid_content_type')
        vals['content_type'] = payload['content_type']
    if 'mode' in payload:
        if payload['mode'] not in MODES:
            return None, api_error('mode must be view_only or interactive.', status=400, code='invalid_mode')
        vals['mode'] = payload['mode']
    for key in ('topic', 'explanation'):
        if key in payload:
            vals[key] = str(payload.get(key) or '').strip() or False
    if 'url' in payload:
        url = str(payload.get('url') or '').strip()
        if url and not url.lower().startswith(('https://', 'http://')):
            return None, api_error('url must start with http:// or https://.', status=400, code='invalid_url')
        vals['url'] = url or False
    interactions = payload.get('interactions')
    if interactions is not None:
        if not isinstance(interactions, dict):
            return None, api_error('interactions must be an object.', status=400, code='invalid_interactions')
        for key, field in (('zoom', 'enable_zoom'), ('show_labels', 'show_labels'),
                           ('step_through', 'enable_step_through')):
            if key in interactions:
                if not isinstance(interactions[key], bool):
                    return None, api_error('interactions.%s must be true or false.' % key, status=400,
                                           code='invalid_interactions')
                vals[field] = interactions[key]
    if 'labels' in payload:
        labels = payload['labels'] or []
        if not isinstance(labels, list) or len(labels) > MAX_LABELS:
            return None, api_error('labels must be a list of at most %d labels.' % MAX_LABELS, status=400,
                                   code='invalid_labels')
        lines = [(5, 0, 0)]
        for index, label in enumerate(labels, start=1):
            if not isinstance(label, dict) or not str(label.get('text') or '').strip():
                return None, api_error('Every label needs text.', status=400, code='invalid_labels')
            try:
                x, y = float(label.get('x') or 0), float(label.get('y') or 0)
            except (TypeError, ValueError):
                return None, api_error('A label\'s x and y must be numbers.', status=400, code='invalid_labels')
            lines.append((0, 0, {'text': str(label['text']).strip()[:200], 'x': x, 'y': y, 'sequence': index * 10,
                                 'description': str(label.get('description') or '').strip() or False}))
        vals['label_ids'] = lines
    return vals, None


def _can_edit_visual(env, content):
    return _is_coordinator_or_manager(env.user) or _is_staff(env.user) or (
        content.teacher_id and content.teacher_id.user_id == env.user)


class BxiApiSupportTeacherContentController(http.Controller):

    # -- Smart Book Curriculum ----------------------------------------------------

    @http.route('/api/v1/teacher/curriculum', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def curriculum(self, **kwargs):
        """The subject cards for the classes and subjects you teach
        (coordinators: all): ?academic_year_id (default the current year),
        ?class_id, ?subject_id, ?curriculum_id, ?q. Each card has the
        board's subject code, total time, total marks, the topics (the
        syllabus chapters, with done for your sections), the exam date and
        the smart books. A subject the office has not described yet shows
        with its chapters only (has_details false)."""
        cards, filters, error = curriculum_cards(request.env, kwargs)
        if error:
            return error
        return api_response({'filters': filters, 'cards': cards})

    @http.route('/api/v1/teacher/curriculum/export', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def curriculum_export(self, **kwargs):
        """The cards as ?format=pdf (default) or xlsx, same filters."""
        env = request.env
        cards, filters, error = curriculum_cards(env, kwargs)
        if error:
            return error
        fmt = kwargs.get('format') or 'pdf'
        if fmt not in ('pdf', 'xlsx'):
            return api_error('format must be pdf or xlsx.', status=400, code='invalid_format')
        year = filters['academic_year']['name'] if filters['academic_year'] else ''
        if fmt == 'pdf':
            report = {'cards': cards, 'academic_year': year, 'generated_on': date_str(fields.Datetime.now())}
            pdf, _type = env['ir.actions.report'].sudo()._render_qweb_pdf(
                'bxi_teacher_workspace.action_report_curriculum', [], data={'report': report})
            return api_file_response(pdf, 'Curriculum %s.pdf' % year.replace('/', '-'))
        import xlsxwriter
        buffer = io.BytesIO()
        book = xlsxwriter.Workbook(buffer, {'in_memory': True})
        sheet = book.add_worksheet('Curriculum')
        bold = book.add_format({'bold': True})
        headers = ['Class', 'Subject', 'Code', 'Curriculum', 'Syllabus Year', 'Exam Duration', 'Total Marks',
                   'Theory', 'Internal', 'Exam Date', 'Topics']
        for col, header in enumerate(headers):
            sheet.write(0, col, header, bold)
        for row, card in enumerate(cards, start=1):
            values = [card['class']['name'], card['subject']['name'], card['code'] or '',
                      card['curriculum']['name'] if card['curriculum'] else '', card['syllabus_year'] or '',
                      card['total_time_label'] or '', card['total_marks'] or '', card['theory_marks'] or '',
                      card['internal_marks'] or '', card['exam_date'] or '',
                      ', '.join(t['name'] for t in card['topics'])]
            for col, value in enumerate(values):
                sheet.write(row, col, value)
        sheet.set_column(0, 1, 18)
        sheet.set_column(10, 10, 60)
        book.close()
        return api_file_response(buffer.getvalue(), 'Curriculum %s.xlsx' % year.replace('/', '-'),
                                 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')

    def _office(self):
        if not _is_staff(request.env.user):
            return api_error('Only the academic office can set up curriculum subjects.', status=403,
                             code='forbidden')
        return None

    @http.route('/api/v1/academic/curriculum-subjects', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def curriculum_subjects(self, **kwargs):
        """The office's list: ?curriculum_id, ?class_id, ?subject_id,
        ?academic_year_id, ?q (code or subject), paging."""
        error = self._office()
        if error:
            return error
        limit, offset, error = parse_pagination(kwargs)
        if error:
            return error
        domain = []
        for key in ('curriculum_id', 'class_id', 'subject_id', 'academic_year_id'):
            if kwargs.get(key):
                model = {'curriculum_id': 'bxi.curriculum', 'class_id': 'op.course', 'subject_id': 'op.subject',
                         'academic_year_id': 'op.academic.year'}[key]
                record, error = resolve_record(request.env, model, kwargs[key], key)
                if error:
                    return error
                domain.append((key, '=', record.id))
        if kwargs.get('q'):
            domain += ['|', ('code', 'ilike', kwargs['q']), ('subject_id.name', 'ilike', kwargs['q'])]
        Card = request.env['bxi.curriculum.subject'].sudo()
        total = Card.search_count(domain)
        return api_response({'curriculum_subjects': [_curriculum_subject_dict(c) for c in Card.search(
            domain, limit=limit, offset=offset)]}, meta={'total': total, 'limit': limit, 'offset': offset})

    @http.route('/api/v1/academic/curriculum-subjects', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def create_curriculum_subject(self, **kwargs):
        """{"curriculum_id", "class_id", "subject_id", "academic_year_id"?,
        "code"?, "syllabus_year"?, "exam_duration"? (minutes),
        "total_marks"?, "theory_marks"?, "internal_marks"?, "exam_date"?,
        "description"?}"""
        error = self._office()
        if error:
            return error
        payload = json_body() or {}
        for key in ('curriculum_id', 'class_id', 'subject_id'):
            if not payload.get(key):
                return api_error('%s is required.' % key, status=400, code='missing_%s' % key)
        vals, error = _curriculum_subject_vals(request.env, payload)
        if error:
            return error
        card, error = atomic(lambda: request.env['bxi.curriculum.subject'].sudo().create(vals))
        if error:
            return error
        return api_response(_curriculum_subject_dict(card), status=201)

    @http.route('/api/v1/academic/curriculum-subjects/<int:card_id>', type='http', auth='public', methods=['GET'],
                csrf=False)
    @require_auth
    def curriculum_subject(self, card_id, **kwargs):
        error = self._office()
        if error:
            return error
        card = request.env['bxi.curriculum.subject'].sudo().with_context(active_test=False).browse(card_id).exists()
        if not card:
            return api_error('Curriculum subject not found.', status=404, code='not_found')
        return api_response(_curriculum_subject_dict(card))

    @http.route('/api/v1/academic/curriculum-subjects/<int:card_id>/<any("update", "delete"):action>', type='http',
                auth='public', methods=['POST'], csrf=False)
    @require_auth
    def change_curriculum_subject(self, card_id, action, **kwargs):
        """update: any create key; delete."""
        error = self._office()
        if error:
            return error
        card = request.env['bxi.curriculum.subject'].sudo().with_context(active_test=False).browse(card_id).exists()
        if not card:
            return api_error('Curriculum subject not found.', status=404, code='not_found')
        if action == 'delete':
            card.unlink()
            return api_response({'id': card_id, 'deleted': True})
        vals, error = _curriculum_subject_vals(request.env, json_body() or {})
        if error:
            return error
        _done, error = atomic(lambda: card.write(vals))
        if error:
            return error
        return api_response(_curriculum_subject_dict(card))

    # -- Auto Notes ---------------------------------------------------------------

    @http.route('/api/v1/teacher/notes/generate', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def generate_notes(self, **kwargs):
        """The Notes Generator: {"section_id" (the Class dropdown, e.g.
        10A; or "class_id" with "section_ids"), "subject_id",
        "instructions" (Teacher Highlights), "topic"? / "syllabus_chapter_id"?
        (at least one of these three), "format_style"? (simple |
        exam_ready | bullet | concept_examples - the four radio buttons,
        default simple; detailed | concise | qa still work),
        "date_taught"? (DD/MM/YYYY or YYYY-MM-DD) and "time"? ("10:00 am -
        11:00 am") - the period they match becomes the lecture - or
        "session_id" / "lecture_id", "taught_on"?, "visible_to_students"?
        (default true), "download_format"? (pdf | online | both, default
        both), "title"?, "attachments"? (reference files)}.

        The AI writes the notes as an unsaved draft (in_library false):
        preview_text is the Notes Preview box. Then regenerate, edit
        (/notes/<id>/update), approve, and Save to Notes Library
        (/teacher/notes/<id>/save) or Publish (/notes/<id>/publish);
        Cancel (/teacher/notes/<id>/discard) throws it away. 502 ai_error
        when the AI fails."""
        env = request.env
        payload, files, error = parse_request(10 * 1024 * 1024)
        if error:
            return error
        error = check_files(files)
        if error:
            return error
        if payload.get('section_id') and not payload.get('section_ids'):
            payload['section_ids'] = [payload['section_id']]
            if not payload.get('class_id'):
                section, error = resolve_record(env, 'op.batch', payload['section_id'], 'section_id')
                if error:
                    return error
                payload['class_id'] = section.course_id.id
        if isinstance(payload.get('section_ids'), str):
            try:
                payload['section_ids'] = json.loads(payload['section_ids'])
            except ValueError:
                return api_error('section_ids must be JSON.', status=400, code='invalid_section_ids')
        for key in ('visible_to_students',):
            if isinstance(payload.get(key), str):
                payload[key] = is_true(payload[key])
        context = school_context(env)
        coordinator = _is_coordinator_or_manager(env.user)
        if not (context['faculty'] or coordinator):
            return api_error('Only teachers and coordinators can write notes.', status=403, code='forbidden')
        for key in ('class_id', 'subject_id'):
            if not payload.get(key):
                return api_error('%s is required.' % key, status=400, code='missing_%s' % key)
        if not any(str(payload.get(key) or '').strip() for key in ('topic', 'syllabus_chapter_id', 'instructions')):
            return api_error('Describe what was covered in the class (instructions), or give a topic.', status=400,
                             code='missing_topic')
        course, error = resolve_record(env, 'op.course', payload['class_id'], 'class_id')
        if error:
            return error
        subject, error = resolve_record(env, 'op.subject', payload['subject_id'], 'subject_id')
        if error:
            return error
        if not coordinator and not _teaches(env, context, course.id, subject.id):
            return api_error('You do not teach this subject in this class.', status=403, code='not_your_subject')
        sections, error = resolve_records(env, 'op.batch', payload.get('section_ids') or [], 'section_ids')
        if error:
            return error
        if sections.filtered(lambda b: b.course_id != course):
            return api_error('Every section must belong to the class.', status=400, code='section_not_in_class')
        if payload.get('date_taught') and not (payload.get('session_id') or payload.get('lecture_id')):
            day, error = _screen_date(payload, 'date_taught')
            if error:
                return error
            period = _match_period(env, context['faculty'], course, subject, sections, day, payload.get('time'))
            if period:
                payload['session_id'] = period.id
            elif not payload.get('taught_on'):
                payload['taught_on'] = fields.Datetime.to_string(
                    env['bxi.academic.planner'].sudo()._utc_bounds(day, day)[0])
        vals, error = note_settings_vals(env, payload)
        if error:
            return error
        vals.setdefault('bxi_format_style', 'simple')
        if not vals.get('bxi_topic') and vals.get('bxi_session_id'):
            vals['bxi_topic'] = _lesson_topic(env, env['op.session'].sudo().browse(vals['bxi_session_id'])) or False
        vals.update({
            'bxi_in_library': False,
            'name': str(payload.get('title') or payload.get('topic') or '').strip()[:200] or _('Notes'),
            'course_id': course.id, 'subject_id': subject.id, 'batch_ids': [(6, 0, sections.ids)],
            'faculty_id': context['faculty'].id or False, 'bxi_source': 'ai', 'state': 'draft',
        })
        if not vals['faculty_id']:
            return api_error('teacher_id is required.', status=400, code='missing_teacher_id')

        def create():
            note = env['bxi.study.note'].sudo().create(vals)
            error = _check_note_links(note)
            if error:
                raise _LinkError(error)
            references = store_files(files, 'bxi.study.note', note.id)
            note.bxi_reference_ids = [(6, 0, references.ids)]
            generated = run_ai(env['bxi.teacher.ai'].sudo().generate_notes, _note_spec(note))
            _apply_generated(note, generated, keep_title=bool(payload.get('title')))
            return note

        try:
            note, error = ai_atomic(create)
        except _LinkError as exc:
            return exc.response
        if error:
            return error
        return api_response(_full_note(note), status=201)

    def _own_note(self, note_id):
        env = request.env
        note = env['bxi.study.note'].sudo().browse(note_id).exists()
        if not note:
            return None, api_error('Note not found.', status=404, code='not_found')
        teacher = school_context(env)['faculty']
        if not (_is_coordinator_or_manager(env.user) or (teacher and note.faculty_id == teacher)):
            return None, api_error('Not authorized for this note.', status=403, code='forbidden')
        return note, None

    @http.route('/api/v1/notes/<int:note_id>/regenerate', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def regenerate_notes(self, note_id, **kwargs):
        """{"format_style"?, "instructions"?, "topic"?}: the AI writes the
        note again (its approval is cleared). A published note goes back to
        draft first."""
        note, error = self._own_note(note_id)
        if error:
            return error
        if note.state == 'published':
            return api_error('Unpublish the note before regenerating it.', status=400, code='note_published')
        vals, error = note_settings_vals(request.env, {k: v for k, v in (json_body() or {}).items()
                                                       if k in ('format_style', 'instructions', 'topic')})
        if error:
            return error

        def run():
            note.write(vals)
            generated = run_ai(request.env['bxi.teacher.ai'].sudo().generate_notes, _note_spec(note))
            _apply_generated(note, generated, keep_title=True)
            return True

        _done, error = ai_atomic(run)
        if error:
            return error
        return api_response(_full_note(note))

    @http.route('/api/v1/notes/<int:note_id>/approve', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def approve_notes(self, note_id, **kwargs):
        """The teacher has checked the notes."""
        note, error = self._own_note(note_id)
        if error:
            return error
        note.action_bxi_approve()
        return api_response(_full_note(note))

    @http.route('/api/v1/notes/<int:note_id>/publish', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def publish_notes(self, note_id, **kwargs):
        """Publish Notes: {"visible_to_students"?, "session_id"? /
        "lecture_id"? (Attached to), "taught_on"?, "download_format"? (pdf
        | online | both)}: approve, keep in the Notes Library and publish.
        Students of the class (or its sections) are told when the note is
        visible to them."""
        note, error = self._own_note(note_id)
        if error:
            return error
        payload = json_body() or {}
        vals, error = note_settings_vals(request.env, {k: v for k, v in payload.items() if k in PUBLISH_KEYS})
        if error:
            return error
        vals['bxi_in_library'] = True

        def run():
            if vals:
                note.write(vals)
            error = _check_note_links(note)
            if error:
                raise _LinkError(error)
            if not note.bxi_approved:
                note.action_bxi_approve()
            was_published = note.state == 'published'
            if not was_published:
                note.action_publish()
                if note.bxi_visible_to_students:
                    BxiApiSupportStudyNotesController._announce(note)
            return True

        try:
            _done, error = atomic(run)
        except _LinkError as exc:
            return exc.response
        if error:
            return error
        return api_response(_full_note(note))

    @http.route('/api/v1/teacher/notes/<int:note_id>/save', type='http', auth='public', methods=['POST'],
                csrf=False)
    @require_auth
    def save_notes(self, note_id, **kwargs):
        """Save to Notes Library: keeps the note (still a draft, not shown to
        students) with the screen's settings - {"visible_to_students"?,
        "session_id"? / "lecture_id"?, "taught_on"?, "download_format"?,
        "format_style"?}. Saving does not approve it."""
        note, error = self._own_note(note_id)
        if error:
            return error
        payload = json_body() or {}
        vals, error = note_settings_vals(request.env, {k: v for k, v in payload.items()
                                                       if k in PUBLISH_KEYS + ('format_style',)})
        if error:
            return error
        vals['bxi_in_library'] = True

        def run():
            note.write(vals)
            error = _check_note_links(note)
            if error:
                raise _LinkError(error)
            return True

        try:
            _done, error = atomic(run)
        except _LinkError as exc:
            return exc.response
        if error:
            return error
        return api_response(_full_note(note))

    @http.route('/api/v1/teacher/notes/<int:note_id>/discard', type='http', auth='public', methods=['POST'],
                csrf=False)
    @require_auth
    def discard_notes(self, note_id, **kwargs):
        """Cancel: throws away notes the AI has just written that were never
        saved or published. A saved note is deleted with /notes/<id>/delete
        instead (409 already_saved here)."""
        note, error = self._own_note(note_id)
        if error:
            return error
        if note.bxi_in_library or note.state == 'published':
            return api_error('These notes are saved in the Notes Library: delete them there instead.', status=409,
                             code='already_saved')
        references = note.bxi_reference_ids
        note.unlink()
        references.filtered(lambda a: a.res_model == 'bxi.study.note' and a.res_id == note_id).unlink()
        return api_response({'id': note_id, 'discarded': True})

    @http.route('/api/v1/teacher/notes/options', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def notes_options(self, **kwargs):
        """The Notes Generator's dropdowns: Class (your sections, e.g. 10A)
        with the subjects you teach there; for ?section_id, ?subject_id and
        ?date (default today): the periods that day (the Time dropdown and
        the lecture the date and time pick), and Attached to - that day's
        periods first ("Today's Lecture"), then the 14 days before, each
        named by its lesson plan topic; the syllabus chapters; the four
        notes styles; the download formats; defaults and the instructions
        hint."""
        env = request.env
        teacher, _staff, error = teacher_scope(env, kwargs)
        if error:
            return error
        pairs = teaching_pairs(env, teacher)
        sections = {}
        for batch, subject in pairs:
            entry = sections.setdefault(batch.id, {'id': batch.id, 'name': '%s%s' % (
                batch.course_id.name or '', (' ' + batch.name) if batch.name else ''),
                'section': ref(batch), 'class': ref(batch.course_id), 'subjects': []})
            entry['subjects'].append(ref(subject))
        data = {
            'classes': list(sections.values()),
            'styles': [{'key': key, 'label': dict(FORMAT_STYLES)[key]} for key in SCREEN_STYLES],
            'download_formats': [{'key': key, 'label': label} for key, label in DOWNLOAD_FORMATS],
            'defaults': {'format_style': 'simple', 'visible_to_students': True, 'download_format': 'both',
                         'attached_to': None, 'period': None},
            'instructions_hint': INSTRUCTIONS_HINT,
            'instructions_example': INSTRUCTIONS_EXAMPLE,
            'periods': [],
            'lectures': [],
            'chapters': [],
        }
        if not (kwargs.get('section_id') and kwargs.get('subject_id')):
            return api_response(data)
        section, error = resolve_record(env, 'op.batch', kwargs['section_id'], 'section_id')
        if error:
            return error
        subject, error = resolve_record(env, 'op.subject', kwargs['subject_id'], 'subject_id')
        if error:
            return error
        if (section, subject) not in pairs:
            return forbidden()
        day = fields.Date.context_today(env.user)
        if kwargs.get('date'):
            day, error = _screen_date(kwargs, 'date')
            if error:
                return error
        Session = env['op.session'].sudo()
        base = [('faculty_id', '=', teacher.id), ('batch_id', '=', section.id), ('subject_id', '=', subject.id),
                ('state', '!=', 'cancel')]
        todays = Session.search(base + [('session_date', '=', day)], order='start_datetime')
        earlier = Session.search(base + [('session_date', '<', day), ('session_date', '>=', day - timedelta(days=14))],
                                 order='start_datetime desc')

        def period(session):
            start = fields.Datetime.context_timestamp(session, session.start_datetime)
            end = fields.Datetime.context_timestamp(session, session.end_datetime)
            return {'id': session.id, 'date': date_str(session.session_date),
                    'label': '%s - %s' % (start.strftime('%I:%M %p').lstrip('0').lower(),
                                          end.strftime('%I:%M %p').lstrip('0').lower()),
                    'start_datetime': date_str(session.start_datetime), 'end_datetime': date_str(session.end_datetime)}

        data['periods'] = [period(s) for s in todays]
        data['lectures'] = [dict(period(s), label=lecture_label(s, today=day), time=period(s)['label'],
                                 topic=_lesson_topic(env, s)) for s in todays | earlier]
        if todays:
            data['defaults'].update(attached_to=todays[0].id, period=todays[0].id)
        Chapter = env['bxi.syllabus.chapter'].sudo()
        year = Chapter._default_academic_year()
        data['chapters'] = [{'id': c.id, 'name': c.name, 'code': c.code or None} for c in Chapter.search(
            [('class_id', '=', section.course_id.id), ('subject_id', '=', subject.id)]
            + ([('academic_year_id', '=', year.id)] if year else []), order='sequence, id')]
        data.update(section=ref(section), subject=ref(subject), date=date_str(day))
        return api_response(data)

    @http.route('/api/v1/notes/<int:note_id>/download', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def download_notes(self, note_id, **kwargs):
        """?format=pdf (default) | docx."""
        note, error = self._own_note(note_id)
        if error:
            return error
        fmt = kwargs.get('format') or 'pdf'
        if fmt == 'pdf':
            return note_pdf_response(note)
        if fmt != 'docx':
            return api_error('format must be pdf or docx.', status=400, code='invalid_format')
        return api_file_response(note._bxi_docx(), 'Note - %s.docx' % note.name.replace('/', '-'),
                                 'application/vnd.openxmlformats-officedocument.wordprocessingml.document')

    @http.route('/api/v1/teacher/notes/lectures', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def lectures(self, **kwargs):
        """Your periods to attach notes to: ?class_id, ?subject_id,
        ?section_id, ?date_from / ?date_to (default the last 14 days to
        today)."""
        env = request.env
        teacher, _staff, error = teacher_scope(env, kwargs)
        if error:
            return error
        from .teacher_insights import date_range
        date_from, date_to, error = date_range(env, kwargs, default_days=14)
        if error:
            return error
        domain = [('faculty_id', '=', teacher.id), ('session_date', '>=', date_from), ('session_date', '<=', date_to),
                  ('state', '!=', 'cancel')]
        for key, field, model in (('class_id', 'course_id', 'op.course'), ('subject_id', 'subject_id', 'op.subject'),
                                  ('section_id', 'batch_id', 'op.batch')):
            if kwargs.get(key):
                record, error = resolve_record(env, model, kwargs[key], key)
                if error:
                    return error
                domain.append((field, '=', record.id))
        sessions = env['op.session'].sudo().search(domain, order='start_datetime desc', limit=100)
        return api_response({'lectures': [{
            'id': s.id, 'label': lecture_label(s), 'topic': _lesson_topic(env, s),
            'date': date_str(s.session_date), 'start_datetime': date_str(s.start_datetime),
            'end_datetime': date_str(s.end_datetime), 'subject': ref(s.subject_id), 'class': ref(s.course_id),
            'section': ref(s.batch_id), 'period': s.timing_id.display_name if s.timing_id else None,
        } for s in sessions]})

    # -- Interactive Visual Content ------------------------------------------------

    def _visual(self, content_id, edit=True):
        env = request.env
        content = env['bxi.visual.content'].sudo().browse(content_id).exists()
        if not content or not content.active:
            return None, api_error('Visual content not found.', status=404, code='not_found')
        if edit and not _can_edit_visual(env, content):
            return None, api_error('Not authorized for this content.', status=403, code='forbidden')
        return content, None

    @http.route('/api/v1/teacher/visual-content', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def visual_list(self, **kwargs):
        """Your visual content (coordinators: all): ?class_id, ?subject_id,
        ?chapter_id, ?content_type, ?state=draft|published, ?q, paging."""
        env = request.env
        teacher, staff, error = teacher_scope(env, kwargs, required=False)
        if error:
            return error
        limit, offset, error = parse_pagination(kwargs)
        if error:
            return error
        domain = [('teacher_id', '=', teacher.id)] if teacher else []
        for key, model in (('class_id', 'op.course'), ('subject_id', 'op.subject'),
                           ('chapter_id', 'bxi.syllabus.chapter')):
            if kwargs.get(key):
                record, error = resolve_record(env, model, kwargs[key], key)
                if error:
                    return error
                domain.append((key, '=', record.id))
        if kwargs.get('content_type'):
            if kwargs['content_type'] not in TYPES:
                return api_error('content_type must be one of %s.' % ', '.join(TYPES), status=400,
                                 code='invalid_content_type')
            domain.append(('content_type', '=', kwargs['content_type']))
        if kwargs.get('state'):
            if kwargs['state'] not in ('draft', 'published'):
                return api_error('state must be draft or published.', status=400, code='invalid_state')
            domain.append(('state', '=', kwargs['state']))
        if kwargs.get('q'):
            domain += ['|', ('name', 'ilike', kwargs['q']), ('topic', 'ilike', kwargs['q'])]
        Content = env['bxi.visual.content'].sudo()
        total = Content.search_count(domain)
        return api_response({'visual_content': [_visual_dict(c, detail=False) for c in Content.search(
            domain, limit=limit, offset=offset)]}, meta={'total': total, 'limit': limit, 'offset': offset})

    @http.route('/api/v1/teacher/visual-content', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def visual_create(self, **kwargs):
        """{"title", "class_id", "subject_id", "content_type" (diagram |
        animation | chart | simulation), a file (multipart, or base64
        "attachments": [one file]) and/or "url", "section_ids"?,
        "chapter_id"?, "topic"?, "explanation"?, "labels"? [{text, x, y
        (0-100 %), description?}], "interactions"? {zoom, show_labels,
        step_through}, "mode"? (view_only | interactive), "publish"?}. In
        multipart, send labels, interactions and section_ids as JSON text."""
        env = request.env
        payload, files, error = parse_request(MAX_FILE_BYTES)
        if error:
            return error
        if len(files) > 1:
            return api_error('Send one file.', status=400, code='too_many_files')
        error = check_images(files)
        if error:
            return error
        for key in ('labels', 'interactions', 'section_ids'):
            if isinstance(payload.get(key), str):
                try:
                    payload[key] = json.loads(payload[key])
                except ValueError:
                    return api_error('%s must be JSON.' % key, status=400, code='invalid_%s' % key)
        context = school_context(env)
        coordinator = _is_coordinator_or_manager(env.user)
        if not (context['faculty'] or coordinator):
            return api_error('Only teachers and coordinators can add visual content.', status=403,
                             code='forbidden')
        for key in ('title', 'class_id', 'subject_id', 'content_type'):
            if not payload.get(key):
                return api_error('%s is required.' % key, status=400, code='missing_%s' % key)
        vals, error = _visual_vals(env, payload)
        if error:
            return error
        if not coordinator and not _teaches(env, context, vals['class_id'], vals['subject_id']):
            return api_error('You do not teach this subject in this class.', status=403, code='not_your_subject')
        vals['teacher_id'] = context['faculty'].id or False

        def create():
            content = env['bxi.visual.content'].sudo().create(vals)
            if files:
                content.attachment_id = store_files(files, 'bxi.visual.content', content.id)
            if _flag(payload.get('publish')):
                content.action_publish()
                self._announce(content)
            return content

        content, error = atomic(create)
        if error:
            return error
        return api_response(_visual_dict(content), status=201)

    @http.route('/api/v1/teacher/visual-content/<int:content_id>', type='http', auth='public', methods=['GET'],
                csrf=False)
    @require_auth
    def visual_get(self, content_id, **kwargs):
        content, error = self._visual(content_id)
        if error:
            return error
        return api_response(_visual_dict(content))

    @http.route('/api/v1/teacher/visual-content/<int:content_id>/update', type='http', auth='public',
                methods=['POST'], csrf=False)
    @require_auth
    def visual_update(self, content_id, **kwargs):
        """Any create key ("labels" replaces them all), a new file, or
        "remove_file": true."""
        env = request.env
        content, error = self._visual(content_id)
        if error:
            return error
        payload, files, error = parse_request(MAX_FILE_BYTES)
        if error:
            return error
        if len(files) > 1:
            return api_error('Send one file.', status=400, code='too_many_files')
        error = check_images(files)
        if error:
            return error
        for key in ('labels', 'interactions', 'section_ids'):
            if isinstance(payload.get(key), str):
                try:
                    payload[key] = json.loads(payload[key])
                except ValueError:
                    return api_error('%s must be JSON.' % key, status=400, code='invalid_%s' % key)
        vals, error = _visual_vals(env, payload, content)
        if error:
            return error
        if ('class_id' in vals or 'subject_id' in vals) and not _is_coordinator_or_manager(env.user):
            context = school_context(env)
            if not _teaches(env, context, vals.get('class_id', content.class_id.id),
                            vals.get('subject_id', content.subject_id.id)):
                return api_error('You do not teach this subject in this class.', status=403,
                                 code='not_your_subject')

        def write():
            old = content.attachment_id
            if files:
                vals['attachment_id'] = store_files(files, 'bxi.visual.content', content.id).id
            elif _flag(payload.get('remove_file')):
                vals['attachment_id'] = False
            content.write(vals)
            if 'attachment_id' in vals and old:
                old.unlink()
            return True

        _done, error = atomic(write)
        if error:
            return error
        return api_response(_visual_dict(content))

    @http.route('/api/v1/teacher/visual-content/<int:content_id>/<any("publish", "unpublish", "delete"):action>',
                type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def visual_action(self, content_id, action, **kwargs):
        """publish (students of the class or its sections are told),
        unpublish (back to draft), delete."""
        content, error = self._visual(content_id)
        if error:
            return error
        if action == 'delete':
            content.active = False
            return api_response({'id': content_id, 'deleted': True})
        if action == 'unpublish':
            content.action_unpublish()
            return api_response(_visual_dict(content))
        was_published = content.state == 'published'
        _done, error = atomic(content.action_publish)
        if error:
            return error
        if not was_published:
            self._announce(content)
        return api_response(_visual_dict(content))

    @staticmethod
    def _announce(content):
        domain = [('course_id', '=', content.class_id.id), ('state', '=', 'running')]
        if content.batch_ids:
            domain.append(('batch_id', 'in', content.batch_ids.ids))
        students = request.env['op.student.course'].sudo().search(domain).student_id
        request.env['bxi.notification'].sudo()._notify(
            students._bxi_family_users(), _('New %(kind)s: %(name)s', kind=dict(CONTENT_TYPES)[content.content_type]
                                            .lower(), name=content.name),
            '%s - %s' % (content.subject_id.name, content.teacher_id.name or ''), category='visual_content',
            record=content)

    @http.route('/api/v1/visual-content/<int:content_id>/file', type='http', auth='public', methods=['GET'],
                csrf=False)
    @require_auth
    def visual_file(self, content_id, **kwargs):
        """The content's file: for its teacher and coordinators, and for the
        students (and parents) it is published to."""
        env = request.env
        content, error = self._visual(content_id, edit=False)
        if error:
            return error
        if not _can_edit_visual(env, content) and not self._student_sees(env, content):
            return forbidden('Not authorized for this content.')
        attachment = content.attachment_id
        if not attachment:
            return api_error('This content has no file.', status=404, code='not_found')
        return api_file_response(attachment.raw or b'', attachment.name,
                                 attachment.mimetype or 'application/octet-stream')

    @staticmethod
    def _student_sees(env, content):
        if content.state != 'published':
            return False
        for student in school_context(env)['students']:
            enrollment = running_enrollment(student)
            if enrollment and content.filtered_domain(content._bxi_student_domain(enrollment)):
                return True
        # A teacher of the class may open published content of colleagues.
        return content.class_id in school_context(env)['teaching_courses']

    @http.route('/api/v1/student/visual-content', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def student_visual_list(self, student_id=None, **kwargs):
        """A student's (or a parent's child's) published visual content:
        ?subject_id, ?chapter_id, ?content_type, paging."""
        env = request.env
        student, error = get_app_student(env, student_id)
        if error:
            return error
        limit, offset, error = parse_pagination(kwargs)
        if error:
            return error
        enrollment = running_enrollment(student)
        if not enrollment:
            return api_response({'visual_content': []}, meta={'total': 0, 'limit': limit, 'offset': offset})
        Content = env['bxi.visual.content'].sudo()
        domain = Content._bxi_student_domain(enrollment)
        for key, model in (('subject_id', 'op.subject'), ('chapter_id', 'bxi.syllabus.chapter')):
            if kwargs.get(key):
                record, error = resolve_record(env, model, kwargs[key], key)
                if error:
                    return error
                domain.append((key, '=', record.id))
        if kwargs.get('content_type'):
            if kwargs['content_type'] not in TYPES:
                return api_error('content_type must be one of %s.' % ', '.join(TYPES), status=400,
                                 code='invalid_content_type')
            domain.append(('content_type', '=', kwargs['content_type']))
        total = Content.search_count(domain)
        return api_response({'visual_content': [_visual_dict(c, detail=False) for c in Content.search(
            domain, limit=limit, offset=offset, order='publish_date desc, id desc')]},
            meta={'total': total, 'limit': limit, 'offset': offset})

    @http.route('/api/v1/student/visual-content/<int:content_id>', type='http', auth='public', methods=['GET'],
                csrf=False)
    @require_auth
    def student_visual(self, content_id, student_id=None, **kwargs):
        env = request.env
        student, error = get_app_student(env, student_id)
        if error:
            return error
        content, error = self._visual(content_id, edit=False)
        if error:
            return error
        enrollment = running_enrollment(student)
        if not enrollment or not content.filtered_domain(content._bxi_student_domain(enrollment)):
            return api_error('Visual content not found.', status=404, code='not_found')
        return api_response(_visual_dict(content))


class _LinkError(Exception):
    def __init__(self, response):
        super().__init__('link error')
        self.response = response
