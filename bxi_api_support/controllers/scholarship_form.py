# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""The scholarship application form of the student app (Continue
Application): how a form is shown - sections with their status, the
personal and academic details, document slots, the program's questions -
and how what the family sends is checked. The routes are in
student_scholarships.py."""
import re

from odoo import _, fields
from odoo.tools import email_normalize
from odoo.tools.mimetypes import guess_mimetype

from odoo.addons.bxi_api.controllers.auth import api_error
from odoo.addons.bxi_school_scholarship.models.application_form import (
    ACADEMIC_FIELDS, PERSONAL_FIELDS, RESULT_MAX, RESULT_SCALES, accepted_types, file_type_of, word_count,
)
from odoo.addons.bxi_school_scholarship.models.student_scholarship_application import DOCUMENT_TYPES

from .common import date_str
from .file_links import signed_link

BASE = '/api/v1/student/scholarships'
LINK_SCOPE = 'bxi_api_support.scholarship_file'
MB = 1024 * 1024
PHONE = re.compile(r'^\+?[0-9][0-9 ()\-]{5,19}$')
# API key -> field of the application.
PERSONAL_KEYS = {'first_name': 'applicant_first_name', 'last_name': 'applicant_last_name',
                 'email': 'applicant_email', 'phone': 'applicant_phone', 'birth_date': 'applicant_birth_date',
                 'address': 'applicant_address'}
ACADEMIC_KEYS = {'school': 'acad_school', 'stream': 'acad_stream', 'class': 'acad_class',
                 'passing_year': 'acad_passing_year', 'result': 'acad_result', 'result_scale': 'acad_result_scale',
                 'test_score': 'acad_test_score', 'achievements': 'acad_achievements'}
KEY_OF = {field: key for key, field in list(PERSONAL_KEYS.items()) + list(ACADEMIC_KEYS.items())}
TEXT_LIMITS = {
    'applicant_first_name': 64, 'applicant_last_name': 64, 'applicant_email': 120, 'applicant_phone': 20,
    'applicant_address': 500, 'acad_school': 150, 'acad_stream': 100, 'acad_class': 64, 'acad_passing_year': 20,
    'acad_test_score': 60, 'acad_achievements': 3000,
}
MAX_SHORT_ANSWER = 300
MAX_LONG_ANSWER = 20000
MAX_MONEY = 10 ** 12


def _invalid(key, message):
    return api_error(message, status=400, code='invalid_%s' % key)


# -- showing a form ---------------------------------------------------------------------


def document_dict(document):
    attachment = document.attachment_id
    return dict({
        'id': document.id, 'doc_type': document.doc_type, 'label': DOCUMENT_TYPES[document.doc_type][0],
        'requirement_id': document.requirement_id.id or None,
        'name': attachment.name, 'mimetype': attachment.mimetype or None, 'size': attachment.file_size,
        'uploaded_at': date_str(document.create_date),
    }, **signed_link(LINK_SCOPE, '%s/files/document/%s' % (BASE[1:], document.id),
                     document.scholarship_id.student_id, 'document', document.id))


def _answer_file_dict(attachment, student):
    return dict({'id': attachment.id, 'name': attachment.name, 'mimetype': attachment.mimetype or None,
                 'size': attachment.file_size},
                **signed_link(LINK_SCOPE, '%s/files/answer/%s' % (BASE[1:], attachment.id), student, 'answer',
                              attachment.id))


def _field_rows(scholarship, spec):
    rows = []
    for field, label, required, kind in spec:
        value = scholarship[field] if scholarship else None
        value = (date_str(value) if kind == 'date' else value) or None
        row = {'key': KEY_OF[field], 'label': label, 'type': kind, 'required': required, 'value': value,
               'read_only': False}
        if field == 'acad_result_scale':
            row['options'] = [{'key': key, 'label': name} for key, name in RESULT_SCALES]
        rows.append(row)
    return rows


def _status(items):
    done = sum(1 for _key, _label, ok in items if ok)
    if done == len(items):
        return 'complete'
    return 'in_progress' if done else 'not_started'


def _document_rules(program, slots):
    rules = [line.strip() for line in (program.document_rules or '').splitlines() if line.strip()]
    if rules or not slots:
        return rules
    types = []
    for slot in slots:
        types += [key for key in accepted_types(slot.file_types) if key not in types]
    return [_('All documents must be in %s format', ', '.join(t.upper() for t in types)),
            _('Maximum file size: %sMB per document', max(slots.mapped('max_mb')))]


def _documents_block(program, scholarship=None):
    slots = program.document_requirement_ids
    documents = scholarship.application_document_ids if scholarship else []
    rows, uploaded = [], 0
    for slot in slots:
        files = [d for d in documents if d.requirement_id == slot]
        ticked = bool(scholarship and slot.legacy_doc_type and scholarship[DOCUMENT_TYPES[slot.legacy_doc_type][1]])
        if slot.required and (files or ticked):
            uploaded += 1
        rows.append({
            'id': slot.id, 'name': slot.name, 'description': slot.description or None, 'required': slot.required,
            'accepted_types': accepted_types(slot.file_types), 'max_mb': slot.max_mb, 'max_files': slot.max_files,
            'status': 'uploaded' if files else ('received_by_office' if ticked else
                                                ('required' if slot.required else 'optional')),
            'files': [document_dict(d) for d in files],
        })
    return {
        'uploaded_count': uploaded,
        'required_count': len(slots.filtered('required')),
        'rules': _document_rules(program, slots),
        'slots': rows,
        'other_files': [document_dict(d) for d in documents if not d.requirement_id],
    }


def _question_row(question, answer=None, student=None):
    kind = question.question_type
    row = {
        'id': question.id, 'label': question.name, 'type': kind, 'required': question.required,
        'help': question.help_text or None, 'placeholder': question.placeholder or None,
        'min_words': (question.min_words or None) if kind == 'text' else None,
        'max_words': (question.max_words or None) if kind == 'text' else None,
        'value': None,
    }
    if kind == 'select':
        row['options'] = [{'id': option.id, 'name': option.name} for option in question.option_ids]
        row['value'] = (answer.option_id.id or None) if answer else None
    elif kind in ('char', 'text'):
        row['value'] = (answer.value_text or None) if answer else None
        if kind == 'text':
            row['word_count'] = word_count(row['value'])
    elif kind in ('number', 'money'):
        row['value'] = answer.value_number if answer and answer._has_value() else None
    elif kind == 'date':
        row['value'] = date_str(answer.value_date) if answer and answer.value_date else None
    else:
        row.update(accepted_types=accepted_types(question.file_types), max_mb=question.max_mb,
                   max_files=question.max_files,
                   files=[_answer_file_dict(a, student) for a in answer.attachment_ids] if answer else [])
    return row


def form_preview(program):
    """What the program will ask, before applying (View Requirements)."""
    sections = []
    if program.form_personal:
        sections.append({'key': 'personal', 'title': _('Personal Information')})
    if program.form_academic:
        sections.append({'key': 'academic', 'title': _('Academic Information')})
    if program.requires_essay:
        sections.append({'key': 'essay', 'title': _('Essay / Statement')})
    if program.document_requirement_ids:
        sections.append({'key': 'documents', 'title': _('Required Documents')})
    question_sections = [{'key': 'questions-%s' % (index + 1), 'title': title,
                          'questions': [_question_row(q) for q in questions]}
                         for index, (title, questions) in enumerate(program._question_sections())]
    sections += [{'key': row['key'], 'title': row['title']} for row in question_sections]
    return {
        'sections': sections,
        'documents': _documents_block(program) if program.document_requirement_ids else None,
        'question_sections': question_sections,
    }


def form_dict(scholarship):
    """The whole form of an application, with what was given so far."""
    program = scholarship.program_id
    student = scholarship.student_id
    sections = scholarship._form_sections()
    answers = {answer.question_id: answer for answer in scholarship.answer_ids}
    personal = _field_rows(scholarship, PERSONAL_FIELDS)
    personal.insert(4, {'key': 'student_id_number', 'label': _('Student ID'), 'type': 'char', 'required': False,
                        'value': student.gr_no or None, 'read_only': True})
    question_sections = []
    for section in sections:
        if 'questions' in section:
            question_sections.append({
                'key': section['key'], 'title': section['title'], 'status': _status(section['items']),
                'questions': [_question_row(q, answers.get(q), student) for q in section['questions']]})
    return {
        'id': scholarship.id,
        'reference': scholarship.name,
        'program': {'id': program.id, 'name': program.name, 'subtitle': program.subtitle or None} if program
        else None,
        'progress': scholarship.progress,
        'sections': [{
            'key': section['key'], 'title': section['title'], 'status': _status(section['items']),
            'required_count': len(section['items']),
            'done_count': sum(1 for _key, _label, ok in section['items'] if ok),
        } for section in sections],
        'personal': {'fields': personal} if program.form_personal else None,
        'academic': {'fields': _field_rows(scholarship, ACADEMIC_FIELDS)} if program.form_academic else None,
        'documents': _documents_block(program, scholarship) if program.document_requirement_ids else None,
        'essay': {'required': True, 'value': scholarship.essay or None,
                  'word_count': word_count(scholarship.essay)} if program.requires_essay else None,
        'question_sections': question_sections,
        'missing': [{'key': key, 'label': label, 'section': section['key']}
                    for section in sections for key, label, ok in section['items'] if not ok],
    }


# -- reading what the family sends ------------------------------------------------------


def _text(key, value, limit):
    if not isinstance(value, str):
        return None, _invalid(key, '%s must be text.' % key)
    value = value.strip()
    if len(value) > limit:
        return None, _invalid(key, '%s is too long (%s characters at most).' % (key, limit))
    return value or False, None


def _number(key, value):
    if isinstance(value, bool) or value is None:
        return None, _invalid(key, '%s must be a number.' % key)
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None, _invalid(key, '%s must be a number.' % key)
    if number != number or number in (float('inf'), float('-inf')):
        return None, _invalid(key, '%s must be a number.' % key)
    return number, None


def _date(key, value):
    if not isinstance(value, str):
        return None, _invalid(key, '%s must be a date (YYYY-MM-DD).' % key)
    try:
        day = fields.Date.from_string(value.strip())
    except ValueError:
        return None, _invalid(key, '%s must be a date (YYYY-MM-DD).' % key)
    return day, None


def _section_vals(section, data, keys, scholarship):
    if not isinstance(data, dict):
        return None, api_error('%s must be an object.' % section, status=400, code='invalid_%s' % section)
    unknown = set(data) - set(keys)
    if unknown:
        return None, api_error('Unknown %s field: %s.' % (section, ', '.join(sorted(unknown))), status=400,
                               code='invalid_field')
    vals = {}
    for key, value in data.items():
        field = keys[key]
        if value in (None, ''):
            vals[field] = 'percent' if field == 'acad_result_scale' else (0.0 if field == 'acad_result' else False)
            continue
        if field == 'applicant_birth_date':
            day, error = _date(key, value)
            if error:
                return None, error
            if day > fields.Date.today() or day.year < 1900:
                return None, _invalid(key, 'birth_date is not a possible date of birth.')
            vals[field] = day
        elif field == 'acad_result':
            number, error = _number(key, value)
            if error:
                return None, error
            vals[field] = number
        elif field == 'acad_result_scale':
            if value not in RESULT_MAX:
                return None, _invalid(key, 'result_scale must be one of: %s.' % ', '.join(RESULT_MAX))
            vals[field] = value
        else:
            text, error = _text(key, value, TEXT_LIMITS[field])
            if error:
                return None, error
            if text and field == 'applicant_email' and not email_normalize(text):
                return None, _invalid(key, 'email is not a valid email address.')
            if text and field == 'applicant_phone' and not PHONE.match(text):
                return None, _invalid(key, 'phone is not a valid phone number.')
            vals[field] = text
    if 'acad_result' in vals or 'acad_result_scale' in vals:
        result = vals.get('acad_result', scholarship.acad_result)
        scale = vals.get('acad_result_scale', scholarship.acad_result_scale) or 'percent'
        if result and not 0 < result <= RESULT_MAX[scale]:
            return None, _invalid('result', 'result must be more than 0 and at most %s for this scale.'
                                  % RESULT_MAX[scale])
    return vals, None


def _answer_vals(question, value):
    """(vals or None to clear, error)."""
    key = 'answer'
    if value in (None, ''):
        return None, None
    kind = question.question_type
    if kind == 'file':
        return None, api_error('%s takes files: upload them to /answers/%s/files.' % (question.name, question.id),
                               status=400, code='invalid_answer')
    if kind in ('char', 'text'):
        text, error = _text(key, value, MAX_SHORT_ANSWER if kind == 'char' else MAX_LONG_ANSWER)
        if error:
            return None, api_error('%s: the answer must be text of at most %s characters.' % (
                question.name, MAX_SHORT_ANSWER if kind == 'char' else MAX_LONG_ANSWER), status=400,
                code='invalid_answer')
        if kind == 'text' and question.max_words and word_count(text) > question.max_words:
            return None, api_error('%s: %s words at most (%s now).' % (
                question.name, question.max_words, word_count(text)), status=400, code='too_many_words')
        return ({'value_text': text} if text else None), None
    if kind == 'select':
        option = question.option_ids.filtered(lambda o: str(o.id) == str(value))
        if not option or isinstance(value, bool):
            return None, api_error('%s: choose one of its options (send the option id).' % question.name,
                                   status=400, code='invalid_answer')
        return {'option_id': option.id}, None
    if kind in ('number', 'money'):
        number, error = _number(key, value)
        if error or (kind == 'money' and not 0 <= number <= MAX_MONEY):
            return None, api_error('%s: send a %s.' % (question.name, 'positive amount' if kind == 'money'
                                                      else 'number'), status=400, code='invalid_answer')
        return {'value_number': number, 'value_text': ('%.2f' % number) if kind == 'money' else repr(number)}, None
    day, error = _date(key, value)
    if error:
        return None, api_error('%s: send a date (YYYY-MM-DD).' % question.name, status=400, code='invalid_answer')
    return {'value_date': day}, None


def parse_form(scholarship, payload):
    """(application vals, [(question, answer vals or None)], error) of a
    Save as Draft / Save & Continue body."""
    unknown = set(payload) - {'personal', 'academic', 'answers', 'essay'}
    if unknown:
        return None, None, api_error('Unknown section: %s.' % ', '.join(sorted(unknown)), status=400,
                                     code='invalid_field')
    program = scholarship.program_id
    vals = {}
    for section, keys, enabled in (('personal', PERSONAL_KEYS, program.form_personal),
                                   ('academic', ACADEMIC_KEYS, program.form_academic)):
        if section not in payload:
            continue
        if not enabled:
            return None, None, api_error('This application does not ask for %s information.' % section,
                                         status=400, code='invalid_field')
        section_vals, error = _section_vals(section, payload[section], keys, scholarship)
        if error:
            return None, None, error
        vals.update(section_vals)
    answers = []
    raw = payload.get('answers')
    if raw is not None:
        if not isinstance(raw, dict):
            return None, None, api_error('answers must be an object {question_id: value}.', status=400,
                                         code='invalid_answers')
        questions = {str(q.id): q for q in program.question_ids.filtered('active')}
        for question_id, value in raw.items():
            question = questions.get(str(question_id))
            if not question:
                return None, None, api_error('Question %s is not part of this application.' % question_id,
                                             status=400, code='invalid_question')
            answer_vals, error = _answer_vals(question, value)
            if error:
                return None, None, error
            answers.append((question, answer_vals))
    return vals, answers, None


def apply_form(scholarship, vals, answers):
    if vals:
        scholarship.write(vals)
    Answer = scholarship.env['bxi.student.scholarship.answer'].sudo()
    existing = {answer.question_id: answer for answer in scholarship.answer_ids}
    for question, answer_vals in answers:
        answer = existing.get(question)
        if answer_vals is None:
            if answer:
                answer.unlink()
            continue
        clean = {'value_text': False, 'value_number': 0.0, 'value_date': False, 'option_id': False}
        clean.update(answer_vals)
        if answer:
            answer.write(clean)
        else:
            Answer.create(dict(clean, scholarship_id=scholarship.id, question_id=question.id))


def check_upload(file, types, max_mb, label, index=0):
    """({name, content, mimetype}, None) or (None, error): the type is read
    from the content, never from the name."""
    content = file['content']
    if not content:
        return None, api_error('%s: the file is empty.' % label, status=400, code='empty_file')
    if len(content) > max_mb * MB:
        return None, api_error('%s: each file must be %s MB or smaller.' % (label, max_mb), status=413,
                               code='file_too_large')
    mimetype = guess_mimetype(content, default='application/octet-stream')
    kind = file_type_of(mimetype)
    if kind not in types:
        return None, api_error('%s accepts %s files.' % (label, ', '.join(t.upper() for t in types)), status=400,
                               code='invalid_file_type')
    name = (file.get('name') or '').replace('\\', '/').rsplit('/', 1)[-1].strip()[:200]
    return {'name': name or '%s-%s.%s' % (label, index + 1, kind), 'content': content, 'mimetype': mimetype}, None
