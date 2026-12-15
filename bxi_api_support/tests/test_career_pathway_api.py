# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""Career Pathway v1.1 / v1.2: the career self-assessment, skills blended
with results, careers with skills and interest match, Skill Development
tips and the PDF."""
from datetime import timedelta
from unittest.mock import patch

from odoo import fields
from odoo.exceptions import ValidationError
from odoo.tests import tagged

from odoo.addons.mail.tests.common import mail_new_test_user

from .common import ApiSupportHttpCase

BASE = '/api/v1/student/career-assessment'
REPORT = '/api/v1/student/career-report'
# Answers by skill code, and the careers the student is keen on.
SKILL_ANSWERS = {'technical': 5, 'problem_solving': 4, 'communication': 3, 'leadership': 2, 'creativity': 4,
                 'analytical': 5}
KEEN = ('career_technical', 'career_app_developer')


@tagged('post_install', '-at_install')
class TestCareerPathwayApi(ApiSupportHttpCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.student_user = mail_new_test_user(cls.env, login='cp_student', password='StudentPass1!',
                                              groups='base.group_portal')
        cls.parent_user = mail_new_test_user(cls.env, login='cp_parent', password='ParentPass1!',
                                             groups='base.group_portal')
        cls.teacher_user = mail_new_test_user(cls.env, login='cp_teacher', password='TeacherPass1!',
                                              groups='base.group_user,openeducat_core.group_op_faculty')
        cls.other_user = mail_new_test_user(cls.env, login='cp_other', password='OtherPass1!',
                                            groups='base.group_portal')
        cls.course, cls.section = cls._create_class('CP9')
        cls.student = cls._create_student('CP-001', first_name='Alex', last_name='Johnson', user=cls.student_user)
        cls._enroll(cls.student, cls.course, cls.section)
        cls.other = cls._create_student('CP-002', first_name='Other', last_name='Kid', user=cls.other_user)
        cls._enroll(cls.other, cls.course, cls.section)
        cls._create_parent(cls.parent_user, cls.student)
        cls._create_faculty(cls.teacher_user)
        # Only the starter careers, skills and questions, whatever else the
        # database holds.
        starters = [cls.env.ref('bxi_student_learning.%s' % x, raise_if_not_found=False) for x in (
            'career_design', 'career_lawyer', 'career_healthcare', 'career_technical', 'career_ca',
            'career_research', 'career_teaching', 'career_app_developer', 'career_ux_designer',
            'career_digital_marketing', 'career_content_creator')]
        careers = cls.env['bxi.career'].browse([c.id for c in starters if c])
        (cls.env['bxi.career'].search([]) - careers).active = False
        seeded = cls.env['ir.model.data'].search([('module', '=', 'bxi_student_learning'),
                                                  ('model', '=', 'bxi.career.question')])
        (cls.env['bxi.career.question'].search([]) - cls.env['bxi.career.question'].browse(seeded.mapped('res_id'))
         ).active = False
        cls.questions = cls.env['bxi.career.question'].search([])

    def _get(self, url, login='cp_student', password='StudentPass1!'):
        return self.url_open(url, headers=self._headers(login, password))

    def _post(self, url, body, login='cp_student', password='StudentPass1!'):
        return self.url_open(url, headers=self._headers(login, password), json=body, method='POST')

    def _data(self, resp):
        self.assertEqual(resp.status_code, 200, resp.text)
        return resp.json()['data']

    def _error(self, resp, status, code):
        self.assertEqual(resp.status_code, status, resp.text)
        self.assertEqual(resp.json()['error']['code'], code)

    def _answers(self):
        keen = {self.env.ref('bxi_student_learning.%s' % x) for x in KEEN}
        return [{'question_id': q.id, 'value': SKILL_ANSWERS[q.skill_id.code] if q.kind == 'skill'
                 else (5 if set(q.career_ids) & keen else 2)} for q in self.questions]

    def test_seed_data(self):
        skills = self.env['bxi.career.skill'].search([])
        self.assertEqual(skills.mapped('code'), ['technical', 'problem_solving', 'communication', 'leadership',
                                                 'creativity', 'analytical'])
        self.assertEqual(len(self.questions), 29)
        technical = self.env.ref('bxi_student_learning.career_technical')
        self.assertEqual({line.skill_id.code: line.weight for line in technical.skill_line_ids},
                         {'technical': 3, 'problem_solving': 3, 'analytical': 2})
        # The seed leaves careers the school already set up alone.
        technical.skill_line_ids[:1].weight = 7
        self.env['bxi.career']._bxi_seed_skill_weights()
        self.assertEqual(technical.skill_line_ids[:1].weight, 7)
        with self.assertRaises(ValidationError):
            self.env['bxi.career.question'].create({'name': 'No skill?', 'kind': 'skill'})
        with self.assertRaises(ValidationError):
            self.env['bxi.career.question'].create({'name': 'No career?', 'kind': 'interest'})

    def test_assessment_and_report(self):
        data = self._data(self._get(BASE))
        self.assertEqual(data['assessment']['status'], 'not_started')
        self.assertEqual(data['assessment']['total_questions'], 29)
        self.assertTrue(data['can_answer'])
        self.assertEqual([s['key'] for s in data['sections']], ['technical', 'problem_solving', 'communication',
                                                                'leadership', 'creativity', 'analytical', 'interests'])
        self.assertEqual(len(data['sections'][-1]['questions']), 11)
        self.assertEqual(data['scale']['labels'][0], {'value': 1, 'label': 'Strongly disagree'})

        # Before: the report works without an assessment (no results either).
        report = self._data(self._get(REPORT))
        self.assertEqual(report['assessment']['status'], 'not_started')
        self.assertEqual((report['skills'], report['careers'], report['skill_development']), ([], [], []))
        self.assertIsNone(report['summary']['overall_score'])
        self._error(self._get(REPORT + '/pdf'), 404, 'no_report')

        # Who may answer
        self.assertFalse(self._data(self._get(BASE, 'cp_parent', 'ParentPass1!'))['can_answer'])
        self._error(self._post(BASE + '/answers', {'answers': self._answers()[:1]}, 'cp_parent', 'ParentPass1!'),
                    403, 'forbidden')
        self._error(self._get(BASE + '?student_id=%s' % self.student.id, 'cp_teacher', 'TeacherPass1!'),
                    403, 'forbidden')
        self._error(self._get(BASE + '?student_id=%s' % self.student.id, 'cp_other', 'OtherPass1!'), 403, 'forbidden')

        # Bad answers
        first = self.questions[0].id
        for body, code in (({}, 'missing_answers'), ({'answers': []}, 'missing_answers'),
                           ({'answers': ['x']}, 'invalid_answer'),
                           ({'answers': [{'question_id': 'a', 'value': 3}]}, 'invalid_question'),
                           ({'answers': [{'question_id': 999999, 'value': 3}]}, 'invalid_question'),
                           ({'answers': [{'question_id': first, 'value': 6}]}, 'invalid_value'),
                           ({'answers': [{'question_id': first, 'value': True}]}, 'invalid_value'),
                           ({'answers': [{'question_id': first, 'value': 2.5}]}, 'invalid_value')):
            self._error(self._post(BASE + '/answers', body), 400, code)
        self._error(self._post(BASE + '/submit', {}), 400, 'incomplete')

        # Save half, change one, then submit the rest.
        answers = self._answers()
        data = self._data(self._post(BASE + '/answers', {'answers': answers[:10]}))
        self.assertEqual((data['assessment']['status'], data['assessment']['answered']), ('in_progress', 10))
        data = self._data(self._post(BASE + '/answers', {'answers': [{'question_id': first, 'value': 1}]}))
        self.assertEqual(data['assessment']['answered'], 10)
        self.assertEqual(data['sections'][0]['questions'][0]['answer'], 1)
        self._error(self._post(BASE + '/submit', {}), 400, 'incomplete')
        self.assertEqual(self.env['bxi.career.assessment'].search_count([('student_id', '=', self.student.id)]), 1)
        data = self._data(self._post(BASE + '/submit', {'answers': answers}))
        self.assertEqual(data['assessment']['status'], 'completed')
        self.assertTrue(data['assessment']['completed_on'])
        self.assertFalse(data['can_answer'])
        self.assertFalse(data['assessment']['can_retake'])
        self.assertEqual(data['report_url'], REPORT)
        self.assertEqual(data['sections'][0]['questions'][0]['answer'], 5)
        self._error(self._post(BASE + '/answers', {'answers': answers[:1]}), 400, 'already_completed')
        self._error(self._post(BASE + '/submit', {}), 400, 'already_completed')

        report = self._data(self._get(REPORT))
        self.assertEqual(report['assessment']['status'], 'completed')
        self.assertEqual(report['student']['name'], self.student.name)
        self.assertEqual(report['student']['class']['id'], self.course.id)
        self.assertEqual(report['generated_on'], fields.Date.to_string(fields.Date.context_today(self.student)))
        self.assertEqual({s['key']: s['percent'] for s in report['skills']},
                         {'technical': 100, 'problem_solving': 80, 'communication': 60, 'leadership': 40,
                          'creativity': 80, 'analytical': 100})
        self.assertEqual(report['skills'][0]['color'], 'blue')
        self.assertIsNone(report['skills'][0]['from_results'])
        summary = report['summary']
        self.assertEqual((summary['overall_score'], summary['overall_label'], summary['skill_areas'],
                          summary['career_matches']), (77, 'Strong performance across most areas', 6, 5))
        top = report['careers'][0]
        # Technical / Engineering: (3x100 + 3x80 + 2x100) / 8 = 92.5 -> 92;
        # interest 100; match (92 + 100) / 2.
        self.assertEqual((top['name'], top['skills_match'], top['interest_match'], top['match']),
                         ('Technical / Engineering', 92, 100, 96))
        self.assertEqual(top['based_on'], {'key': 'technical', 'label': 'Technical Skills'})
        self.assertEqual(top['match_text'], '96% match based on your technical skills')
        self.assertEqual((top['demand'], top['demand_label']), ('high', 'High Demand'))
        self.assertEqual(top['sources'], ['assessment'])
        self.assertEqual(report['careers'][1]['name'], 'Mobile App Developer')
        self.assertEqual(report['careers'][1]['match'], 95)  # (90 + 100) / 2
        self.assertEqual(len(report['careers']), 5)
        # The Careers screen and the dashboard card show the same careers
        # and match % as the report (the card only the first 4).
        ranked = [(c['name'], c['match'], c['skills_match'], c['interest_match']) for c in report['careers']]
        careers = self._data(self._get('/api/v1/student/careers'))['careers']
        self.assertEqual([(c['name'], c['match'], c['skills_match'], c['interest_match']) for c in careers], ranked)
        self.assertIn('matched_subjects', careers[0])
        dashboard = self._data(self._get('/api/v1/student/dashboard'))['careers']
        self.assertEqual([(c['name'], c['match']) for c in dashboard], [r[:2] for r in ranked[:4]])
        tips = report['skill_development']
        self.assertEqual([(t['skill']['key'], t['priority']) for t in tips],
                         [('leadership', 'high'), ('communication', 'medium'), ('problem_solving', 'low')])
        self.assertEqual(tips[0]['title'], 'Improve Leadership Skills')
        self.assertTrue(tips[0]['tip'])

        # Family and office read it; teachers and other students don't.
        parent = self._data(self._get(REPORT + '?student_id=%s' % self.student.id, 'cp_parent', 'ParentPass1!'))
        self.assertEqual(parent['summary'], summary)
        self._error(self._get(REPORT + '?student_id=%s' % self.student.id, 'cp_teacher', 'TeacherPass1!'),
                    403, 'forbidden')
        self._error(self._get(REPORT + '?student_id=%s' % self.student.id, 'cp_other', 'OtherPass1!'), 403,
                    'forbidden')
        self._error(self._get(REPORT + '?days=40'), 400, 'invalid_days')

        # The class teacher reads it only while the parent's consent is on;
        # the consent stays the family's and the office's to change.
        teacher = self.env['op.faculty'].search([('user_id', '=', self.teacher_user.id)])
        self.section.class_teacher_id = teacher
        url = REPORT + '?student_id=%s' % self.student.id
        self._error(self._get(url, 'cp_teacher', 'TeacherPass1!'), 403, 'parent_consent_required')
        self.student._bxi_set_usage_consent(True, self.parent_user)
        self.assertEqual(self._data(self._get(url, 'cp_teacher', 'TeacherPass1!'))['summary'], summary)
        self._error(self._post('/api/v1/student/usage/consent', {'student_id': self.student.id, 'consent': False},
                               'cp_teacher', 'TeacherPass1!'), 403, 'forbidden')
        self.student._bxi_set_usage_consent(False, self.parent_user)
        self.section.class_teacher_id = False

        resp = self._get(report['pdf_url'], 'cp_parent', 'ParentPass1!')
        self.assertEqual(resp.status_code, 200, resp.text[:300])
        self.assertIn('.pdf', resp.headers['Content-Disposition'])
        self.assertIn(b'Technical / Engineering', resp.content)
        self.assertIn(b'Improve Leadership Skills', resp.content)

        # The school edits a question later: the report keeps the scores of
        # the day it was taken.
        self.questions.filtered(lambda q: q.skill_id.code == 'leadership').active = False
        self.assertEqual({s['key']: s['percent'] for s in self._data(self._get(REPORT))['skills']}['leadership'], 40)

        # Next term: a retake starts a new attempt; the report keeps the
        # completed one until it is submitted.
        assessment = self.env['bxi.career.assessment'].search([('student_id', '=', self.student.id)])
        assessment.completed_on = fields.Datetime.now() - timedelta(days=800)
        data = self._data(self._get(BASE))
        self.assertTrue(data['assessment']['can_retake'])
        self.assertTrue(data['can_answer'])
        data = self._data(self._post(BASE + '/answers', {'answers': [{'question_id': first, 'value': 3}]}))
        self.assertEqual((data['assessment']['status'], data['assessment']['answered']), ('in_progress', 1))
        self.assertEqual(data['assessment']['total_questions'], 26)
        report = self._data(self._get(REPORT))
        self.assertEqual(report['assessment']['status'], 'in_progress')
        self.assertTrue(report['assessment']['completed_on'])
        self.assertEqual(report['summary']['skill_areas'], 6)
        self.assertEqual(self.env['bxi.career.assessment'].search_count([('student_id', '=', self.student.id)]), 2)
        # Archiving a skill drops its questions from the assessment.
        self.env.ref('bxi_student_learning.career_skill_creativity').active = False
        data = self._data(self._get(BASE))
        self.assertEqual(data['assessment']['total_questions'], 23)
        self.assertNotIn('creativity', [s['key'] for s in data['sections']])
        creativity = self.env.ref('bxi_student_learning.career_question_creativity_1').id
        self._error(self._post(BASE + '/answers', {'answers': [{'question_id': creativity, 'value': 3}]}), 400,
                    'invalid_question')

    def test_results_blend(self):
        """Without an assessment, skills come from results in the mapped
        subjects; with one, answers and results are averaged."""
        scores = {'Mathematics': 90.0, 'English': 70.0}
        with patch.object(self.registry['op.student'], '_bxi_subject_scores', lambda self: scores):
            report = self._data(self._get(REPORT))
            self.assertEqual({s['key']: s['percent'] for s in report['skills']},
                             {'problem_solving': 90, 'communication': 70, 'analytical': 90})
            self.assertEqual(report['summary']['skill_areas'], 3)
            self.assertIn('results', report['careers'][0]['sources'])
            self.assertIsNone(report['careers'][0]['interest_match'])

            self._data(self._post(BASE + '/submit', {'answers': [
                {'question_id': q.id, 'value': 5} for q in self.questions]}))
            skills = {s['key']: s for s in self._data(self._get(REPORT))['skills']}
            self.assertEqual((skills['problem_solving']['percent'], skills['problem_solving']['from_answers'],
                              skills['problem_solving']['from_results']), (95, 100, 90))
            self.assertEqual((skills['leadership']['percent'], skills['leadership']['from_results']), (100, None))
