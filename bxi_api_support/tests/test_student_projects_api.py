# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""The student app's Project Workspace: projects are homework whose type is
marked Project; summary, list, detail, draft uploads, submit and the
teacher's review through the homework APIs."""
import base64
from datetime import timedelta

from odoo import fields
from odoo.tests import tagged

from odoo.addons.mail.tests.common import mail_new_test_user

from .common import ApiSupportHttpCase

PDF = base64.b64encode(b'%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n').decode()


@tagged('post_install', '-at_install')
class TestStudentProjectsApi(ApiSupportHttpCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.company.resource_calendar_id.tz = 'Asia/Kolkata'
        cls.student_user = mail_new_test_user(cls.env, login='pj_student', password='StudentPass1!',
                                              groups='base.group_portal')
        cls.other_user = mail_new_test_user(cls.env, login='pj_other', password='OtherPass1!',
                                            groups='base.group_portal')
        cls.parent_user = mail_new_test_user(cls.env, login='pj_parent', password='ParentPass1!',
                                             groups='base.group_portal')
        cls.teacher_user = mail_new_test_user(cls.env, login='pj_teacher', password='TeacherPass1!',
                                              groups='base.group_user,openeducat_core.group_op_faculty')
        cls.course, cls.section = cls._create_class('PJ10')
        cls.cs = cls.env['op.subject'].create({'name': 'PJ Computer Science', 'code': 'PJ-CS'})
        cls.science = cls.env['op.subject'].create({'name': 'PJ Science', 'code': 'PJ-SCI'})
        cls.student = cls._create_student('PJ-001', first_name='Alex', last_name='Johnson', user=cls.student_user)
        cls._enroll(cls.student, cls.course, cls.section)
        cls.other = cls._create_student('PJ-002', first_name='Other', last_name='Kid', user=cls.other_user)
        cls._enroll(cls.other, cls.course, cls.section)
        cls._create_parent(cls.parent_user, cls.student)
        cls.teacher = cls._create_faculty(cls.teacher_user, first_name='Sarah', last_name='Lee')
        cls.teacher.write({'assigned_course_ids': [(6, 0, cls.course.ids)],
                           'assigned_batch_ids': [(6, 0, cls.section.ids)]})
        Type = cls.env['grading.assignment.type']
        cls.project_type = Type.create({'name': 'PJ Project', 'code': 'PJ-PRJ', 'bxi_is_project': True})
        cls.homework_type = Type.create({'name': 'PJ Homework', 'code': 'PJ-HW'})

    def _get(self, url, login='pj_student', password='StudentPass1!'):
        return self.url_open(url, headers=self._headers(login, password))

    def _post(self, url, body, login='pj_student', password='StudentPass1!'):
        return self.url_open(url, headers=self._headers(login, password), json=body, method='POST')

    def _data(self, resp):
        self.assertLess(resp.status_code, 300, resp.text)
        return resp.json()['data']

    def _error(self, resp, status, code):
        self.assertEqual(resp.status_code, status, resp.text)
        self.assertEqual(resp.json()['error']['code'], code)

    def _project(self, name, due_days, subject=None, marks=25, kind=None, students=None, publish=True):
        due = fields.Datetime.now() + timedelta(days=due_days)
        assignment = self.env['op.assignment'].create({
            'name': name, 'course_id': self.course.id, 'batch_id': self.section.id,
            'subject_id': (subject or self.cs).id, 'faculty_id': self.teacher.id,
            'assignment_type': (kind or self.project_type).id,
            'issued_date': due - timedelta(days=25), 'submission_date': due, 'marks': marks,
            'description': 'Build it', 'allocation_ids': [(6, 0, (students or self.student | self.other).ids)]})
        if publish:
            assignment.act_publish()
        return assignment

    def _sub(self, assignment, state, marks=0.0, student=None):
        return self.env['op.assignment.sub.line'].create({
            'assignment_id': assignment.id, 'student_id': (student or self.student).id, 'state': state,
            'marks': marks, 'description': 'My work'})

    def test_workspace_summary_and_list(self):
        done_a = self._project('PJ Portfolio Website', -20)
        self._sub(done_a, 'accept', 22)  # 88%
        done_b = self._project('PJ Weather Station', -15, subject=self.science, marks=20)
        self._sub(done_b, 'accept', 18)  # 90%
        working = self._project('PJ Chat App', 6)
        self._sub(working, 'draft')
        changes = self._project('PJ Calculator', 3)
        self._sub(changes, 'change')
        fresh = self._project('PJ Game', 14)
        late = self._project('PJ Robot', -2)
        review = self._project('PJ Survey', 1)
        self._sub(review, 'submit')
        self._project('PJ Plain Homework', 2, kind=self.homework_type)

        data = self._data(self._get('/api/v1/student/projects'))
        summary = data['summary']
        self.assertEqual({k: summary[k] for k in ('total', 'completed', 'in_progress', 'submitted', 'not_started',
                                                 'overdue', 'average_grade')},
                         {'total': 7, 'completed': 2, 'in_progress': 2, 'submitted': 1, 'not_started': 1,
                          'overdue': 1, 'average_grade': 89.0})
        rows = {r['id']: r for r in data['projects']}
        self.assertNotIn('PJ Plain Homework', [r['title'] for r in data['projects']])
        self.assertEqual(rows[done_a.id]['grade'], {'marks': 22.0, 'out_of': 25.0, 'percent': 88.0})
        self.assertEqual(rows[done_a.id]['status'], {'key': 'completed', 'label': 'Completed'})
        self.assertEqual(rows[done_a.id]['progress'], {'step': 4, 'of': 4, 'percent': 100})
        self.assertEqual(rows[review.id]['status']['label'], 'Under Review')
        self.assertEqual(rows[changes.id]['status']['key'], 'changes_requested')
        self.assertEqual((rows[late.id]['status']['key'], rows[fresh.id]['status']['key']), ('overdue', 'not_started'))
        self.assertEqual(rows[fresh.id]['days_left'], 14)
        self.assertEqual([s['name'] for s in data['subjects']], ['PJ Computer Science', 'PJ Science'])

        in_progress = self._data(self._get('/api/v1/student/projects?status=in_progress'))['projects']
        self.assertEqual({r['id'] for r in in_progress}, {working.id, changes.id})
        science = self._data(self._get('/api/v1/student/projects?subject_id=%s' % self.science.id))['projects']
        self.assertEqual([r['id'] for r in science], done_b.ids)
        self.assertEqual([r['id'] for r in self._data(self._get('/api/v1/student/projects?q=robot'))['projects']],
                         late.ids)
        self._error(self._get('/api/v1/student/projects?status=done'), 400, 'invalid_status')

        # The parent sees the same workspace.
        parent = self._data(self._get('/api/v1/student/projects', 'pj_parent', 'ParentPass1!'))
        self.assertEqual(parent['summary']['total'], 7)

    def test_draft_submit_and_review(self):
        project = self._project('PJ Library System', 5)
        project.bxi_requirements = 'Submit the source as a ZIP\nInclude a README'
        url = '/api/v1/student/projects/%s' % project.id
        detail = self._data(self._get(url))
        self.assertEqual((detail['status']['key'], detail['can_upload'], detail['can_submit']),
                         ('not_started', True, False))
        self.assertEqual(detail['requirements'], ['Submit the source as a ZIP', 'Include a README'])
        # The brief's web link (a video, a site) opens at its own address.
        self.env['ir.attachment'].create({'name': 'Tutorial', 'type': 'url', 'url': 'https://example.com/tutorial',
                                          'res_model': 'op.assignment', 'res_id': project.id})
        brief = self._data(self._get(url))['brief_files']
        self.assertEqual([(f['is_link'], f['view_url'], f['download_url']) for f in brief],
                         [(True, 'https://example.com/tutorial', None)])
        self._error(self._post(url + '/submit', {}), 400, 'missing_content')
        self._error(self._post(url + '/draft', {}), 400, 'missing_content')

        detail = self._data(self._post(url + '/draft', {'attachments': [
            {'name': 'design.pdf', 'data': PDF, 'mimetype': 'application/pdf'},
            {'name': 'notes.pdf', 'data': PDF, 'mimetype': 'application/pdf'}]}))
        self.assertEqual((detail['status']['key'], detail['can_submit']), ('in_progress', True))
        files = detail['submission']['files']
        self.assertEqual([f['name'] for f in files], ['design.pdf', 'notes.pdf'])
        self.assertIn('/api/v1/assignments/attachments/%s?token=' % files[0]['id'], files[0]['download_url'])
        self.assertEqual(self._get(files[0]['download_url']).status_code, 200)
        self.assertEqual(self.url_open(files[0]['download_url']).status_code, 200, 'Opens without the header.')
        self.assertEqual(self.url_open(files[0]['view_url']).status_code, 200)
        self.assertEqual(self._get('/api/v1/assignments/attachments/%s' % files[0]['id'],
                                   'pj_other', 'OtherPass1!').status_code, 403)
        self.assertEqual(self.env['op.assignment.sub.line'].search([('assignment_id', '=', project.id)]).state,
                         'draft', 'A draft is not handed in.')

        detail = self._data(self._post(url + '/files/%s/delete' % files[1]['id'], {}))
        self.assertEqual([f['name'] for f in detail['submission']['files']], ['design.pdf'])
        self._error(self._post(url + '/files/999999/delete', {}), 404, 'not_found')

        detail = self._data(self._post(url + '/submit', {'description': 'Final version with README'}))
        self.assertEqual((detail['status']['key'], detail['can_upload']), ('submitted', False))
        self.assertEqual(detail['submission']['description'], 'Final version with README')
        self.assertIn('submitted', [step['key'] for step in detail['timeline']])
        self._error(self._post(url + '/draft', {'description': 'more'}), 400, 'already_submitted')

        # The teacher asks for changes, then accepts - homework review APIs.
        submission_id = detail['submission']['id']
        self._data(self._post('/api/v1/assignments/submissions/%s/request-changes' % submission_id,
                              {'note': 'Add screenshots'}, 'pj_teacher', 'TeacherPass1!'))
        detail = self._data(self._get(url))
        self.assertEqual((detail['status']['label'], detail['submission']['feedback'], detail['can_upload']),
                         ('Changes Requested', 'Add screenshots', True))
        self._data(self._post(url + '/submit', {'attachments': [
            {'name': 'screens.pdf', 'data': PDF, 'mimetype': 'application/pdf'}]}))
        self._data(self._post('/api/v1/assignments/submissions/%s/accept' % submission_id,
                              {'marks': 23, 'note': 'Great work'}, 'pj_teacher', 'TeacherPass1!'))
        detail = self._data(self._get(url))
        self.assertEqual((detail['status']['key'], detail['grade']['percent'], detail['submission']['feedback']),
                         ('completed', 92.0, 'Great work'))
        self.assertEqual(len(detail['submission']['files']), 2)

    def test_access_rules(self):
        project = self._project('PJ Secret', 5, students=self.student)
        homework = self._project('PJ Worksheet', 5, kind=self.homework_type)
        url = '/api/v1/student/projects/%s' % project.id
        self._error(self._get(url, 'pj_other', 'OtherPass1!'), 404, 'not_found')
        self._error(self._get('/api/v1/student/projects/%s' % homework.id), 404, 'not_found')
        self._data(self._get(url, 'pj_parent', 'ParentPass1!'))
        self._error(self._post(url + '/draft', {'description': 'x'}, 'pj_parent', 'ParentPass1!'), 403, 'forbidden')
        self.assertFalse(self._data(self._get(url, 'pj_parent', 'ParentPass1!'))['can_upload'])
        self._error(self._post(url + '/draft', {'description': 'x'}, 'pj_other', 'OtherPass1!'), 404, 'not_found')
        draft = self._project('PJ Unpublished', 5, publish=False)
        self._error(self._get('/api/v1/student/projects/%s' % draft.id), 404, 'not_found')
        project.act_finish()
        self._error(self._post(url + '/draft', {'description': 'late'}), 400, 'project_closed')
        self._error(self._post(url + '/draft', {'description': 7}), 400, 'project_closed')
        open_one = self._project('PJ Open', 5)
        self._error(self._post('/api/v1/student/projects/%s/draft' % open_one.id, {'description': 7}),
                    400, 'invalid_description')

    def test_notification_and_teacher_side(self):
        project = self._project('PJ Smart Farm', 7)
        note = self.env['bxi.notification'].search([('user_id', '=', self.student_user.id),
                                                    ('res_id', '=', project.id), ('res_model', '=', 'op.assignment')])
        self.assertEqual((note.category, note.title), ('project', 'New project: PJ Smart Farm'))
        card = next(n for n in self._data(self._get('/api/v1/notifications?tab=assignments'))['notifications']
                    if n['id'] == note.id)
        self.assertEqual((card['label'], card['action']['label'], card['action']['screen']),
                         ('Assignment', 'View Project', 'project'))

        created = self._data(self._post('/api/v1/assignments', {
            'name': 'PJ Science Fair Model', 'description': 'Build a working model', 'batch_id': self.section.id,
            'subject_id': self.science.id, 'assignment_type_id': self.project_type.id, 'marks': 50,
            'submission_date': fields.Datetime.to_string(fields.Datetime.now() + timedelta(days=20)),
            'chapter': 'Energy', 'difficulty': 'hard', 'requirements': ['Poster', 'Working model'],
        }, 'pj_teacher', 'TeacherPass1!'))
        self.assertEqual((created['is_project'], created['chapter'], created['requirements']),
                         (True, 'Energy', ['Poster', 'Working model']))
        self._error(self._post('/api/v1/assignments', {
            'name': 'PJ Bad', 'description': 'x', 'batch_id': self.section.id, 'subject_id': self.science.id,
            'assignment_type_id': self.project_type.id, 'difficulty': 'extreme',
            'submission_date': fields.Datetime.to_string(fields.Datetime.now() + timedelta(days=2)),
        }, 'pj_teacher', 'TeacherPass1!'), 400, 'invalid_difficulty')
        mine = self._data(self._get('/api/v1/assignments?kind=project', 'pj_teacher', 'TeacherPass1!'))
        self.assertEqual({a['name'] for a in mine['assignments']}, {'PJ Smart Farm', 'PJ Science Fair Model'})
        self._error(self._get('/api/v1/assignments?kind=essay', 'pj_teacher', 'TeacherPass1!'), 400, 'invalid_kind')
        homework_only = self._data(self._get('/api/v1/assignments?kind=homework'))['assignments']
        self.assertNotIn('PJ Smart Farm', [a['name'] for a in homework_only])

        types = self._data(self._get('/api/v1/masters/assignment-types', 'pj_teacher', 'TeacherPass1!'))
        rows = types if isinstance(types, list) else next(v for v in types.values() if isinstance(v, list))
        self.assertTrue(next(t for t in rows if t['id'] == self.project_type.id)['bxi_is_project'])

    def test_project_type_setup(self):
        Type = self.env['grading.assignment.type']
        Type.search([]).bxi_is_project = False
        named = Type.create({'name': 'Project', 'code': 'PJ-SETUP'})
        Type._bxi_setup_project_type()
        self.assertTrue(named.bxi_is_project)
        # Already marked: nothing changes, nothing is created.
        count = Type.search_count([])
        Type._bxi_setup_project_type()
        self.assertEqual(Type.search_count([]), count)
