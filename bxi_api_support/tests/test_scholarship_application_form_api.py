# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""Continue Application: the full scholarship application form - personal
and academic details, document slots, the Project Proposal questions,
saving a draft and submitting."""
import base64
import io
import zipfile
from datetime import timedelta

from PIL import Image

from odoo import fields
from odoo.tests import tagged

from odoo.addons.mail.tests.common import mail_new_test_user

from .common import ApiSupportHttpCase

PDF = b'%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n'
URL = '/api/v1/student/scholarships'


def _docx():
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w') as archive:
        archive.writestr('[Content_Types].xml', '<Types/>')
        archive.writestr('word/document.xml', '<w:document/>')
    return buffer.getvalue()


def _png():
    buffer = io.BytesIO()
    Image.new('RGB', (4, 4), 'blue').save(buffer, 'PNG')
    return buffer.getvalue()


def _words(count):
    return ' '.join(['idea'] * count)


@tagged('post_install', '-at_install')
class TestScholarshipApplicationFormApi(ApiSupportHttpCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()

        def user(login, groups='base.group_portal'):
            return mail_new_test_user(cls.env, login=login, password='FormPass1!', groups=groups)

        cls.student_user = user('saf_student')
        cls.parent_user = user('saf_parent')
        other_user = user('saf_other')
        user('saf_staff', 'base.group_user,bxi_school_scholarship.group_scholarship_staff')
        cls.course, cls.section = cls._create_class('SAF11')
        cls.student = cls._create_student('SAF-001', first_name='Sarah', last_name='Mitchell', gender='f',
                                          user=cls.student_user)
        cls.student.write({'birth_date': '2010-03-15', 'email': 'sarah@school.test', 'phone': '+91 98000 12345',
                           'street': '123 University Ave', 'city': 'Pune', 'zip': '411001'})
        cls._enroll(cls.student, cls.course, cls.section)
        other = cls._create_student('SAF-002', first_name='Other', user=other_user)
        cls._enroll(other, cls.course, cls.section)
        cls._create_parent(cls.parent_user, cls.student)
        today = fields.Date.today()
        cls.year = cls.env['op.academic.year'].create({
            'name': 'SAF Year', 'start_date': today - timedelta(days=60), 'end_date': today + timedelta(days=300)})
        cls.env['bxi.scholarship.program'].search([]).write({'is_published': False})
        cls.program = cls.env['bxi.scholarship.program'].create({
            'name': 'Tech Innovation Grant', 'is_published': True, 'academic_year_id': cls.year.id,
            'open_date': today - timedelta(days=5), 'deadline_date': today + timedelta(days=30),
            'requires_essay': False, 'requires_marksheet': False,
            'document_rules': 'Letters of recommendation must be on official letterhead\nTranscripts must be '
                              'official and sealed',
            'document_requirement_ids': [
                (0, 0, {'sequence': 1, 'name': 'Official Transcript', 'file_types': 'pdf'}),
                (0, 0, {'sequence': 2, 'name': 'Resume/CV'}),
                (0, 0, {'sequence': 3, 'name': 'Letter of Recommendation #1',
                        'description': 'From academic advisor or professor'}),
                (0, 0, {'sequence': 4, 'name': 'Letter of Recommendation #2', 'max_mb': 1}),
            ]})
        cls.program.action_add_project_proposal()
        cls.slots = {slot.name: slot for slot in cls.program.document_requirement_ids}
        cls.questions = {question.name: question for question in cls.program.question_ids}

    def _get(self, url, login='saf_student'):
        return self.url_open(URL + url, headers=self._headers(login, 'FormPass1!'))

    def _post(self, url, body=None, login='saf_student'):
        return self.url_open(URL + url, headers=self._headers(login, 'FormPass1!'), json=body or {}, method='POST')

    def _data(self, resp, status=200):
        self.assertEqual(resp.status_code, status, resp.text)
        return resp.json()['data']

    def _error(self, resp, status, code):
        self.assertEqual((resp.status_code, resp.json()['error']['code']), (status, code), resp.text)

    def _start(self):
        return self._data(self._post('', {'program_id': self.program.id}), 201)['id']

    def _upload(self, app, slot, content=PDF, name='file.pdf', login='saf_student'):
        return self._post('/%s/documents' % app, {'requirement_id': slot.id, 'attachments': [
            {'name': name, 'data': base64.b64encode(content).decode()}]}, login)

    def _proposal(self, **overrides):
        q = self.questions
        answers = {
            q['Project Title'].id: 'Smart Irrigation',
            q['Project Category'].id: q['Project Category'].option_ids[0].id,
            q['Project Summary'].id: _words(220),
            q['Problem Statement'].id: _words(320),
            q['Proposed Solution'].id: _words(520),
            q['Expected Impact'].id: _words(210),
            q['Project Timeline'].id: q['Project Timeline'].option_ids[2].id,
            q['Estimated Budget'].id: 25000,
            q['Technologies & Tools'].id: 'Python, Arduino',
        }
        answers.update({q[name].id: value for name, value in overrides.items()})
        return {str(key): value for key, value in answers.items()}

    # -- the form -------------------------------------------------------------------

    def test_start_prefills_the_form(self):
        app = self._start()
        form = self._data(self._get('/%s/application' % app))
        self.assertEqual([s['key'] for s in form['sections']], ['personal', 'academic', 'documents', 'questions-1'])
        personal = {f['key']: f for f in form['personal']['fields']}
        self.assertEqual((personal['first_name']['value'], personal['last_name']['value'],
                          personal['email']['value'], personal['birth_date']['value']),
                         ('Sarah', 'Mitchell', 'sarah@school.test', '2010-03-15'))
        self.assertEqual((personal['student_id_number']['value'], personal['student_id_number']['read_only']),
                         ('SAF-001', True))
        self.assertIn('Pune', personal['address']['value'])
        academic = {f['key']: f for f in form['academic']['fields']}
        self.assertEqual(academic['school']['value'], self.env.company.name)
        self.assertIn(self.course.name, academic['class']['value'])
        self.assertEqual([o['key'] for o in academic['result_scale']['options']], ['percent', 'cgpa10', 'gpa4'])
        status = {s['key']: s['status'] for s in form['sections']}
        self.assertEqual(status, {'personal': 'complete', 'academic': 'in_progress', 'documents': 'not_started',
                                  'questions-1': 'not_started'})
        documents = form['documents']
        self.assertEqual((documents['uploaded_count'], documents['required_count']), (0, 4))
        self.assertEqual(documents['rules'][0], 'Letters of recommendation must be on official letterhead')
        slot = documents['slots'][0]
        self.assertEqual((slot['name'], slot['accepted_types'], slot['max_mb'], slot['status']),
                         ('Official Transcript', ['pdf'], 10, 'required'))
        proposal = form['question_sections'][0]
        self.assertEqual((proposal['title'], len(proposal['questions'])), ('Project Proposal', 11))
        summary = next(q for q in proposal['questions'] if q['label'] == 'Project Summary')
        self.assertEqual((summary['min_words'], summary['max_words'], summary['type']), (200, 300, 'text'))
        category = next(q for q in proposal['questions'] if q['label'] == 'Project Category')
        self.assertIn('Technology & Software', [o['name'] for o in category['options']])
        supporting = proposal['questions'][-1]
        self.assertEqual((supporting['type'], supporting['required'], supporting['max_mb']), ('file', False, 25))
        self.assertFalse(form['can_submit'])
        self.assertTrue(form['editable'])
        self.assertGreater(form['progress'], 0)
        self.assertLess(form['progress'], 100)
        # The details screen points to it.
        self.assertEqual(self._data(self._get('/%s' % app))['application_url'], '%s/%s/application' % (URL, app))

    def test_program_preview_shows_the_form(self):
        data = self._data(self._get('/programs/%s' % self.program.id))
        self.assertEqual([s['title'] for s in data['form']['sections']],
                         ['Personal Information', 'Academic Information', 'Required Documents', 'Project Proposal'])
        self.assertEqual(len(data['form']['documents']['slots']), 4)
        self.assertIsNone(data['form']['question_sections'][0]['questions'][0]['value'])

    def test_save_draft(self):
        app = self._start()
        url = '/%s/application' % app
        title = self.questions['Project Title']
        summary = self.questions['Project Summary']
        form = self._data(self._post(url, {
            'academic': {'passing_year': '2027', 'result': 3.85, 'result_scale': 'gpa4', 'stream': 'Science',
                         'achievements': "Dean's List"},
            'answers': {str(title.id): '  Smart Irrigation ', str(summary.id): _words(50),
                        str(self.questions['Estimated Budget'].id): 0},
        }))
        academic = {f['key']: f['value'] for f in form['academic']['fields']}
        self.assertEqual((academic['result'], academic['result_scale'], academic['passing_year']), (3.85, 'gpa4', '2027'))
        self.assertEqual({s['key']: s['status'] for s in form['sections']}['academic'], 'complete')
        rows = {q['label']: q for q in form['question_sections'][0]['questions']}
        self.assertEqual((rows['Project Title']['value'], rows['Project Summary']['word_count']), ('Smart Irrigation', 50))
        self.assertEqual(rows['Estimated Budget']['value'], 0.0, 'An amount of 0 is an answer.')
        self.assertEqual(form['question_sections'][0]['status'], 'in_progress')
        # A short summary is fine in a draft, and is what is missing.
        self.assertIn({'key': 'question:%s' % summary.id, 'label': 'Project Summary: at least 200 words',
                       'section': 'questions-1'}, form['missing'])
        # Clearing an answer.
        form = self._data(self._post(url, {'answers': {str(title.id): None}}))
        self.assertIsNone({q['label']: q for q in form['question_sections'][0]['questions']}['Project Title']['value'])
        # The student's record is not changed by the copy.
        self._data(self._post(url, {'personal': {'first_name': 'Sara'}}))
        self.assertEqual(self.student.first_name, 'Sarah')

    def test_save_checks_values(self):
        app = self._start()
        url = '/%s/application' % app
        q = self.questions
        for body, code in (
                ({'personal': {'email': 'not-an-email'}}, 'invalid_email'),
                ({'personal': {'phone': 'call me'}}, 'invalid_phone'),
                ({'personal': {'birth_date': '2999-01-01'}}, 'invalid_birth_date'),
                ({'personal': {'birth_date': '15/03/2010'}}, 'invalid_birth_date'),
                ({'personal': {'nickname': 'x'}}, 'invalid_field'),
                ({'personal': ['x']}, 'invalid_personal'),
                ({'academic': {'result': 5, 'result_scale': 'gpa4'}}, 'invalid_result'),
                ({'academic': {'result': 'high'}}, 'invalid_result'),
                ({'academic': {'result_scale': 'grade'}}, 'invalid_result_scale'),
                ({'academic': {'school': 'x' * 151}}, 'invalid_school'),
                ({'answers': {str(q['Project Summary'].id): _words(301)}}, 'too_many_words'),
                ({'answers': {str(q['Project Category'].id): 999999}}, 'invalid_answer'),
                ({'answers': {str(q['Project Category'].id): q['Project Timeline'].option_ids[0].id}},
                 'invalid_answer'),
                ({'answers': {str(q['Estimated Budget'].id): -5}}, 'invalid_answer'),
                ({'answers': {str(q['Estimated Budget'].id): True}}, 'invalid_answer'),
                ({'answers': {str(q['Supporting Materials'].id): 'x'}}, 'invalid_answer'),
                ({'answers': {'999999': 'x'}}, 'invalid_question'),
                ({'answers': ['x']}, 'invalid_answers'),
                ({'project': {}}, 'invalid_field')):
            self._error(self._post(url, body), 400, code)
        self._error(self._post(url, {}, login='saf_other'), 404, 'not_found')

    def test_document_slots(self):
        app = self._start()
        transcript, cv = self.slots['Official Transcript'], self.slots['Resume/CV']
        form = self._data(self._upload(app, transcript, name='transcript_sarah.pdf'), 201)
        self.assertEqual([d['requirement_id'] for d in form['documents']], [transcript.id])
        self._data(self._upload(app, cv, _docx(), 'resume.docx'), 201)
        self._error(self._upload(app, transcript, _docx(), 'transcript.docx'), 400, 'too_many_files')
        self._error(self._upload(app, self.slots['Letter of Recommendation #1'], _png(), 'letter.png'), 400,
                    'invalid_file_type')
        self._error(self._upload(app, self.slots['Letter of Recommendation #2'], PDF + b'0' * (1024 * 1024 + 1)),
                    413, 'file_too_large')
        self._error(self._post('/%s/documents' % app, {'requirement_id': 999999, 'attachments': [
            {'name': 'x.pdf', 'data': base64.b64encode(PDF).decode()}]}), 400, 'invalid_requirement_id')
        form = self._data(self._get('/%s/application' % app))
        documents = form['documents']
        self.assertEqual(documents['uploaded_count'], 2)
        slots = {slot['name']: slot for slot in documents['slots']}
        self.assertEqual((slots['Resume/CV']['status'], slots['Resume/CV']['files'][0]['name']), ('uploaded', 'resume.docx'))
        self.assertEqual({s['key']: s['status'] for s in form['sections']}['documents'], 'in_progress')

        # The pencil: the file is swapped, the old one is gone.
        document = slots['Official Transcript']['files'][0]
        old = self.env['bxi.student.scholarship.document'].browse(document['id']).attachment_id
        form = self._data(self._post('/%s/documents/%s/replace' % (app, document['id']), {'attachments': [
            {'name': 'transcript_v2.pdf', 'data': base64.b64encode(PDF).decode()}]}))
        self.assertEqual({s['name']: s for s in form['documents']['slots']}['Official Transcript']['files'][0]['name'],
                         'transcript_v2.pdf')
        self.assertFalse(old.exists())
        self._error(self._post('/%s/documents/%s/replace' % (app, document['id']), {'attachments': [
            {'name': 'x.docx', 'data': base64.b64encode(_docx()).decode()}]}), 400, 'invalid_file_type')
        view = self.url_open(slots['Resume/CV']['files'][0]['view_url'])
        self.assertEqual(view.status_code, 200)

    def test_answer_files(self):
        app = self._start()
        question = self.questions['Supporting Materials']
        url = '/%s/answers/%s/files' % (app, question.id)
        form = self._data(self._post(url, {'attachments': [{'name': 'diagram.png',
                                                             'data': base64.b64encode(_png()).decode()}]}), 201)
        row = {q['label']: q for q in form['question_sections'][0]['questions']}['Supporting Materials']
        self.assertEqual([f['name'] for f in row['files']], ['diagram.png'])
        self.assertEqual(self.url_open(row['files'][0]['view_url']).status_code, 200)
        self._error(self._post(url, {'attachments': [{'name': 'notes.txt',
                                                      'data': base64.b64encode(b'plain text').decode()}]}),
                    400, 'invalid_file_type')
        self._error(self._post('/%s/answers/%s/files' % (app, self.questions['Project Title'].id), {}), 404,
                    'not_found')
        form = self._data(self._post('%s/%s/delete' % (url, row['files'][0]['id'])))
        row = {q['label']: q for q in form['question_sections'][0]['questions']}['Supporting Materials']
        self.assertEqual(row['files'], [])
        self.assertFalse(self.env['bxi.student.scholarship.answer'].search(
            [('scholarship_id', '=', app), ('question_id', '=', question.id)]))

    def test_submit_needs_every_section(self):
        app = self._start()
        url = '/%s/application' % app
        self._data(self._post(url, {'academic': {'passing_year': '2027', 'result': 88.5},
                                    'answers': self._proposal(**{'Project Summary': _words(150)})}))
        for name, slot in self.slots.items():
            self._data(self._upload(app, slot), 201)
        resp = self._post('/%s/submit' % app)
        self.assertEqual(resp.status_code, 400, resp.text)
        error = resp.json()['error']
        self.assertEqual(error['code'], 'incomplete')
        self.assertEqual(error['missing'], [{'key': 'question:%s' % self.questions['Project Summary'].id,
                                             'label': 'Project Summary: at least 200 words',
                                             'section': 'questions-1'}])
        form = self._data(self._post(url, {'answers': self._proposal()}, login='saf_parent'))
        self.assertTrue(form['can_submit'], form['missing'])
        required = sum(s['required_count'] for s in form['sections'])
        self.assertEqual(form['progress'], round(100.0 * required / (required + 1)), 'Handing it in is the last step.')
        submitted = self._data(self._post('/%s/submit' % app))
        self.assertEqual(submitted['status'], 'pending')
        self._error(self._post(url, {'answers': self._proposal()}), 400, 'already_submitted')
        form = self._data(self._get(url))
        self.assertEqual((form['editable'], form['progress']), (False, 100))

        # The office sees what was filled in.
        staff = self.url_open('/api/v1/scholarships/%s' % app, headers=self._headers('saf_staff', 'FormPass1!'))
        self.assertEqual(staff.status_code, 200, staff.text)
        sent = staff.json()['data']['application_form']
        self.assertEqual({f['key']: f['value'] for f in sent['academic']['fields']}['result'], 88.5)
        self.assertEqual(sent['question_sections'][0]['questions'][0]['value'], 'Smart Irrigation')

    def test_legacy_boxes_and_slots_agree(self):
        program = self.env['bxi.scholarship.program'].create({
            'name': 'SAF Need', 'requires_income_certificate': True, 'requires_marksheet': False})
        slot = program.document_requirement_ids
        self.assertEqual((slot.legacy_doc_type, slot.name), ('income_certificate', 'Income certificate'))
        program.requires_income_certificate = False
        self.assertFalse(program.document_requirement_ids)
        program.requires_recommendation = True
        program.document_requirement_ids.unlink()
        self.assertFalse(program.requires_recommendation, 'Removing the slot unticks the box.')
