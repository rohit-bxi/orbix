# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""The Assignment Generator's drafts: an online test (bxi.exam) kept as a
draft, with what the generator form asks for. Publishing turns it into an
online test (Practice Test) or homework with a question paper."""
from collections import Counter

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError

ASSIGNMENT_TYPES = [
    ('homework', 'Homework'),
    ('worksheet', 'Worksheet'),
    ('practice_test', 'Practice Test'),
    ('project', 'Project'),
]
DIFFICULTIES = [('easy', 'Easy'), ('medium', 'Medium'), ('hard', 'Hard'), ('mixed', 'Mixed')]
CHOICE_TYPES = ('mcq', 'true_false')


class BxiExam(models.Model):
    _inherit = 'bxi.exam'

    bxi_generator = fields.Boolean(
        'Assignment Generator', copy=False, index=True,
        help='Made in the teacher app\'s Assignment Generator: published as an online test or as homework.')
    bxi_assignment_type = fields.Selection(ASSIGNMENT_TYPES, string='Assignment Type')
    bxi_difficulty = fields.Selection(DIFFICULTIES, string='Difficulty')
    bxi_topic = fields.Char('Topic')
    bxi_chapter_id = fields.Many2one('bxi.syllabus.chapter', string='Chapter', ondelete='set null')
    bxi_due_date = fields.Datetime('Due')
    bxi_instructions = fields.Text('Instructions')
    bxi_learning_objectives = fields.Text('Learning Objectives',
                                          help='What students should learn: the AI writes questions that test it.')
    bxi_target_marks = fields.Float('Marks Wanted', help='The total the questions\' marks are split to add up to.')
    bxi_question_counts = fields.Json('Questions Asked For', copy=True)
    bxi_reference_ids = fields.Many2many('ir.attachment', 'bxi_exam_reference_rel', 'exam_id', 'attachment_id',
                                         string='Reference Material')
    bxi_reference_summary = fields.Text('Reference Summary')
    bxi_batch_ids = fields.Many2many('op.batch', 'bxi_exam_generator_batch_rel', 'exam_id', 'batch_id',
                                     string='Sections')
    bxi_is_template = fields.Boolean('Template', copy=False, index=True)
    bxi_conversation_id = fields.Many2one('bxi.ai.conversation', string='Chat', copy=False, ondelete='set null')
    bxi_published_as = fields.Selection([('online_test', 'Online Test'), ('homework', 'Homework')],
                                        string='Published As', copy=False)
    bxi_published_on = fields.Datetime(copy=False)
    bxi_assignment_ids = fields.One2many('op.assignment', 'bxi_source_exam_id', string='Homework')

    @api.constrains('bxi_chapter_id', 'class_id', 'subject_id')
    def _check_bxi_chapter(self):
        for exam in self.filtered('bxi_chapter_id'):
            chapter = exam.bxi_chapter_id
            if chapter.class_id != exam.class_id or chapter.subject_id != exam.subject_id:
                raise ValidationError(_('The chapter must be from the assignment\'s class and subject.'))

    def _bxi_set_questions(self, rows, append=False):
        """Replace (or add to) the questions with AI/parsed rows."""
        self.ensure_one()
        Question = self.env['bxi.exam.question'].sudo()
        if not append:
            self.question_ids.unlink()
        start = max(self.question_ids.mapped('sequence') or [0])
        Question.create([{
            'exam_id': self.id,
            'sequence': start + index * 10,
            'question_type': row['question_type'],
            'question_text': row['question_text'],
            'bxi_passage': row.get('passage') or False,
            'marks': row.get('marks') or 1.0,
            'sample_answer_keywords': row.get('sample_answer_keywords') or False,
            'chapter_id': self.bxi_chapter_id.id or False,
            'option_ids': [(0, 0, {'option_text': o['option_text'], 'is_correct': o['is_correct'],
                                   'sequence': n * 10}) for n, o in enumerate(row.get('options') or [], start=1)],
        } for index, row in enumerate(rows, start=1)])

    def _bxi_summary(self):
        """The generator's summary card."""
        self.ensure_one()
        counts = Counter(self.question_ids.mapped('question_type'))
        return {
            'question_count': len(self.question_ids),
            'total_marks': self.total_marks,
            'by_type': {qtype: counts.get(qtype, 0) for qtype in (
                'mcq', 'true_false', 'short_answer', 'long_answer', 'case_based')},
            'duration_minutes': self.duration,
            'difficulty': self.bxi_difficulty or None,
            'assignment_type': self.bxi_assignment_type or None,
            'due': fields.Datetime.to_string(self.bxi_due_date) if self.bxi_due_date else None,
            'reference_summary': self.bxi_reference_summary or None,
        }

    def _bxi_copy_as(self, template):
        """A copy for a template (template=True) or a new draft from one."""
        self.ensure_one()
        return self.copy({
            'name': self.name if template else _('%s (from template)', self.name),
            'bxi_is_template': template,
            'bxi_generator': True,
            'state': 'draft',
            'source': self.source,
            'bxi_reference_ids': [(6, 0, self.bxi_reference_ids.ids)],
            'bxi_batch_ids': [(6, 0, [] if template else self.bxi_batch_ids.ids)],
        })

    def _bxi_homework_type(self):
        """The homework type an assignment of this kind is published as."""
        self.ensure_one()
        Type = self.env['grading.assignment.type'].sudo()
        if self.bxi_assignment_type == 'project':
            project = Type.search([('bxi_is_project', '=', True)], limit=1)
            if project:
                return project
        label = dict(ASSIGNMENT_TYPES).get(self.bxi_assignment_type or 'homework')
        found = Type.search([('name', '=ilike', label)], limit=1) or Type.search(
            [('name', 'ilike', label), ('bxi_is_project', '=', False)], limit=1)
        if found:
            return found
        code = next(c for c in ('BXI-%s' % label.upper(), 'BXI-%s-1' % label.upper(), 'BXI-%s-2' % label.upper())
                    if not Type.search_count([('code', '=', c)], limit=1))
        return Type.create({'name': label, 'code': code})


class BxiExamQuestion(models.Model):
    _inherit = 'bxi.exam.question'

    question_type = fields.Selection(selection_add=[
        ('true_false', 'True / False'),
        ('case_based', 'Case Based'),
    ], ondelete={'true_false': 'set default', 'case_based': 'set default'})
    bxi_passage = fields.Text('Case / Passage', help='The passage or scenario a case-based question is about.')
    chapter_id = fields.Many2one('bxi.syllabus.chapter', string='Chapter', ondelete='set null', index=True)

    def _mcq_publish_error(self):
        self.ensure_one()
        if self.question_type != 'true_false':
            return super()._mcq_publish_error()
        if len(self.option_ids) != 2 or len(self.option_ids.filtered('is_correct')) != 1:
            return _('"%s" needs a True and a False option, one of them correct.') % self.question_text
        return False


class BxiAssessmentSubmissionAnswer(models.Model):
    _inherit = 'bxi.assessment.submission.answer'

    def _grade(self, strictness):
        """True/false is marked like a multiple-choice question."""
        self.ensure_one()
        if self.question_type == 'true_false':
            self.write({
                'awarded_marks': self.marks if (self.selected_option_id and self.selected_option_id.is_correct)
                else 0.0,
                'is_ai_graded': False,
                'ai_rationale': False,
            })
            return
        return super()._grade(strictness)


class OpAssignment(models.Model):
    _inherit = 'op.assignment'

    bxi_source_exam_id = fields.Many2one('bxi.exam', string='Generated From', index=True, ondelete='set null',
                                         copy=False)


def check_publishable(exam):
    """Raise when a generated assignment cannot be published yet."""
    if not exam.question_ids:
        raise UserError(_('Add at least one question before publishing.'))
    errors = list(filter(None, exam.question_ids.mapped(lambda q: q._mcq_publish_error())))
    if errors:
        raise UserError('\n'.join(errors))
