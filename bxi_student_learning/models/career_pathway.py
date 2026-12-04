# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""The Career Pathway report's skills: a short self-assessment the student
takes in the app (1-5 answers to school-editable questions, each tagged
to a skill or to the careers it shows interest in), blended with the
student's own results in the subjects mapped to each skill. Careers carry
skill weights, so a student's skill profile gives each career a "skills
match"; interest answers (and opt-in app usage) give the "interest match".
Rules, not AI."""
from datetime import timedelta

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError

COLORS = [('blue', 'Blue'), ('purple', 'Purple'), ('green', 'Green'), ('orange', 'Orange'), ('pink', 'Pink'),
          ('indigo', 'Indigo'), ('red', 'Red'), ('teal', 'Teal'), ('yellow', 'Yellow')]
SCALE_MIN, SCALE_MAX = 1, 5
SCALE_LABELS = ['Strongly disagree', 'Disagree', 'Not sure', 'Agree', 'Strongly agree']
# Without academic terms, a completed assessment may be retaken after this.
RETAKE_DAYS = 90


def answer_percent(value):
    """A 1-5 answer as a percentage: 5 = 100 %, 1 = 20 %."""
    return 100.0 * value / SCALE_MAX


def mean(values):
    values = [value for value in values if value is not None]
    return sum(values) / len(values) if values else None


class BxiCareerSkill(models.Model):
    _name = 'bxi.career.skill'
    _description = 'Career Skill'
    _order = 'sequence, id'

    name = fields.Char(required=True, translate=True)
    code = fields.Char(required=True, help='Key the app uses, e.g. problem_solving.')
    sequence = fields.Integer(default=10)
    color = fields.Selection(COLORS, default='blue', required=True)
    subject_keywords = fields.Char(
        help='Comma-separated keywords matched in subject names, ignoring case: the student\'s results in those '
             'subjects count towards this skill, e.g. "Math,Physics". Empty: only the assessment answers count.')
    improvement_title = fields.Char(translate=True, help='Skill Development card title, e.g. "Improve Leadership '
                                                         'Skills". Empty: "Improve <skill> Skills".')
    improvement_tip = fields.Text(translate=True, help='What the student can do to grow this skill.')
    question_ids = fields.One2many('bxi.career.question', 'skill_id', string='Questions')
    active = fields.Boolean(default=True)

    _unique_code = models.Constraint('unique(code)', 'Another skill already uses this code.')

    def _bxi_keywords(self):
        self.ensure_one()
        return [k.strip().lower() for k in (self.subject_keywords or '').split(',') if k.strip()]

    def _bxi_results_percent(self, scores):
        """{skill: average % of the student's subjects matching the skill's
        keywords, or None} from {subject name: %}."""
        result = {}
        for skill in self:
            keywords = skill._bxi_keywords()
            result[skill] = mean([pct for name, pct in scores.items()
                                  if any(keyword in name.lower() for keyword in keywords)])
        return result


class BxiCareerQuestion(models.Model):
    _name = 'bxi.career.question'
    _description = 'Career Assessment Question'
    _order = 'sequence, id'

    name = fields.Text('Question', required=True, translate=True)
    sequence = fields.Integer(default=10)
    kind = fields.Selection([('skill', 'Skill'), ('interest', 'Interest')], required=True, default='skill',
                            help='Skill: the answer counts towards one skill. Interest: it shows interest in '
                                 'the careers listed.')
    skill_id = fields.Many2one('bxi.career.skill', ondelete='restrict', index=True)
    career_ids = fields.Many2many('bxi.career', 'bxi_career_question_career_rel', 'question_id', 'career_id',
                                  string='Careers')
    active = fields.Boolean(default=True)

    @api.model
    def _bxi_in_use(self):
        """The questions the assessment asks: active ones, without those of
        an archived skill."""
        return self.sudo().search([]).filtered(lambda q: q.kind == 'interest' or q.skill_id.active)

    @api.constrains('kind', 'skill_id', 'career_ids')
    def _check_target(self):
        for question in self:
            if question.kind == 'skill' and not question.skill_id:
                raise ValidationError(_('A skill question needs a skill.'))
            if question.kind == 'interest' and not question.career_ids:
                raise ValidationError(_('An interest question needs at least one career.'))


class BxiCareerSkillWeight(models.Model):
    _name = 'bxi.career.skill.weight'
    _description = 'Career Skill Weight'

    career_id = fields.Many2one('bxi.career', required=True, ondelete='cascade', index=True)
    skill_id = fields.Many2one('bxi.career.skill', required=True, ondelete='cascade')
    weight = fields.Float(default=1.0, required=True)

    _unique_skill = models.Constraint('unique(career_id, skill_id)', 'The skill is already on this career.')


class BxiCareer(models.Model):
    _inherit = 'bxi.career'

    skill_line_ids = fields.One2many('bxi.career.skill.weight', 'career_id', string='Skills')

    def _bxi_skills_fit(self, percents):
        """(match %, strongest skill) of this career from {skill: %}: the
        weighted average of the skills it needs that the student has a
        score for, scaled by how much of the career's skill mix that covers
        (like the subject rules). (None, None) without any."""
        self.ensure_one()
        total_weight = sum(self.skill_line_ids.mapped('weight')) or 1.0
        weighted = weights = 0.0
        best, best_value = None, -1.0
        for line in self.skill_line_ids:
            pct = percents.get(line.skill_id)
            if pct is None:
                continue
            weighted += line.weight * pct
            weights += line.weight
            if line.weight * pct > best_value:
                best, best_value = line.skill_id, line.weight * pct
        if not weights:
            return None, None
        return (weighted / weights) * (0.5 + 0.5 * weights / total_weight), best

    @api.model
    def _bxi_seed_skill_weights(self):
        """Skill weights for the starter careers, set only on careers
        without any so the school's own edits survive upgrades."""
        starters = {
            'career_design': {'creativity': 3, 'technical': 1, 'communication': 1},
            'career_lawyer': {'communication': 3, 'analytical': 2, 'leadership': 2},
            'career_healthcare': {'analytical': 3, 'problem_solving': 2, 'communication': 1},
            'career_technical': {'technical': 3, 'problem_solving': 3, 'analytical': 2},
            'career_ca': {'analytical': 3, 'problem_solving': 2, 'technical': 1},
            'career_research': {'analytical': 3, 'problem_solving': 2, 'creativity': 1},
            'career_teaching': {'communication': 3, 'leadership': 2, 'creativity': 1},
            'career_app_developer': {'technical': 3, 'problem_solving': 2, 'creativity': 1},
            'career_ux_designer': {'creativity': 3, 'communication': 1, 'technical': 1},
            'career_digital_marketing': {'communication': 2, 'creativity': 2, 'analytical': 1},
            'career_content_creator': {'creativity': 3, 'communication': 2},
        }
        skills = {skill.code: skill for skill in self.env['bxi.career.skill'].with_context(active_test=False).search([])}
        for xmlid, weights in starters.items():
            career = self.env.ref('bxi_student_learning.%s' % xmlid, raise_if_not_found=False)
            if not career or career.skill_line_ids:
                continue
            career.skill_line_ids = [(0, 0, {'skill_id': skills[code].id, 'weight': weight})
                                     for code, weight in weights.items() if code in skills]


class BxiCareerAssessment(models.Model):
    _name = 'bxi.career.assessment'
    _description = 'Career Assessment'
    _order = 'id desc'
    _rec_name = 'student_id'

    student_id = fields.Many2one('op.student', required=True, ondelete='cascade', index=True)
    state = fields.Selection([('in_progress', 'In Progress'), ('completed', 'Completed')], required=True,
                             default='in_progress', index=True)
    started_on = fields.Datetime(default=fields.Datetime.now, required=True)
    completed_on = fields.Datetime(readonly=True)
    overall_score = fields.Float(readonly=True, help='Average of the skill scores when it was completed.')
    answer_ids = fields.One2many('bxi.career.assessment.answer', 'assessment_id', string='Answers')
    result_ids = fields.One2many('bxi.career.assessment.result', 'assessment_id', string='Skill Scores',
                                 readonly=True)

    def _bxi_missing_questions(self):
        self.ensure_one()
        return self.env['bxi.career.question']._bxi_in_use() - self.answer_ids.question_id

    def _bxi_complete(self):
        """Score every active skill (answers blended with results) and
        keep the scores, so the report stays as it was on this date."""
        self.ensure_one()
        skills = self.env['bxi.career.skill'].sudo().search([])
        results = skills._bxi_results_percent(self.student_id._bxi_subject_scores())
        rows = []
        for skill in skills:
            own = mean([answer_percent(a.value) for a in self.answer_ids if a.question_id.skill_id == skill])
            percent = mean([own, results[skill]])
            rows.append({'skill_id': skill.id, 'percent': percent or 0.0, 'self_percent': own or 0.0,
                         'results_percent': results[skill] or 0.0, 'has_answers': own is not None,
                         'has_results': results[skill] is not None})
        self.result_ids.unlink()
        self.write({
            'state': 'completed', 'completed_on': fields.Datetime.now(),
            'overall_score': mean([row['percent'] for row in rows if row['has_answers'] or row['has_results']]) or 0.0,
            'result_ids': [(0, 0, row) for row in rows],
        })

    def _bxi_interest_percents(self):
        """{career: average % of the interest answers naming it}."""
        self.ensure_one()
        values = {}
        for answer in self.answer_ids.filtered(lambda a: a.question_id.kind == 'interest'):
            for career in answer.question_id.career_ids:
                values.setdefault(career, []).append(answer_percent(answer.value))
        return {career: mean(items) for career, items in values.items()}

    def _bxi_retake_from(self):
        """The date a completed assessment may be taken again: the start of
        the next academic term, else RETAKE_DAYS after it was completed."""
        self.ensure_one()
        done = fields.Date.to_date(self.completed_on)
        term = self.env['op.academic.term'].sudo().search(
            [('term_start_date', '<=', done), ('term_end_date', '>=', done)], order='term_end_date asc', limit=1)
        if term:
            return term.term_end_date + timedelta(days=1)
        return done + timedelta(days=RETAKE_DAYS)


class BxiCareerAssessmentAnswer(models.Model):
    _name = 'bxi.career.assessment.answer'
    _description = 'Career Assessment Answer'

    assessment_id = fields.Many2one('bxi.career.assessment', required=True, ondelete='cascade', index=True)
    question_id = fields.Many2one('bxi.career.question', required=True, ondelete='cascade')
    value = fields.Integer(required=True, help='1 (strongly disagree) to 5 (strongly agree).')

    _unique_question = models.Constraint('unique(assessment_id, question_id)', 'The question is already answered.')
    _value_range = models.Constraint('CHECK(value BETWEEN 1 AND 5)', 'An answer is from 1 to 5.')


class BxiCareerAssessmentResult(models.Model):
    _name = 'bxi.career.assessment.result'
    _description = 'Career Assessment Skill Score'
    _order = 'id'

    assessment_id = fields.Many2one('bxi.career.assessment', required=True, ondelete='cascade', index=True)
    skill_id = fields.Many2one('bxi.career.skill', required=True, ondelete='cascade')
    percent = fields.Float('Score %')
    self_percent = fields.Float('From Answers %')
    results_percent = fields.Float('From Results %')
    has_answers = fields.Boolean(help='The student answered questions on this skill.')
    has_results = fields.Boolean(help='The student had results in subjects mapped to this skill.')


class OpStudent(models.Model):
    _inherit = 'op.student'

    def _bxi_career_assessment(self):
        """The student's latest career assessment (empty when none)."""
        self.ensure_one()
        return self.env['bxi.career.assessment'].sudo().search([('student_id', '=', self.id)], limit=1)

    def _bxi_skill_profile(self):
        """(rows, assessment): rows [{skill, percent, self_percent,
        results_percent}] in skill order. From the latest completed
        assessment when there is one, else live from results only (a skill
        without matching results has percent None)."""
        self.ensure_one()
        assessment = self.env['bxi.career.assessment'].sudo().search(
            [('student_id', '=', self.id), ('state', '=', 'completed')], limit=1)
        if assessment:
            return [{
                'skill': result.skill_id,
                'percent': result.percent if (result.has_answers or result.has_results) else None,
                'self_percent': result.self_percent if result.has_answers else None,
                'results_percent': result.results_percent if result.has_results else None,
            } for result in assessment.result_ids.filtered(lambda r: r.skill_id.active).sorted(
                lambda r: (r.skill_id.sequence, r.skill_id.id))], assessment
        skills = self.env['bxi.career.skill'].sudo().search([])
        results = skills._bxi_results_percent(self._bxi_subject_scores())
        return [{'skill': skill, 'percent': results[skill], 'self_percent': None,
                 'results_percent': results[skill]} for skill in skills], assessment
