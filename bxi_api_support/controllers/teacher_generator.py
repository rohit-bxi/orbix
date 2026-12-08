# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""The AI Assignment Generator: the form (type, question counts per kind,
difficulty, marks, due date, reference files) makes a draft with a
summary card and questions; the teacher edits, copies, deletes and
reorders questions (question routes in assessment_authoring.py plus
duplicate here), asks the AI for changes ("Ask anything"), saves it as a
template and publishes it - a Practice Test as an online test, any other
type as homework with the question paper as a PDF.

Generating, regenerating and refining are paid AI calls."""
import json

import pytz

from odoo import _, fields, http
from odoo.exceptions import UserError
from odoo.http import request

from odoo.addons.bxi_api.controllers.auth import api_error, api_file_response, api_response, parse_request, require_auth
from odoo.addons.bxi_teacher_workspace.models.ai_writer import QUESTION_TYPES, attachment_text, split_marks
from odoo.addons.bxi_teacher_workspace.models.assignment_draft import ASSIGNMENT_TYPES, check_publishable

from .assessment import _is_coordinator_or_manager, _session_dict
from .assessment_authoring import _question_dict
from .assignment import _assignment_dict
from .common import (
    atomic, date_str, json_body, parse_datetime, parse_ids, parse_pagination, ref, resolve_record, resolve_records,
    school_context, teacher_permission,
)
from .study_notes import _teaches
from .teacher_ai import ai_atomic, check_files, run_ai, store_files
from .teacher_insights import section_students, teaching_pairs

DIFFICULTIES = ('easy', 'medium', 'hard', 'mixed')
TYPES = tuple(key for key, _label in ASSIGNMENT_TYPES)
MAX_QUESTIONS = 50
# A type ticked on the form without its own count box (True/False on the
# screen) asks for this many.
DEFAULT_COUNTS = {'mcq': 5, 'short_answer': 3, 'long_answer': 2, 'true_false': 5, 'case_based': 1}
TYPE_LABELS = {'mcq': 'MCQ', 'short_answer': 'Short Answer', 'long_answer': 'Long Answer',
               'true_false': 'True/False', 'case_based': 'Case Based'}
DEFAULT_DURATION = 60
DEFAULT_MARKS = 100
MAX_FILE_BYTES = 10 * 1024 * 1024
BASE = '/api/v1/teacher/assignment-generator'


def _draft_dict(exam, detail=True):
    data = {
        'id': exam.id,
        'title': exam.name,
        'class': ref(exam.class_id),
        'subject': ref(exam.subject_id),
        'teacher': ref(exam.teacher_id),
        'chapter': ref(exam.bxi_chapter_id),
        'topic': exam.bxi_topic or None,
        'assignment_type': exam.bxi_assignment_type or None,
        'difficulty': exam.bxi_difficulty or None,
        'duration': exam.duration,
        'due_date': date_str(exam.bxi_due_date),
        'instructions': exam.bxi_instructions or None,
        'learning_objectives': exam.bxi_learning_objectives or None,
        'sections': [ref(b) for b in exam.bxi_batch_ids],
        'is_template': exam.bxi_is_template,
        # A template saved straight from the form has no questions yet:
        # POST .../<id>/regenerate writes them.
        'needs_generation': not exam.question_ids,
        'state': exam.state,
        'published_as': exam.bxi_published_as or None,
        'published_on': date_str(exam.bxi_published_on),
        'summary': exam._bxi_summary(),
        'updated_at': date_str(exam.write_date),
    }
    if detail:
        data.update({
            'question_counts': exam.bxi_question_counts or None,
            'target_marks': exam.bxi_target_marks or None,
            'references': [{'id': a.id, 'name': a.name, 'mimetype': a.mimetype, 'size': a.file_size}
                           for a in exam.bxi_reference_ids],
            'questions': [_question_dict(q) for q in exam.question_ids.sorted(lambda q: (q.sequence, q.id))],
            'chat': [{'id': m.id, 'role': m.role, 'content': m.content or '', 'created_at': date_str(m.create_date)}
                     for m in exam.bxi_conversation_id.message_ids],
            'homework': [_assignment_dict(a) for a in exam.bxi_assignment_ids],
            'online_tests': [_session_dict(s) for s in request.env['bxi.assessment.session'].sudo().search(
                [('exam_id', '=', exam.id)])],
        })
    return data


def _spec(exam):
    return {
        'class_name': exam.class_id.name, 'subject_name': exam.subject_id.name,
        'chapter': exam.bxi_chapter_id.name if exam.bxi_chapter_id else None, 'topic': exam.bxi_topic,
        'difficulty': exam.bxi_difficulty, 'instructions': exam.bxi_instructions,
        'learning_objectives': exam.bxi_learning_objectives,
        'assignment_label': dict(ASSIGNMENT_TYPES).get(exam.bxi_assignment_type or 'homework', '').lower(),
        'reference_text': '\n\n'.join(filter(None, (attachment_text(a) for a in exam.bxi_reference_ids)))[:12000],
    }


def _counts(value):
    """({type: count}, error) from the form's question counts."""
    if not isinstance(value, dict):
        return None, api_error('question_counts must be an object of counts, e.g. {"mcq": 5, "short_answer": 3}.',
                               status=400, code='invalid_question_counts')
    counts = {}
    for key, count in value.items():
        if key not in QUESTION_TYPES:
            return None, api_error('question_counts keys must be %s.' % ', '.join(QUESTION_TYPES), status=400,
                                   code='invalid_question_counts')
        if isinstance(count, bool) or not isinstance(count, int) or count < 0:
            return None, api_error('Each question count must be a whole number, 0 or more.', status=400,
                                   code='invalid_question_counts')
        if count:
            counts[key] = count
    total = sum(counts.values())
    if not total:
        return None, api_error('Ask for at least one question.', status=400, code='invalid_question_counts')
    if total > MAX_QUESTIONS:
        return None, api_error('Ask for at most %d questions at a time.' % MAX_QUESTIONS, status=400,
                               code='invalid_question_counts')
    return counts, None


def _question_types(payload):
    """(question counts, error): the form's "question_types" ticks (a list)
    with "question_counts" for them; a ticked type without a count gets
    its default. Without question_types, question_counts as sent."""
    types = payload.get('question_types')
    counts = payload.get('question_counts')
    if types is None:
        return counts, None
    if not isinstance(types, list) or any(t not in QUESTION_TYPES for t in types):
        return None, api_error('question_types must be a list of %s.' % ', '.join(QUESTION_TYPES), status=400,
                               code='invalid_question_types')
    if not types:
        return None, api_error('Tick at least one question type.', status=400, code='invalid_question_types')
    if counts is not None and not isinstance(counts, dict):
        return None, api_error('question_counts must be an object of counts, e.g. {"mcq": 5, "short_answer": 3}.',
                               status=400, code='invalid_question_counts')
    counts = counts or {}
    return {t: counts[t] if counts.get(t) not in (None, '') else DEFAULT_COUNTS[t] for t in types}, None


def _form_vals(env, payload, exam=None):
    """(vals, error) from the generator form (create or update)."""
    vals = {}
    if 'learning_objectives' in payload:
        vals['bxi_learning_objectives'] = str(payload.get('learning_objectives') or '').strip()[:4000] or False
    if 'title' in payload:
        title = str(payload.get('title') or '').strip()
        if not title:
            return None, api_error('title cannot be empty.', status=400, code='missing_title')
        vals['name'] = title[:200]
    if 'topic' in payload:
        vals['bxi_topic'] = str(payload.get('topic') or '').strip()[:200] or False
    if 'assignment_type' in payload:
        if payload['assignment_type'] not in TYPES:
            return None, api_error('assignment_type must be one of %s.' % ', '.join(TYPES), status=400,
                                   code='invalid_assignment_type')
        vals['bxi_assignment_type'] = payload['assignment_type']
    if 'difficulty' in payload:
        if isinstance(payload['difficulty'], str):
            payload['difficulty'] = payload['difficulty'].strip().lower()
        if payload['difficulty'] not in DIFFICULTIES:
            return None, api_error('difficulty must be one of %s.' % ', '.join(DIFFICULTIES), status=400,
                                   code='invalid_difficulty')
        vals['bxi_difficulty'] = payload['difficulty']
    if 'duration' in payload:
        try:
            duration = int(payload['duration'])
        except (TypeError, ValueError):
            duration = -1
        if duration <= 0:
            return None, api_error('duration must be a whole number of minutes.', status=400,
                                   code='invalid_duration')
        vals['duration'] = duration
    if 'total_marks' in payload:
        try:
            marks = float(payload['total_marks'] or 0)
        except (TypeError, ValueError):
            marks = -1
        if marks < 0:
            return None, api_error('total_marks must be a positive number.', status=400, code='invalid_total_marks')
        vals['bxi_target_marks'] = marks
    if 'due_date' in payload:
        due = None
        if payload['due_date']:
            due, error = parse_datetime(payload['due_date'], 'due_date')
            if error:
                return None, error
        vals['bxi_due_date'] = due or False
    if 'instructions' in payload:
        vals['bxi_instructions'] = str(payload.get('instructions') or '').strip() or False
    course_id = exam.class_id.id if exam else None
    if 'class_id' in payload:
        course, error = resolve_record(env, 'op.course', payload['class_id'], 'class_id')
        if error:
            return None, error
        vals['class_id'] = course.id
        course_id = course.id
    if 'subject_id' in payload:
        subject, error = resolve_record(env, 'op.subject', payload['subject_id'], 'subject_id')
        if error:
            return None, error
        vals['subject_id'] = subject.id
    subject_id = vals.get('subject_id') or (exam.subject_id.id if exam else None)
    if 'section_ids' in payload:
        sections, error = resolve_records(env, 'op.batch', payload['section_ids'] or [], 'section_ids')
        if error:
            return None, error
        if sections.filtered(lambda b: b.course_id.id != course_id):
            return None, api_error('Every section must belong to the class.', status=400, code='section_not_in_class')
        vals['bxi_batch_ids'] = [(6, 0, sections.ids)]
    if 'chapter_id' in payload:
        chapter, error = resolve_record(env, 'bxi.syllabus.chapter', payload['chapter_id'], 'chapter_id')
        if error:
            return None, error
        if chapter and (chapter.class_id.id, chapter.subject_id.id) != (course_id, subject_id):
            return None, api_error('The chapter must be from the class and subject.', status=400,
                                   code='chapter_mismatch')
        vals['bxi_chapter_id'] = chapter.id or False
    if 'question_counts' in payload or 'question_types' in payload:
        counts, error = _question_types(payload)
        if error:
            return None, error
        counts, error = _counts(counts)
        if error:
            return None, error
        vals['bxi_question_counts'] = counts
    return vals, None


class BxiApiSupportTeacherGeneratorController(http.Controller):

    def _draft(self, exam_id, editable=True):
        env = request.env
        exam = env['bxi.exam'].sudo().browse(exam_id).exists()
        if not exam or not (exam.bxi_generator or exam.bxi_is_template):
            return None, api_error('Assignment not found.', status=404, code='not_found')
        if not (_is_coordinator_or_manager(env.user) or exam.teacher_id.user_id == env.user):
            return None, api_error('Not authorized for this assignment.', status=403, code='forbidden')
        if editable and (exam.state != 'draft' or exam.bxi_published_as):
            return None, api_error('This assignment is published: it can no longer change.', status=400,
                                   code='already_published')
        return exam, None

    @staticmethod
    def _generate(exam, counts, with_summary):
        """Fill the draft's questions from the AI (raises AiFailed)."""
        writer = request.env['bxi.teacher.ai'].sudo()
        spec = _spec(exam)
        rows = run_ai(writer.generate_questions, spec, counts)
        exam._bxi_set_questions(split_marks(rows, exam.bxi_target_marks or None))
        if with_summary:
            exam.bxi_reference_summary = run_ai(writer.reference_summary, spec)

    @http.route(BASE, type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def drafts(self, **kwargs):
        """Your generated assignments, latest first: ?published=0|1, ?q,
        paging (templates: /teacher/assignment-templates)."""
        env = request.env
        limit, offset, error = parse_pagination(kwargs)
        if error:
            return error
        domain = [('bxi_generator', '=', True), ('bxi_is_template', '=', False)]
        teacher = school_context(env)['faculty']
        if not _is_coordinator_or_manager(env.user):
            if not teacher:
                return api_error('No teacher profile is linked to this account.', status=403, code='not_a_teacher')
            domain.append(('teacher_id', '=', teacher.id))
        if kwargs.get('published') in ('0', '1'):
            domain.append(('bxi_published_as', '!=' if kwargs['published'] == '1' else '=', False))
        if kwargs.get('q'):
            domain.append(('name', 'ilike', kwargs['q']))
        Exam = env['bxi.exam'].sudo()
        total = Exam.search_count(domain)
        exams = Exam.search(domain, limit=limit, offset=offset, order='write_date desc, id desc')
        return api_response({'assignments': [_draft_dict(e, detail=False) for e in exams]},
                            meta={'total': total, 'limit': limit, 'offset': offset})

    @http.route(BASE, type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    @teacher_permission('homework')
    def generate(self, **kwargs):
        """The form: {"class_id", "subject_id", "topic" (or "chapter_id"),
        "question_counts": {"mcq", "short_answer", "long_answer",
        "true_false", "case_based"} and / or "question_types" (the ticked
        boxes, e.g. ["mcq", "short_answer", "true_false"]: a ticked type
        without a count gets its default, an unticked one is left out),
        "learning_objectives"?, "assignment_type"? (homework |
        worksheet | practice_test | project), "difficulty"? (easy | medium
        | hard | mixed), "total_marks"?, "duration"? (minutes),
        "due_date"? (UTC), "instructions"?, "section_ids"?, "title"?,
        "attachments"? (reference files)} - JSON or multipart (send
        question_counts and section_ids as JSON text then). Returns the
        draft with its summary card and questions. 502 ai_error when the
        AI fails; nothing is kept then."""
        env = request.env
        payload, files, error = parse_request(MAX_FILE_BYTES)
        if error:
            return error
        error = check_files(files)
        if error:
            return error
        for key in ('question_counts', 'question_types', 'section_ids'):
            if isinstance(payload.get(key), str):
                try:
                    payload[key] = json.loads(payload[key])
                except ValueError:
                    return api_error('%s must be JSON.' % key, status=400, code='invalid_%s' % key)
        context = school_context(env)
        teacher = context['faculty']
        coordinator = _is_coordinator_or_manager(env.user)
        if not teacher and not coordinator:
            return api_error('Only teachers can generate assignments.', status=403, code='forbidden')
        for key in ('class_id', 'subject_id'):
            if not payload.get(key):
                return api_error('%s is required.' % key, status=400, code='missing_%s' % key)
        if not payload.get('question_counts') and payload.get('question_types') is None:
            return api_error('question_counts is required.', status=400, code='missing_question_counts')
        if not payload.get('topic') and not payload.get('chapter_id'):
            return api_error('topic is required.', status=400, code='missing_topic')
        vals, error = _form_vals(env, payload)
        if error:
            return error
        if not coordinator and not _teaches(env, context, vals['class_id'], vals['subject_id']):
            return api_error('You do not teach this subject in this class.', status=403, code='not_your_subject')
        if coordinator and payload.get('teacher_id'):
            teacher, error = resolve_record(env, 'op.faculty', payload['teacher_id'], 'teacher_id')
            if error:
                return error
        vals.setdefault('bxi_assignment_type', 'homework')
        vals.setdefault('bxi_difficulty', 'medium')
        chapter = env['bxi.syllabus.chapter'].sudo().browse(vals.get('bxi_chapter_id') or [])
        label = dict(ASSIGNMENT_TYPES)[vals['bxi_assignment_type']]
        vals.setdefault('name', '%s: %s' % (label, vals.get('bxi_topic') or chapter.name))
        vals.update({'teacher_id': teacher.id or False, 'source': 'ai', 'bxi_generator': True, 'state': 'draft'})

        def create():
            exam = env['bxi.exam'].sudo().create(vals)
            references = store_files(files, 'bxi.exam', exam.id)
            exam.bxi_reference_ids = [(6, 0, references.ids)]
            exam.bxi_conversation_id = env['bxi.ai.conversation'].sudo().create({
                'name': exam.name, 'user_id': env.user.id, 'kind': 'assignment', 'archived': True,
                'class_id': exam.class_id.id, 'subject_id': exam.subject_id.id})
            self._generate(exam, vals['bxi_question_counts'], bool(references))
            return exam

        exam, error = ai_atomic(create)
        if error:
            return error
        return api_response(_draft_dict(exam), status=201)

    @http.route(BASE + '/<int:exam_id>', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def draft(self, exam_id, **kwargs):
        exam, error = self._draft(exam_id, editable=False)
        if error:
            return error
        return api_response(_draft_dict(exam))

    @http.route(BASE + '/<int:exam_id>/update', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def update(self, exam_id, **kwargs):
        """Any form key except the class and subject. A new "total_marks"
        splits the marks across the questions again."""
        exam, error = self._draft(exam_id)
        if error:
            return error
        payload = json_body() or {}
        if any(key in payload for key in ('class_id', 'subject_id')):
            return api_error('The class and subject cannot change: generate a new assignment.', status=400,
                             code='invalid_class_id')
        vals, error = _form_vals(request.env, payload, exam)
        if error:
            return error

        def write():
            exam.write(vals)
            if 'bxi_target_marks' in vals and vals['bxi_target_marks'] and exam.question_ids:
                rows = [{'question_type': q.question_type} for q in exam.question_ids]
                split_marks(rows, vals['bxi_target_marks'])
                for question, row in zip(exam.question_ids, rows):
                    question.marks = row['marks']
            return True

        _done, error = atomic(write)
        if error:
            return error
        return api_response(_draft_dict(exam))

    @http.route(BASE + '/<int:exam_id>/regenerate', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    @teacher_permission('homework')
    def regenerate(self, exam_id, **kwargs):
        """New questions from the same form (or {"question_counts"} /
        {"question_types"} to change the mix). Replaces every question; a
        draft made from a template saved straight from the form starts
        here (needs_generation)."""
        exam, error = self._draft(exam_id)
        if error:
            return error
        payload = json_body() or {}
        counts = exam.bxi_question_counts or {}
        if 'question_counts' in payload or 'question_types' in payload:
            counts, error = _question_types(payload)
            if error:
                return error
            counts, error = _counts(counts)
            if error:
                return error
        if not counts:
            return api_error('question_counts is required.', status=400, code='missing_question_counts')

        def run():
            exam.bxi_question_counts = counts
            self._generate(exam, counts, False)
            return True

        _done, error = ai_atomic(run)
        if error:
            return error
        return api_response(_draft_dict(exam))

    @http.route(BASE + '/<int:exam_id>/refine', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    @teacher_permission('homework')
    def refine(self, exam_id, **kwargs):
        """"Ask anything": {"instruction"} - e.g. "make question 3 harder"
        or "add two case-based questions". The AI rewrites the questions;
        the request and its one-line answer go into the draft's chat."""
        exam, error = self._draft(exam_id)
        if error:
            return error
        instruction = str((json_body() or {}).get('instruction') or '').strip()
        if not instruction:
            return api_error('instruction is required.', status=400, code='missing_instruction')
        if len(instruction) > 2000:
            return api_error('instruction must be 2000 characters or fewer.', status=400,
                             code='instruction_too_long')
        env = request.env

        def run():
            reply, rows = run_ai(env['bxi.teacher.ai'].sudo().refine_questions, exam, instruction)
            exam._bxi_set_questions(split_marks(rows, exam.bxi_target_marks or None))
            conversation = exam.bxi_conversation_id or env['bxi.ai.conversation'].sudo().create({
                'name': exam.name, 'user_id': env.user.id, 'kind': 'assignment', 'archived': True})
            exam.bxi_conversation_id = conversation
            env['bxi.ai.message'].sudo().create([
                {'conversation_id': conversation.id, 'role': 'user', 'content': instruction},
                {'conversation_id': conversation.id, 'role': 'assistant', 'content': reply}])
            return reply

        reply, error = ai_atomic(run)
        if error:
            return error
        return api_response(dict(_draft_dict(exam), reply=reply))

    @http.route(BASE + '/<int:exam_id>/reorder', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def reorder(self, exam_id, **kwargs):
        """{"question_ids": [...]} - every question of the draft, in the new
        order."""
        exam, error = self._draft(exam_id)
        if error:
            return error
        ids, error = parse_ids((json_body() or {}).get('question_ids') or [], 'question_ids')
        if error:
            return error
        if sorted(ids) != sorted(exam.question_ids.ids):
            return api_error('question_ids must list every question of the assignment once.', status=400,
                             code='invalid_question_ids')
        Question = request.env['bxi.exam.question'].sudo()
        for index, question_id in enumerate(ids, start=1):
            Question.browse(question_id).sequence = index * 10
        return api_response(_draft_dict(exam))

    @http.route('/api/v1/assessments/questions/<int:question_id>/duplicate', type='http', auth='public',
                methods=['POST'], csrf=False)
    @require_auth
    def duplicate_question(self, question_id, **kwargs):
        """Copy a draft's question; the copy comes right after it."""
        env = request.env
        question = env['bxi.exam.question'].sudo().browse(question_id).exists()
        if not question:
            return api_error('Question not found.', status=404, code='not_found')
        exam = question.exam_id
        if not (_is_coordinator_or_manager(env.user) or exam.teacher_id.user_id == env.user):
            return api_error('Not authorized for this exam.', status=403, code='forbidden')
        if exam.state != 'draft' or exam.bxi_published_as:
            return api_error('Questions can only be changed while the exam is a draft.', status=400,
                             code='exam_published')
        ordered = exam.question_ids.sorted(lambda q: (q.sequence, q.id))
        for index, other in enumerate(ordered, start=1):
            other.sequence = index * 10
        copy = question.copy({'sequence': question.sequence + 5})
        return api_response(_question_dict(copy), status=201)

    @http.route(BASE + '/<int:exam_id>/paper', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def paper(self, exam_id, **kwargs):
        """The question paper (no answers) as a PDF."""
        exam, error = self._draft(exam_id, editable=False)
        if error:
            return error
        pdf, _type = request.env['ir.actions.report'].sudo()._render_qweb_pdf(
            'bxi_teacher_workspace.action_report_assignment_paper', exam.ids)
        return api_file_response(pdf, 'Questions - %s.pdf' % exam.name.replace('/', '-'))

    # -- templates ----------------------------------------------------------------

    @http.route(BASE + '/<int:exam_id>/save-template', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def save_template(self, exam_id, **kwargs):
        """{"name"?}: keep a copy of the assignment (form and questions) as
        a template."""
        exam, error = self._draft(exam_id, editable=False)
        if error:
            return error
        template = exam._bxi_copy_as(template=True)
        name = str((json_body() or {}).get('name') or '').strip()
        if name:
            template.name = name[:200]
        return api_response(_draft_dict(template), status=201)

    @http.route('/api/v1/teacher/assignment-templates', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def templates(self, **kwargs):
        """Your templates: ?class_id, ?subject_id, ?q."""
        env = request.env
        domain = [('bxi_is_template', '=', True)]
        teacher = school_context(env)['faculty']
        if not _is_coordinator_or_manager(env.user):
            if not teacher:
                return api_error('No teacher profile is linked to this account.', status=403, code='not_a_teacher')
            domain.append(('teacher_id', '=', teacher.id))
        for key, field in (('class_id', 'class_id'), ('subject_id', 'subject_id')):
            if kwargs.get(key):
                record, error = resolve_record(env, 'op.course' if key == 'class_id' else 'op.subject', kwargs[key], key)
                if error:
                    return error
                domain.append((field, '=', record.id))
        if kwargs.get('q'):
            domain.append(('name', 'ilike', kwargs['q']))
        exams = env['bxi.exam'].sudo().search(domain, order='name, id')
        return api_response({'templates': [_draft_dict(e, detail=False) for e in exams]})

    @http.route('/api/v1/teacher/assignment-templates', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    @teacher_permission('homework')
    def save_form_template(self, **kwargs):
        """Save as Template straight from the form, before generating: the
        generator body without attachments ("name"? names the template,
        default the title). No AI call: the template keeps the settings
        only (needs_generation true). Using it makes a draft; POST
        /teacher/assignment-generator/<id>/regenerate then writes the
        questions."""
        env = request.env
        payload = json_body() or {}
        context = school_context(env)
        teacher = context['faculty']
        coordinator = _is_coordinator_or_manager(env.user)
        if not teacher and not coordinator:
            return api_error('Only teachers can save assignment templates.', status=403, code='forbidden')
        for key in ('class_id', 'subject_id'):
            if not payload.get(key):
                return api_error('%s is required.' % key, status=400, code='missing_%s' % key)
        payload.pop('section_ids', None)
        vals, error = _form_vals(env, payload)
        if error:
            return error
        if not coordinator and not _teaches(env, context, vals['class_id'], vals['subject_id']):
            return api_error('You do not teach this subject in this class.', status=403, code='not_your_subject')
        if coordinator and payload.get('teacher_id'):
            teacher, error = resolve_record(env, 'op.faculty', payload['teacher_id'], 'teacher_id')
            if error:
                return error
        vals.setdefault('bxi_assignment_type', 'homework')
        vals.setdefault('bxi_difficulty', 'medium')
        name = str(payload.get('name') or '').strip()[:200]
        if name:
            vals['name'] = name
        if not vals.get('name'):
            chapter = env['bxi.syllabus.chapter'].sudo().browse(vals.get('bxi_chapter_id') or [])
            topic = vals.get('bxi_topic') or chapter.name
            if not topic:
                return api_error('Give the template a name, a title or a topic.', status=400, code='missing_name')
            vals['name'] = '%s: %s' % (dict(ASSIGNMENT_TYPES)[vals['bxi_assignment_type']], topic)
        vals.update({'teacher_id': teacher.id or False, 'source': 'ai', 'bxi_generator': True,
                     'bxi_is_template': True, 'state': 'draft'})
        exam, error = atomic(lambda: env['bxi.exam'].sudo().create(vals))
        if error:
            return error
        return api_response(_draft_dict(exam), status=201)

    @http.route(BASE + '/options', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def form_options(self, **kwargs):
        """The generator form's dropdowns: the classes you teach, each with
        its subjects, sections and this year's chapters (?class_id /
        ?subject_id to narrow), the assignment types, difficulties,
        question types (with the count a ticked type gets when it has no
        count box) and the defaults."""
        env = request.env
        teacher = school_context(env)['faculty']
        coordinator = _is_coordinator_or_manager(env.user)
        if not teacher and not coordinator:
            return api_error('Only teachers can generate assignments.', status=403, code='forbidden')
        filters = {}
        for key, model in (('class_id', 'op.course'), ('subject_id', 'op.subject')):
            filters[key], error = resolve_record(env, model, kwargs.get(key), key)
            if error:
                return error
        if teacher:
            pairs = teaching_pairs(env, teacher)
        else:
            mappings = env['bxi.subject.mapping'].sudo().search([])
            batches = env['op.batch'].sudo().search([('course_id', 'in', mappings.class_id.ids)])
            pairs = [(b, m.subject_id) for m in mappings for b in batches if b.course_id == m.class_id]
        classes = {}
        for batch, subject in pairs:
            course = batch.course_id
            if filters['class_id'] and course != filters['class_id']:
                continue
            if filters['subject_id'] and subject != filters['subject_id']:
                continue
            entry = classes.setdefault(course.id, {'class': course, 'subjects': env['op.subject'],
                                                   'sections': env['op.batch']})
            entry['subjects'] |= subject
            entry['sections'] |= batch
        Chapter = env['bxi.syllabus.chapter'].sudo()
        year = Chapter._default_academic_year()
        result = []
        for entry in sorted(classes.values(), key=lambda e: e['class'].name or ''):
            course = entry['class']
            subjects = []
            for subject in entry['subjects'].sorted('name'):
                chapters = Chapter.search([('class_id', '=', course.id), ('subject_id', '=', subject.id)]
                                          + ([('academic_year_id', '=', year.id)] if year else []),
                                          order='sequence, id')
                subjects.append(dict(ref(subject), chapters=[{'id': c.id, 'name': c.name, 'code': c.code or None}
                                                             for c in chapters]))
            result.append({'id': course.id, 'name': course.name, 'subjects': subjects,
                           'sections': [ref(b) for b in entry['sections'].sorted('name')]})
        return api_response({
            'classes': result,
            'assignment_types': [{'key': key, 'label': label} for key, label in ASSIGNMENT_TYPES],
            'difficulties': [{'key': key, 'label': key.title()} for key in DIFFICULTIES],
            'question_types': [{'key': key, 'label': TYPE_LABELS.get(key, key), 'default_count': DEFAULT_COUNTS.get(key, 1)}
                               for key in QUESTION_TYPES],
            'max_questions': MAX_QUESTIONS,
            'defaults': {'assignment_type': 'homework', 'difficulty': 'medium', 'total_marks': DEFAULT_MARKS,
                         'duration': DEFAULT_DURATION, 'question_types': ['mcq', 'short_answer'],
                         'question_counts': {'mcq': DEFAULT_COUNTS['mcq'],
                                             'short_answer': DEFAULT_COUNTS['short_answer']}},
        })

    @http.route('/api/v1/teacher/assignment-templates/<int:exam_id>/<any("use", "delete"):action>', type='http',
                auth='public', methods=['POST'], csrf=False)
    @require_auth
    def template_action(self, exam_id, action, **kwargs):
        """use {"section_ids"?, "due_date"?, "title"?}: a new draft from the
        template; delete: remove the template."""
        exam, error = self._draft(exam_id, editable=False)
        if error:
            return error
        if not exam.bxi_is_template:
            return api_error('This is not a template.', status=400, code='not_a_template')
        if action == 'delete':
            exam.unlink()
            return api_response({'id': exam_id, 'deleted': True})
        payload = json_body() or {}
        vals, error = _form_vals(request.env, {k: payload[k] for k in ('section_ids', 'due_date', 'title')
                                               if k in payload}, exam)
        if error:
            return error
        draft = exam._bxi_copy_as(template=False)
        draft.write(vals)
        return api_response(_draft_dict(draft), status=201)

    # -- publishing ---------------------------------------------------------------

    @http.route(BASE + '/<int:exam_id>/publish', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    @teacher_permission('homework')
    def publish(self, exam_id, **kwargs):
        """{"as"? (online_test | homework; default: online_test for a
        Practice Test, else homework), "section_ids"?, "due_date"?,
        "publish"? (homework only, default true)}. An online test is
        published and scheduled for the sections' students on the due date;
        homework is created for each section with the question paper
        attached, and published (families are told)."""
        env = request.env
        exam, error = self._draft(exam_id)
        if error:
            return error
        if exam.bxi_is_template:
            return api_error('Use the template to make an assignment first.', status=400, code='is_template')
        payload = json_body() or {}
        kind = payload.get('as') or ('online_test' if exam.bxi_assignment_type == 'practice_test' else 'homework')
        if kind not in ('online_test', 'homework'):
            return api_error('as must be online_test or homework.', status=400, code='invalid_as')
        vals, error = _form_vals(env, {k: payload[k] for k in ('section_ids', 'due_date') if k in payload}, exam)
        if error:
            return error
        if vals:
            exam.write(vals)
        sections = exam.bxi_batch_ids
        if not sections:
            return api_error('Choose at least one section.', status=400, code='missing_section_ids')
        context = school_context(env)
        if not _is_coordinator_or_manager(env.user) and sections - context['teaching_batches']:
            return api_error('You do not teach every chosen section.', status=403, code='forbidden')
        if kind == 'homework' and not exam.bxi_due_date:
            return api_error('due_date is required for homework.', status=400, code='missing_due_date')
        if exam.bxi_due_date and exam.bxi_due_date < fields.Datetime.now():
            return api_error('The due date has passed.', status=400, code='invalid_due_date')
        try:
            check_publishable(exam)
        except UserError as exc:
            return api_error(str(exc.args[0]), status=400, code='not_publishable')
        teacher = exam.teacher_id or context['faculty']
        if not teacher:
            return api_error('The assignment needs a teacher.', status=400, code='missing_teacher_id')
        students = section_students(env, sections)
        if not students:
            return api_error('The chosen sections have no students.', status=400, code='no_students')

        def run():
            if not exam.teacher_id:
                exam.teacher_id = teacher
            if kind == 'online_test':
                exam.action_publish()
                due = exam.bxi_due_date
                tz = pytz.timezone(env.user.tz or 'Asia/Kolkata')
                local = pytz.utc.localize(due).astimezone(tz) if due else None
                env['bxi.assessment.session'].sudo().create({
                    'exam_id': exam.id, 'class_id': exam.class_id.id, 'teacher_id': teacher.id,
                    'student_ids': [(6, 0, students.ids)],
                    'exam_date': local.date() if local else fields.Date.context_today(env.user),
                    'exam_time': (local.hour + local.minute / 60.0) if local else 9.0,
                })
            else:
                pdf, _type = env['ir.actions.report'].sudo()._render_qweb_pdf(
                    'bxi_teacher_workspace.action_report_assignment_paper', exam.ids)
                homework_type = exam._bxi_homework_type()
                description = '\n\n'.join(filter(None, [
                    exam.bxi_instructions, _('Answer the questions in the attached paper (%(count)d questions, '
                                             '%(marks)g marks).', count=exam.question_count, marks=exam.total_marks)]))
                for section in sections:
                    assignment = env['op.assignment'].sudo().create({
                        'name': exam.name, 'description': description, 'course_id': section.course_id.id,
                        'batch_id': section.id, 'subject_id': exam.subject_id.id,
                        'assignment_type': homework_type.id, 'faculty_id': teacher.id,
                        'issued_date': fields.Datetime.now(), 'submission_date': exam.bxi_due_date,
                        'marks': exam.total_marks, 'bxi_source_exam_id': exam.id,
                        'bxi_difficulty': exam.bxi_difficulty if exam.bxi_difficulty != 'mixed' else False,
                        'bxi_chapter': exam.bxi_chapter_id.name or exam.bxi_topic or False,
                        'allocation_ids': [(6, 0, section_students(env, section).ids)],
                    })
                    env['ir.attachment'].sudo().create({
                        'name': 'Questions - %s.pdf' % exam.name.replace('/', '-'), 'raw': pdf,
                        'mimetype': 'application/pdf', 'res_model': 'op.assignment', 'res_id': assignment.id})
                    if payload.get('publish', True):
                        assignment.act_publish()
            exam.write({'bxi_published_as': kind, 'bxi_published_on': fields.Datetime.now()})
            return True

        _done, error = atomic(run)
        if error:
            return error
        return api_response(_draft_dict(exam))
