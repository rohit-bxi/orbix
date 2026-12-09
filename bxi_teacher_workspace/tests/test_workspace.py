# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""Grades, the AI writer's parsing (with the AI mocked), generated
assignments, submission review fields and notices, notes, visual content,
curriculum subject cards and the teacher's daily alerts."""
import io
import json
import zipfile
from datetime import timedelta
from unittest.mock import patch

from odoo import fields
from odoo.exceptions import UserError, ValidationError
from odoo.tests import TransactionCase, tagged

from odoo.addons.bxi_teacher_workspace.models.ai_writer import markdown_html, parse_question, split_marks
from odoo.addons.mail.tests.common import mail_new_test_user


@tagged('post_install', '-at_install')
class TestTeacherWorkspace(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.teacher_user = mail_new_test_user(cls.env, login='tws_teacher',
                                              groups='base.group_user,openeducat_core.group_op_faculty')
        cls.faculty = cls.env['op.faculty'].create({'first_name': 'Tws', 'last_name': 'Teacher', 'gender': 'male',
                                                    'birth_date': '1985-01-01', 'user_id': cls.teacher_user.id})
        cls.maths = cls.env['op.subject'].create({'name': 'Tws Maths', 'code': 'TWS-M'})
        cls.course = cls.env['op.course'].create({'name': 'Tws Class 9', 'code': 'TWS-9',
                                                  'subject_ids': [(6, 0, cls.maths.ids)]})
        cls.batch = cls.env['op.batch'].create({'name': 'Tws 9 A', 'code': 'TWS-9A', 'course_id': cls.course.id,
                                                'start_date': '2026-01-01', 'end_date': '2032-12-31'})
        cls.student = cls.env['op.student'].create({'first_name': 'Tws', 'last_name': 'Pupil', 'gr_no': 'TWS-1',
                                                    'gender': 'm'})
        cls.env['op.student.course'].create({'student_id': cls.student.id, 'course_id': cls.course.id,
                                             'batch_id': cls.batch.id, 'state': 'running'})
        cls.homework_type = cls.env['grading.assignment.type'].create({'name': 'Tws Homework', 'code': 'TWS-HW'})

    def _assignment(self, due):
        return self.env['op.assignment'].create({
            'name': 'Tws HW', 'description': 'Do it', 'course_id': self.course.id, 'batch_id': self.batch.id,
            'subject_id': self.maths.id, 'assignment_type': self.homework_type.id, 'faculty_id': self.faculty.id,
            'issued_date': fields.Datetime.now() - timedelta(days=3), 'submission_date': due, 'marks': 20,
            'allocation_ids': [(6, 0, self.student.ids)]})

    def _notices(self, user, category):
        return self.env['bxi.notification'].search([('user_id', '=', user.id), ('category', '=', category)])

    # -- grades and parsing -------------------------------------------------------

    def test_grade_scale(self):
        Scale = self.env['bxi.grade.scale']
        self.env['op.grade.configuration'].search([]).unlink()
        self.assertEqual(Scale._bxi_letter(95), 'A+')
        self.assertEqual(Scale._bxi_letter(39.9), 'E')
        self.assertFalse(Scale._bxi_letter(None))
        self.env['op.grade.configuration'].create([
            {'min_per': 60, 'max_per': 100, 'result': 'Pass'}, {'min_per': 0, 'max_per': 59, 'result': 'Fail'}])
        self.assertEqual(Scale._bxi_letter(72), 'Pass')
        self.assertEqual(Scale._bxi_letters(), ['Pass', 'Fail'])

    def test_split_marks_adds_up(self):
        rows = [{'question_type': t} for t in ('mcq', 'mcq', 'short_answer', 'long_answer', 'case_based')]
        split_marks(rows, 25)
        self.assertEqual(sum(r['marks'] for r in rows), 25)
        self.assertGreater(rows[3]['marks'], rows[0]['marks'])
        split_marks(rows)
        self.assertEqual([r['marks'] for r in rows], [1, 1, 2, 5, 4])

    def test_parse_question(self):
        tf = parse_question({'question_text': 'Zero is even.', 'answer': 'true'}, 'true_false')
        self.assertEqual([(o['option_text'], o['is_correct']) for o in tf['options']],
                         [('True', True), ('False', False)])
        self.assertIsNone(parse_question({'question_text': 'Read it', 'sample_answer_keywords': 'x'}, 'case_based'),
                          'A case-based question needs its passage.')
        self.assertIsNone(parse_question({'question_text': 'Pick', 'options': [
            {'option_text': 'a', 'is_correct': True}, {'option_text': 'b', 'is_correct': True}]}, 'mcq'))
        case = parse_question({'question_type': 'case_based', 'passage': 'A farmer...', 'question_text': 'Why?'})
        self.assertEqual(case['passage'], 'A farmer...')
        self.assertIsNone(parse_question({'question_type': 'essay', 'question_text': 'x'}))

    def test_markdown_html_is_escaped(self):
        html = markdown_html('# Title\n- **one**\n- <b>two</b>\n\n1. first\nplain')
        self.assertIn('<h2>Title</h2>', html)
        self.assertIn('<li><strong>one</strong></li>', html)
        self.assertIn('&lt;b&gt;two&lt;/b&gt;', html)
        self.assertIn('<ol><li>first</li></ol>', html)
        self.assertTrue(html.endswith('<p>plain</p>'))

    # -- AI (mocked) ------------------------------------------------------------------

    def test_generate_questions_mixed_then_per_type(self):
        """One call for the mix; a type the model under-delivered is asked
        for again on its own."""
        replies = [
            json.dumps([
                {'question_type': 'mcq', 'question_text': 'Q1', 'options': [
                    {'option_text': '1', 'is_correct': True}, {'option_text': '2', 'is_correct': False}]},
                {'question_type': 'true_false', 'question_text': 'Q2', 'answer': False},
            ]),
            json.dumps([{'question_text': 'Q3', 'answer': True}]),
        ]
        calls = []

        def fake(self_, messages, max_tokens=2000):
            calls.append(messages[-1]['content'])
            return replies[len(calls) - 1], {}

        with patch.object(type(self.env['bxi.ai.client']), '_request', fake):
            rows = self.env['bxi.teacher.ai'].generate_questions(
                {'class_name': 'Class 9', 'subject_name': 'Maths', 'topic': 'Numbers'},
                {'mcq': 1, 'true_false': 2})
        self.assertEqual(len(calls), 2)
        self.assertIn('1 multiple-choice', calls[0])
        self.assertEqual([r['question_type'] for r in rows], ['mcq', 'true_false', 'true_false'])

    def test_true_false_is_marked_like_mcq(self):
        exam = self.env['bxi.exam'].create({'name': 'Tws Test', 'class_id': self.course.id,
                                            'subject_id': self.maths.id, 'teacher_id': self.faculty.id})
        exam._bxi_set_questions(split_marks([parse_question({'question_text': 'Sun is a star', 'answer': True},
                                                            'true_false')], 2))
        question = exam.question_ids
        self.assertFalse(question._mcq_publish_error())
        exam.action_publish()
        session = self.env['bxi.assessment.session'].create({
            'exam_id': exam.id, 'class_id': self.course.id, 'teacher_id': self.faculty.id,
            'student_ids': [(6, 0, self.student.ids)]})
        answer = session.submission_ids.answer_ids
        answer.selected_option_id = question.option_ids.filtered('is_correct')
        answer._grade('medium')
        self.assertEqual(answer.awarded_marks, 2)
        summary = exam._bxi_summary()
        self.assertEqual((summary['question_count'], summary['by_type']['true_false']), (1, 1))

    def test_template_copy_and_homework_type(self):
        exam = self.env['bxi.exam'].create({'name': 'Tws Draft', 'class_id': self.course.id,
                                            'subject_id': self.maths.id, 'teacher_id': self.faculty.id,
                                            'bxi_generator': True, 'bxi_assignment_type': 'worksheet'})
        exam._bxi_set_questions([{'question_type': 'short_answer', 'question_text': 'Why?', 'marks': 3}])
        template = exam._bxi_copy_as(template=True)
        self.assertTrue(template.bxi_is_template)
        self.assertEqual(template.question_ids.question_text, 'Why?')
        draft = template._bxi_copy_as(template=False)
        self.assertFalse(draft.bxi_is_template)
        worksheet = exam._bxi_homework_type()
        self.assertEqual(worksheet.name, 'Worksheet')
        self.assertEqual(exam._bxi_homework_type(), worksheet, 'Found again, not created twice.')

    # -- submissions ------------------------------------------------------------------

    def test_handing_in_tells_the_teacher_and_flags_late(self):
        assignment = self._assignment(fields.Datetime.now() - timedelta(days=1))
        assignment.act_publish()
        line = self.env['op.assignment.sub.line'].create({'assignment_id': assignment.id,
                                                          'student_id': self.student.id})
        self.assertFalse(self._notices(self.teacher_user, 'submission'))
        line.act_submit()
        self.assertTrue(line.bxi_is_late)
        notice = self._notices(self.teacher_user, 'submission')
        self.assertEqual(len(notice), 1)
        self.assertIn('(late)', notice.body)
        line.act_submit()
        self.assertEqual(len(self._notices(self.teacher_user, 'submission')), 1, 'Not told twice.')

    def test_lesson_plan_review_tells_the_teacher(self):
        day = fields.Date.context_today(self.env.user)
        term = self.env['op.academic.term'].search([('term_start_date', '<=', day), ('term_end_date', '>=', day)],
                                                   limit=1)
        if not term:
            year = self.env['op.academic.year'].create({'name': 'Tws AY', 'start_date': day - timedelta(days=10),
                                                        'end_date': day + timedelta(days=300)})
            term = self.env['op.academic.term'].create({'name': 'Tws T', 'academic_year_id': year.id,
                                                        'term_start_date': day - timedelta(days=10),
                                                        'term_end_date': day + timedelta(days=100)})
        plan = self.env['bxi.lesson.plan'].create({
            'teacher_id': self.faculty.id, 'subject_id': self.maths.id, 'class_id': self.course.id,
            'quarter_id': term.id, 'topic': 'Tws Fractions', 'objective': 'o', 'activities': 'a', 'resources': 'r',
            'assessment_method': 'm', 'start_date': day, 'end_date': day, 'plan_date': day})
        plan.state = 'rejected'
        notice = self._notices(self.teacher_user, 'lesson_plan')
        self.assertEqual(len(notice), 1)
        self.assertIn('sent back', notice.title)

    # -- notes, visual content, curriculum ----------------------------------------------

    def test_hidden_notes_are_not_for_students(self):
        Note = self.env['bxi.study.note']
        note = Note.create({'name': 'Tws Note', 'subject_id': self.maths.id, 'course_id': self.course.id,
                            'faculty_id': self.faculty.id, 'state': 'published',
                            'bxi_visible_to_students': False})
        enrollment = self.student.course_detail_ids
        self.assertNotIn(note, Note.search(Note._bxi_student_domain(enrollment)))
        note.bxi_visible_to_students = True
        self.assertIn(note, Note.search(Note._bxi_student_domain(enrollment)))

    def test_note_docx(self):
        note = self.env['bxi.study.note'].create({
            'name': 'Tws Docx', 'subject_id': self.maths.id, 'course_id': self.course.id,
            'faculty_id': self.faculty.id, 'key_points': 'One\nTwo',
            'content': '<h2>Heading</h2><p>Body &amp; more</p><ul><li>Item</li></ul>'})
        with zipfile.ZipFile(io.BytesIO(note._bxi_docx())) as archive:
            xml = archive.read('word/document.xml').decode()
        for text in ('Tws Docx', 'Heading', 'Body &amp; more', '• Item', '• One'):
            self.assertIn(text, xml)

    def test_visual_content_rules(self):
        Content = self.env['bxi.visual.content']
        content = Content.create({'name': 'Tws Cell', 'class_id': self.course.id, 'subject_id': self.maths.id,
                                  'teacher_id': self.faculty.id, 'content_type': 'diagram',
                                  'label_ids': [(0, 0, {'text': 'Nucleus', 'x': 40, 'y': 50})]})
        with self.assertRaises(ValidationError):
            content.action_publish()
        content.url = 'https://example.com/cell'
        content.action_publish()
        enrollment = self.student.course_detail_ids
        self.assertIn(content, Content.search(Content._bxi_student_domain(enrollment)))
        with self.assertRaises(ValidationError):
            content.label_ids.x = 120
        other = self.env['op.batch'].create({'name': 'Tws X', 'code': 'TWS-X', 'course_id': self.env['op.course'].create(
            {'name': 'Tws Other', 'code': 'TWS-O'}).id, 'start_date': '2026-01-01', 'end_date': '2032-12-31'})
        with self.assertRaises(ValidationError):
            content.batch_ids = other

    def test_curriculum_subject_checks(self):
        board = self.env['bxi.board'].create({'name': 'Tws Board'})
        curriculum = self.env['bxi.curriculum'].create({'name': 'Tws CBSE', 'board_id': board.id,
                                                        'description': 'x', 'class_ids': [(6, 0, self.course.ids)]})
        card = self.env['bxi.curriculum.subject'].create({
            'curriculum_id': curriculum.id, 'class_id': self.course.id, 'subject_id': self.maths.id, 'code': '041',
            'total_marks': 100, 'theory_marks': 80, 'internal_marks': 20, 'exam_duration': 180})
        self.assertEqual(card.display_name, 'Tws Class 9 - Tws Maths (041)')
        with self.assertRaises(ValidationError):
            card.theory_marks = 90
        with self.assertRaises(ValidationError):
            self.env['bxi.curriculum.subject'].create({
                'curriculum_id': curriculum.id, 'class_id': self.env['op.course'].create(
                    {'name': 'Tws Not Assigned', 'code': 'TWS-NA'}).id, 'subject_id': self.maths.id})

    # -- daily alerts -----------------------------------------------------------------------

    def test_daily_alerts(self):
        exam_type = self.env['op.exam.type'].search([], limit=1) or self.env['op.exam.type'].create(
            {'name': 'Tws Type', 'code': 'TWS-T'})
        now = fields.Datetime.now()
        session = self.env['op.exam.session'].create({
            'name': 'Tws Session', 'exam_code': 'TWS-S', 'course_id': self.course.id, 'batch_id': self.batch.id,
            'exam_type': exam_type.id, 'start_date': (now - timedelta(days=5)).date(),
            'end_date': (now + timedelta(days=5)).date()})
        held = self.env['op.exam'].create({
            'name': 'Tws Paper', 'exam_code': 'TWS-P1', 'session_id': session.id, 'subject_id': self.maths.id,
            'start_time': now - timedelta(hours=5), 'end_time': now - timedelta(hours=3), 'total_marks': 50,
            'min_marks': 17, 'responsible_id': [(6, 0, self.faculty.ids)]})
        held.state = 'held'
        Alerts = self.env['bxi.teacher.alerts']
        Alerts._cron_daily()
        Alerts._cron_daily()
        notices = self._notices(self.teacher_user, 'marks_due')
        self.assertEqual(len(notices), 1, 'Once a day.')
        self.assertEqual(notices.res_id, held.id)

    def test_prose_reply_that_is_only_reasoning_is_not_shown(self):
        """A chat reply made only of the model's thinking is asked for again
        with more room; if it is thinking again, the ask fails."""
        replies = [('We need to answer the user...', {'from_reasoning': True, 'finish_reason': 'length'}),
                   ('Use algebra tiles.', {'finish_reason': 'stop'})]
        budgets = []

        def fake(self_, messages, max_tokens=2000):
            budgets.append(max_tokens)
            return replies[len(budgets) - 1]

        ai = self.env['bxi.teacher.ai']
        with patch.object(type(self.env['bxi.ai.client']), '_request', fake):
            self.assertEqual(ai._ask([{'role': 'user', 'content': 'Ideas?'}], max_tokens=2500), 'Use algebra tiles.')
        self.assertEqual(budgets, [2500, 5000])
        replies[1] = ('Still thinking...', {'from_reasoning': True})
        budgets.clear()
        with patch.object(type(self.env['bxi.ai.client']), '_request', fake), \
                self.assertRaisesRegex(UserError, 'ran out of room'):
            ai._ask([{'role': 'user', 'content': 'Ideas?'}])
        self.assertEqual(len(budgets), 2)

    def test_generate_notes_reads_other_shapes_and_asks_again(self):
        """Notes under other key names are read; a reply with no notes in it
        is asked for once more."""
        replies = [json.dumps({'title': 'Atoms', 'unexpected': 'x'}),
                   json.dumps([{'title': 'Atoms', 'overview': 'All about atoms.', 'content': '<p>Atoms</p>',
                                'points': ['Nucleus', 'Electrons']}])]
        calls = []

        def fake(self_, messages, max_tokens=2000):
            calls.append(1)
            return replies[len(calls) - 1], {}

        with patch.object(type(self.env['bxi.ai.client']), '_request', fake):
            notes = self.env['bxi.teacher.ai'].generate_notes({'class_name': 'Class 9', 'subject_name': 'Science',
                                                               'topic': 'Atoms', 'format_style': 'simple'})
        self.assertEqual(len(calls), 2)
        self.assertEqual((notes['summary'], notes['content_html'], notes['key_points']),
                         ('All about atoms.', '<p>Atoms</p>', ['Nucleus', 'Electrons']))
        replies[:] = [json.dumps({'title': 'x'}), json.dumps({'title': 'y'})]
        calls.clear()
        with patch.object(type(self.env['bxi.ai.client']), '_request', fake), self.assertRaises(UserError), \
                self.assertLogs('odoo.addons.bxi_teacher_workspace.models.ai_writer', 'WARNING') as logs:
            self.env['bxi.teacher.ai'].generate_notes({'class_name': 'Class 9', 'subject_name': 'Science',
                                                       'topic': 'Atoms'})
        self.assertEqual(len(calls), 2)
        # The rejected replies themselves are logged, to tell later what came back.
        self.assertEqual(len(logs.output), 2)
        self.assertIn('{"title": "x"}', logs.output[0])
        self.assertIn('{"title": "y"}', logs.output[1])

    def test_generate_notes_skips_a_placeholder_body(self):
        """A body of dots ("<p>...</p>", the requested shape copied) is no
        body: one under another key name is used, else the notes are made
        from the summary and key points."""
        replies = []

        def fake(self_, messages, max_tokens=2000):
            return replies.pop(0), {}

        spec = {'class_name': 'Class 9', 'subject_name': 'Science', 'topic': 'Atoms', 'format_style': 'bullet'}
        ai = self.env['bxi.teacher.ai']
        replies.append(json.dumps({'title': 'Atoms', 'summary': 'All about atoms & ions.', 'content_html': '<p>...</p>',
                                   'key_points': ['Nucleus', '...', 'Electrons']}))
        with patch.object(type(self.env['bxi.ai.client']), '_request', fake):
            notes = ai.generate_notes(spec)
        self.assertEqual(notes['key_points'], ['Nucleus', 'Electrons'])
        self.assertEqual(notes['content_html'],
                         '<p>All about atoms &amp; ions.</p><ul><li>Nucleus</li><li>Electrons</li></ul>')
        replies.append(json.dumps({'title': 'Atoms', 'summary': '-', 'content_html': '<p>…</p>',
                                   'body': '<h2>Atoms</h2><p>Tiny.</p>'}))
        with patch.object(type(self.env['bxi.ai.client']), '_request', fake):
            notes = ai.generate_notes(spec)
        self.assertEqual((notes['content_html'], notes['summary']), ('<h2>Atoms</h2><p>Tiny.</p>', ''))
        # Only a list of points: the notes are those points.
        replies.append(json.dumps(['Standard form: ax\u00b2 + bx + c = 0', 'Factorise']))
        with patch.object(type(self.env['bxi.ai.client']), '_request', fake):
            notes = ai.generate_notes(spec)
        self.assertEqual(notes['content_html'], '<ul><li>Standard form: ax\u00b2 + bx + c = 0</li><li>Factorise</li></ul>')
        # Nothing with words in it at all: asked again, then refused.
        replies[:] = [json.dumps({'content_html': '<p>...</p>', 'summary': '...'})] * 2
        with patch.object(type(self.env['bxi.ai.client']), '_request', fake), self.assertRaises(UserError), \
                self.assertLogs('odoo.addons.bxi_teacher_workspace.models.ai_writer', 'WARNING'):
            ai.generate_notes(spec)
        self.assertFalse(replies)
