# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""Prompts for the teacher's AI tools, sent through the AI connection set
up for test questions (bxi.ai.client). Every public method here is one or
more paid AI calls."""
import base64
import io
import json
import logging
import re
import zipfile

from markupsafe import escape

from odoo import _, api, models
from odoo.exceptions import UserError

from odoo.addons.bxi_assessment_hub.models.ai_client import BxiAiContentError, BxiAiTimeoutError

_logger = logging.getLogger(__name__)

QUESTION_TYPES = ('mcq', 'short_answer', 'long_answer', 'true_false', 'case_based')
# Relative marks of each question type when a total is split across them.
TYPE_WEIGHTS = {'mcq': 1, 'true_false': 1, 'short_answer': 2, 'long_answer': 5, 'case_based': 4}
TYPE_HINTS = {
    'mcq': 'multiple-choice questions, each with exactly 4 options and exactly one correct',
    'true_false': 'true/false statements',
    'short_answer': 'short-answer questions (2-3 sentence answers)',
    'long_answer': 'long-answer questions (a paragraph or more)',
    'case_based': 'case-based questions: a short passage or scenario (60-150 words) followed by one question on it',
}
TYPE_SHAPES = {
    'mcq': '{"question_text": string, "options": [{"option_text": string, "is_correct": boolean}] (exactly 4, '
           'one correct)}',
    'true_false': '{"question_text": string (a statement), "answer": true or false}',
    'short_answer': '{"question_text": string, "sample_answer_keywords": string (the key points of a good answer)}',
    'long_answer': '{"question_text": string, "sample_answer_keywords": string (the key points of a good answer)}',
    'case_based': '{"passage": string, "question_text": string, "sample_answer_keywords": string}',
}
NOTE_STYLES = {
    'simple': 'a simple explanation in plain language a student can follow alone, step by step, with one '
              'everyday example',
    'concept_examples': 'each concept stated clearly, then worked examples that show it (with the steps for any '
                        'problem solved in class)',
    'detailed': 'detailed notes with explanations and examples under clear headings',
    'concise': 'concise revision notes: short paragraphs, only what matters',
    'bullet': 'bullet-point notes, grouped under headings',
    'qa': 'question-and-answer notes: likely questions, each followed by its answer',
    'exam_ready': 'exam-ready notes: definitions, formulas, key facts and common mistakes',
}
BATCH = 5
# Up to this many questions are asked for in one call before splitting by type.
MIXED_LIMIT = 12
ATTEMPTS = 2
MAX_PROSE_TOKENS = 6000
HISTORY_MESSAGES = 20
MAX_FILE_TEXT = 15000
MAX_IMAGE_BYTES = 4 * 1024 * 1024
TEXT_MIMETYPES = ('text/plain', 'text/csv', 'text/markdown', 'application/json')
IMAGE_MIMETYPES = ('image/png', 'image/jpeg', 'image/webp', 'image/gif')
DOCX_MIMETYPE = 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'


def attachment_text(attachment):
    """The readable text of a PDF, Word, or plain-text file (capped), or ''
    for anything else."""
    raw = attachment.raw or b''
    mimetype = attachment.mimetype or ''
    name = (attachment.name or '').lower()
    text = ''
    try:
        if mimetype == 'application/pdf' or name.endswith('.pdf'):
            from odoo.tools.pdf import PdfFileReader
            reader = PdfFileReader(io.BytesIO(raw), strict=False)
            text = '\n'.join((page.extract_text() or '') for page in reader.pages[:40])
        elif mimetype == DOCX_MIMETYPE or name.endswith('.docx'):
            with zipfile.ZipFile(io.BytesIO(raw)) as archive:
                xml = archive.read('word/document.xml').decode('utf-8', errors='replace')
            xml = re.sub(r'</w:p>', '\n', xml)
            text = re.sub(r'<[^>]+>', '', xml)
        elif mimetype in TEXT_MIMETYPES or name.endswith(('.txt', '.csv', '.md')):
            text = raw.decode('utf-8', errors='replace')
    except Exception:  # noqa: BLE001 - an unreadable file just adds no text
        _logger.info('Could not read text from attachment %s.', attachment.id)
        return ''
    text = re.sub(r'[ \t]+', ' ', text)
    text = re.sub(r'\n{3,}', '\n\n', text).strip()
    return text[:MAX_FILE_TEXT]


def is_image(attachment):
    return (attachment.mimetype or '') in IMAGE_MIMETYPES


def markdown_html(text):
    """Plain or lightly-marked-up AI text as safe HTML: # headings, - or *
    bullets, 1. numbered items, **bold**, and paragraphs."""
    html, items, kind = [], [], None

    def inline(line):
        value = str(escape(line))
        return re.sub(r'\*\*(.+?)\*\*', r'<strong>\1</strong>', value)

    def flush():
        nonlocal items, kind
        if items:
            html.append('<%s>%s</%s>' % (kind, ''.join('<li>%s</li>' % i for i in items), kind))
        items, kind = [], None

    for raw in (text or '').splitlines():
        line = raw.strip()
        if not line:
            flush()
            continue
        heading = re.match(r'^(#{1,4})\s+(.*)$', line)
        bullet = re.match(r'^[-*•]\s+(.*)$', line)
        numbered = re.match(r'^\d+[.)]\s+(.*)$', line)
        if heading:
            flush()
            level = min(len(heading.group(1)) + 1, 4)
            html.append('<h%d>%s</h%d>' % (level, inline(heading.group(2)), level))
        elif bullet or numbered:
            wanted = 'ul' if bullet else 'ol'
            if kind != wanted:
                flush()
                kind = wanted
            items.append(inline((bullet or numbered).group(1)))
        else:
            flush()
            html.append('<p>%s</p>' % inline(line))
    flush()
    return ''.join(html)


def split_marks(rows, total=None):
    """Give each question row its marks: the question type's weight, scaled
    so they add up to `total` (in steps of 0.5) when one is given."""
    if not rows:
        return rows
    weights = [TYPE_WEIGHTS.get(row['question_type'], 1) for row in rows]
    if not total or total <= 0:
        for row, weight in zip(rows, weights):
            row['marks'] = float(weight)
        return rows
    scale = total / sum(weights)
    marks = [max(0.5, round(weight * scale * 2) / 2) for weight in weights]
    # Put the rounding difference on the heaviest question.
    diff = total - sum(marks)
    heaviest = max(range(len(rows)), key=lambda i: marks[i])
    marks[heaviest] = max(0.5, marks[heaviest] + diff)
    for row, value in zip(rows, marks):
        row['marks'] = value
    return rows


def parse_question(item, qtype=None):
    """One question row from the AI's JSON, or None when it is unusable."""
    if not isinstance(item, dict):
        return None
    qtype = qtype or item.get('question_type')
    if qtype not in QUESTION_TYPES:
        return None
    text = str(item.get('question_text') or '').strip()
    if not text:
        return None
    row = {'question_type': qtype, 'question_text': text, 'passage': False, 'sample_answer_keywords': False,
           'options': []}
    if qtype == 'mcq':
        options = [{'option_text': str(o.get('option_text') or '').strip(), 'is_correct': bool(o.get('is_correct'))}
                   for o in item.get('options') or [] if isinstance(o, dict)]
        options = [o for o in options if o['option_text']]
        if len(options) < 2 or len([o for o in options if o['is_correct']]) != 1:
            return None
        row['options'] = options
    elif qtype == 'true_false':
        answer = item.get('answer')
        if isinstance(answer, str):
            answer = answer.strip().lower() in ('true', 't', 'yes')
        if answer is None:
            correct = [o for o in item.get('options') or [] if isinstance(o, dict) and o.get('is_correct')]
            if len(correct) != 1:
                return None
            answer = str(correct[0].get('option_text', '')).strip().lower() == 'true'
        row['options'] = [{'option_text': 'True', 'is_correct': bool(answer)},
                          {'option_text': 'False', 'is_correct': not answer}]
    else:
        row['sample_answer_keywords'] = str(item.get('sample_answer_keywords') or '').strip() or False
        if qtype == 'case_based':
            passage = str(item.get('passage') or '').strip()
            if not passage:
                return None
            row['passage'] = passage
    return row




def _has_text(value):
    """Whether a string holds words, not just tags, dots or dashes: a
    model that copies the requested shape sometimes fills it with
    "<p>...</p>"."""
    return isinstance(value, str) and bool(re.search(r'\w', re.sub(r'<[^>]*>', ' ', value)))


def _notes_shape(data):
    """The notes object from the AI's JSON, with its keys under the names
    generate_notes expects, or None when it holds no notes. A body or
    summary with no words in it counts as missing."""
    if isinstance(data, list) and len(data) == 1 and isinstance(data[0], dict):
        data = data[0]
    if isinstance(data, list) and data and all(isinstance(p, str) for p in data):
        # Only the points, as a plain list ("Standard form: ...", ...).
        data = {'key_points': data}
    if not isinstance(data, dict):
        return None
    if isinstance(data.get('notes'), dict):
        data = dict(data['notes'], **{k: v for k, v in data.items() if k != 'notes'})
    data = dict(data)
    for key, others in (('content_html', ('content', 'html', 'notes', 'body', 'notes_html')),
                        ('summary', ('overview', 'description'))):
        data[key] = next((data[k] for k in (key,) + others if _has_text(data.get(k))), None)
    points = data.get('key_points') or next(
        (data[k] for k in ('points', 'keypoints', 'key_takeaways', 'highlights') if data.get(k)), None)
    data['key_points'] = [str(p).strip() for p in points if _has_text(str(p))] if isinstance(points, list) else []
    return data if (data['content_html'] or data['summary'] or data['key_points']) else None


def _notes_body(summary, points):
    """Notes HTML made from the summary and key points, for a reply that
    sent those but no body."""
    html = '<p>%s</p>' % escape(summary) if summary else ''
    if points:
        html += '<ul>%s</ul>' % ''.join('<li>%s</li>' % escape(p) for p in points)
    return html


class BxiTeacherAi(models.AbstractModel):
    _name = 'bxi.teacher.ai'
    _description = 'Teacher AI Tools'

    # -- plumbing -------------------------------------------------------------

    def _client(self):
        return self.env['bxi.ai.client']

    def _ask(self, messages, max_tokens=2500):
        """The reply text of one call. A reasoning model that spends its
        whole budget thinking answers with its thoughts only ("We need to
        answer the user..."): that is no reply to show, so ask once more
        with more room, then give up."""
        for attempt in range(ATTEMPTS):
            text, choice = self._client()._request(messages, max_tokens)
            if not choice.get('from_reasoning'):
                return (text or '').strip()
            _logger.warning('AI reply was only its reasoning (finish_reason %s); asking again.',
                            choice.get('finish_reason'))
            max_tokens = min(max_tokens * 2, MAX_PROSE_TOKENS)
        raise BxiAiContentError(_('The AI ran out of room before it answered. Please try again.'))

    def _ask_json(self, prompt, max_tokens=3000, system=None):
        """The JSON the model answered with, trying again once when the
        reply could not be read."""
        messages = ([{'role': 'system', 'content': system}] if system else []) + [{'role': 'user', 'content': prompt}]
        for attempt in range(ATTEMPTS):
            try:
                text, choice = self._client()._request(messages, max_tokens)
                return self._client()._extract_json(text)
            except BxiAiContentError as exc:
                if isinstance(exc, BxiAiTimeoutError) or attempt + 1 >= ATTEMPTS:
                    raise
        return None

    @staticmethod
    def _context_line(spec):
        parts = []
        for key, label in (('class_name', 'Class'), ('subject_name', 'Subject'), ('chapter', 'Chapter'),
                           ('topic', 'Topic'), ('difficulty', 'Difficulty')):
            if spec.get(key):
                parts.append('%s: %s' % (label, spec[key]))
        return '; '.join(parts)

    @api.model
    def _user_content(self, text, attachments):
        """A user turn: the text plus the files' text; images go as images."""
        body = text or ''
        for attachment in attachments.filtered(lambda a: not is_image(a)):
            extracted = attachment_text(attachment)
            body += '\n\n[File: %s]\n%s' % (attachment.name, extracted or '(no readable text)')
        images = attachments.filtered(lambda a: is_image(a) and (a.file_size or 0) <= MAX_IMAGE_BYTES)
        if not images:
            return body
        parts = [{'type': 'text', 'text': body or 'Please look at this image.'}]
        for image in images:
            parts.append({'type': 'image_url', 'image_url': {
                'url': 'data:%s;base64,%s' % (image.mimetype, base64.b64encode(image.raw or b'').decode())}})
        return parts

    # -- chat -----------------------------------------------------------------

    @api.model
    def _system_prompt(self, conversation):
        teacher = self.env['op.faculty'].sudo().search([('user_id', '=', conversation.user_id.id)], limit=1)
        lines = [
            'You are the AI teaching assistant in a school app, helping a teacher%s.' % (
                ' named %s' % teacher.name if teacher else ''),
            'Be practical and classroom-ready. Use short headings and bullet points where they help.',
            'Do not invent facts about specific students.',
        ]
        if conversation.kind == 'lesson_plan':
            lines.append('You help plan lessons: objectives, activities, resources, assessment, recall questions, '
                         'class work and home work, timed for real periods.')
        elif conversation.kind == 'assignment':
            lines.append('You help write and improve assignments and questions.')
        elif conversation.kind == 'notes':
            lines.append('You help write study notes for students.')
        elif conversation.kind == 'strategies':
            lines.append('You suggest teaching strategies that work for diverse learners: how to explain the idea, '
                         'activities, differentiation for slower and faster learners, checks for understanding, '
                         'and common misconceptions to watch for.')
        elif conversation.kind == 'questions':
            lines.append('You write assessment questions for the class, each with its marks and an answer key '
                         '(the correct option, or the points a full answer must make).')
        if conversation.class_id or conversation.subject_id:
            lines.append('Context: %s' % self._context_line({
                'class_name': conversation.class_id.name, 'subject_name': conversation.subject_id.name}))
        return '\n'.join(lines)

    @api.model
    def chat(self, conversation, message):
        """The AI's answer to `message` (the teacher's latest bxi.ai.message
        in `conversation`), given the chat so far."""
        history = conversation.message_ids.filtered(lambda m: m.id != message.id)[-HISTORY_MESSAGES:]
        messages = [{'role': 'system', 'content': self._system_prompt(conversation)}]
        for past in history:
            content = past.content or ''
            if past.attachment_ids:
                content += '\n[Files: %s]' % ', '.join(past.attachment_ids.mapped('name'))
            messages.append({'role': past.role, 'content': content})
        messages.append({'role': 'user', 'content': self._user_content(message.content, message.attachment_ids)})
        reply = self._ask(messages, max_tokens=2500)
        if not reply:
            raise UserError(_('The AI service returned an empty response. Please try again.'))
        return reply

    # -- assignments ------------------------------------------------------------

    @api.model
    def _question_prompt(self, spec, qtype, count, avoid=()):
        prompt = [
            'You are helping a school teacher write a %s.' % (spec.get('assignment_label') or 'assignment'),
            self._context_line(spec),
            'Write exactly %d %s.' % (count, TYPE_HINTS[qtype]),
        ]
        if spec.get('learning_objectives'):
            prompt.append('The questions must test these learning objectives: %s' % spec['learning_objectives'])
        if spec.get('instructions'):
            prompt.append('Teacher\'s instructions: %s' % spec['instructions'])
        if spec.get('reference_text'):
            prompt.append('Base the questions on this reference material:\n"""\n%s\n"""' % spec['reference_text'][:8000])
        if avoid:
            prompt.append('Do not repeat these questions: %s' % json.dumps(list(avoid)[-15:]))
        prompt.append('Respond with ONLY a JSON array (no markdown, no commentary) whose items are %s.'
                      % TYPE_SHAPES[qtype])
        return '\n'.join(p for p in prompt if p)

    @api.model
    def _mixed_prompt(self, spec, counts):
        prompt = [
            'You are helping a school teacher write a %s.' % (spec.get('assignment_label') or 'assignment'),
            self._context_line(spec),
            'Write exactly: %s.' % '; '.join('%d %s' % (counts[t], TYPE_HINTS[t]) for t in QUESTION_TYPES
                                             if counts.get(t)),
        ]
        if spec.get('learning_objectives'):
            prompt.append('The questions must test these learning objectives: %s' % spec['learning_objectives'])
        if spec.get('instructions'):
            prompt.append('Teacher\'s instructions: %s' % spec['instructions'])
        if spec.get('reference_text'):
            prompt.append('Base the questions on this reference material:\n"""\n%s\n"""' % spec['reference_text'][:8000])
        prompt.append('Respond with ONLY a JSON array (no markdown, no commentary). Each item has "question_type" '
                      '(one of %s) and the fields for its type: %s.' % (
                          ', '.join(t for t in QUESTION_TYPES if counts.get(t)),
                          '; '.join('%s %s' % (t, TYPE_SHAPES[t]) for t in QUESTION_TYPES if counts.get(t))))
        return '\n'.join(p for p in prompt if p)

    @api.model
    def generate_questions(self, spec, counts):
        """Question rows for {question type: how many}, in that order: one
        call for a small mix, then one call per type (up to 5 questions
        each) for whatever is still missing."""
        found = {qtype: [] for qtype in QUESTION_TYPES}
        if 1 < sum(counts.values()) <= MIXED_LIMIT and len([t for t in counts if counts[t]]) > 1:
            try:
                data = self._ask_json(self._mixed_prompt(spec, counts), max_tokens=min(8000, 450 * sum(
                    counts.values()) + 800))
            except BxiAiTimeoutError:
                # No time is left in this request for the calls per type.
                raise
            except BxiAiContentError:
                data = None
            for row in (parse_question(item) for item in (data if isinstance(data, list) else [])):
                if row and len(found[row['question_type']]) < int(counts.get(row['question_type']) or 0):
                    found[row['question_type']].append(row)
        rows = []
        for qtype in QUESTION_TYPES:
            wanted = int(counts.get(qtype) or 0)
            got = found[qtype]
            failures = 0
            while len(got) < wanted and failures < ATTEMPTS:
                want = min(BATCH, wanted - len(got))
                try:
                    data = self._ask_json(self._question_prompt(spec, qtype, want, [r['question_text'] for r in got]),
                                          max_tokens=min(8000, 400 * want + 800))
                except BxiAiTimeoutError:
                    raise
                except BxiAiContentError:
                    failures += 1
                    continue
                parsed = [row for row in (parse_question(item, qtype) for item in (data or [])
                                          if isinstance(data, list)) if row][:want]
                if not parsed:
                    failures += 1
                got += parsed
            rows += got
        if not rows:
            raise UserError(_('The AI service response could not be turned into valid questions. Please try again.'))
        return rows

    @api.model
    def reference_summary(self, spec):
        """A few sentences on what the reference material covers."""
        if not spec.get('reference_text'):
            return False
        reply = self._ask([{'role': 'user', 'content': (
            'Summarise this reference material for a teacher in 3-5 sentences: what it covers and what '
            'students should take from it. %s\n"""\n%s\n"""' % (
                self._context_line(spec), spec['reference_text'][:8000]))}], max_tokens=600)
        return reply or False

    @api.model
    def refine_questions(self, exam, instruction):
        """(reply, rows): the questions rewritten as the teacher asked."""
        current = [{
            'question_type': q.question_type,
            'question_text': q.question_text,
            'passage': q.bxi_passage or None,
            'sample_answer_keywords': q.sample_answer_keywords or None,
            'options': [{'option_text': o.option_text, 'is_correct': o.is_correct} for o in q.option_ids],
        } for q in exam.question_ids]
        prompt = '\n'.join([
            'You are editing a school assignment for a teacher. %s' % self._context_line({
                'class_name': exam.class_id.name, 'subject_name': exam.subject_id.name,
                'topic': exam.bxi_topic, 'difficulty': exam.bxi_difficulty}),
            'Current questions (JSON): %s' % json.dumps(current),
            'Teacher\'s request: %s' % instruction,
            'Apply the request and respond with ONLY a JSON object: {"reply": a one-sentence note on what you '
            'changed, "questions": the complete new list}. Each question has "question_type" (one of %s) and the '
            'fields for its type: mcq %s; true_false %s; short_answer/long_answer %s; case_based %s.' % (
                ', '.join(QUESTION_TYPES), TYPE_SHAPES['mcq'], TYPE_SHAPES['true_false'],
                TYPE_SHAPES['short_answer'], TYPE_SHAPES['case_based']),
        ])
        data = self._ask_json(prompt, max_tokens=min(8000, 450 * max(len(current), 4) + 1000))
        if not isinstance(data, dict):
            raise UserError(_('The AI service response could not be understood. Please try again.'))
        rows = [row for row in (parse_question(item) for item in data.get('questions') or []) if row]
        if not rows:
            raise UserError(_('The AI service response could not be turned into valid questions. Please try again.'))
        return str(data.get('reply') or '').strip() or _('Questions updated.'), rows

    @api.model
    def questions_from_text(self, text, spec):
        """Question rows found in an AI chat answer."""
        data = self._ask_json('\n'.join([
            'Turn the questions in this text into JSON. %s' % self._context_line(spec),
            '"""\n%s\n"""' % text[:10000],
            'Respond with ONLY a JSON array. Each item has "question_type" (one of %s) and the fields for its type: '
            'mcq %s; true_false %s; short_answer/long_answer %s; case_based %s. When the text gives no answer '
            'key, write one.' % (', '.join(QUESTION_TYPES), TYPE_SHAPES['mcq'], TYPE_SHAPES['true_false'],
                                 TYPE_SHAPES['short_answer'], TYPE_SHAPES['case_based']),
        ]), max_tokens=6000)
        rows = [row for row in (parse_question(item) for item in (data if isinstance(data, list) else [])) if row]
        if not rows:
            raise UserError(_('No questions were found in this answer.'))
        return rows

    # -- lesson plans ---------------------------------------------------------

    @api.model
    def lesson_plan_from_text(self, text, spec):
        """A lesson plan's fields from an AI chat answer."""
        data = self._ask_json('\n'.join([
            'Turn this lesson plan into JSON for a school system. %s' % self._context_line(spec),
            '"""\n%s\n"""' % text[:10000],
            'Respond with ONLY a JSON object: {"topic": string, "objective": string, "activities": string, '
            '"resources": string, "assessment_method": string, "recall_questions": [string], '
            '"class_work": [string], "home_work": [string], "teaching_aids": [string]}. Fill every text field; '
            'write a short sensible value when the text does not say.',
        ]), max_tokens=3000)
        if not isinstance(data, dict) or not data.get('topic'):
            raise UserError(_('The AI service response could not be understood as a lesson plan.'))
        return data

    # -- notes ----------------------------------------------------------------

    @api.model
    def generate_notes(self, spec):
        """{"title", "summary", "key_points": [..], "content_html"}."""
        style = NOTE_STYLES.get(spec.get('format_style') or 'detailed', NOTE_STYLES['detailed'])
        prompt = [
            'Write study notes for school students. %s' % self._context_line(spec),
            'Style: %s.' % style,
        ]
        if spec.get('instructions'):
            prompt.append('Teacher\'s instructions: %s' % spec['instructions'])
        if spec.get('reference_text'):
            prompt.append('Base the notes on this material:\n"""\n%s\n"""' % spec['reference_text'][:8000])
        prompt.append('Respond with ONLY a JSON object: {"title": string, "summary": 1-2 sentences, '
                      '"key_points": [3-6 short strings], "content_html": the notes as HTML using only '
                      '<h2>, <h3>, <p>, <ul>, <ol>, <li>, <strong>, <em>, <table>, <tr>, <th>, <td>}.')
        # A reply in another shape (other key names, a list around the
        # object) is read when it can be, else asked for once more.
        for attempt in range(ATTEMPTS):
            reply = self._ask_json('\n'.join(prompt), max_tokens=5000)
            data = _notes_shape(reply)
            if data:
                break
            # What came back, so a rejected reply can be told apart later
            # (other key names, a cut-off draft, a scrap of its reasoning).
            _logger.warning('The AI answered notes in an unexpected shape (attempt %d): %s',
                            attempt + 1, json.dumps(reply, ensure_ascii=False, default=str)[:500])
        else:
            raise UserError(_('The AI service response could not be understood as notes.'))
        summary = (data['summary'] or '').strip()
        return {
            'title': str(data.get('title') or spec.get('topic') or _('Notes')).strip()[:200],
            'summary': summary,
            'key_points': data['key_points'],
            'content_html': data['content_html'] or _notes_body(summary, data['key_points']),
        }
