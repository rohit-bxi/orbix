# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""The student app's Health Report, Academic Report Card (with remarks and
meeting requests) and Document screens."""
import base64
import io
from datetime import timedelta
from unittest.mock import patch

from PIL import Image, ImageDraw, ImageFilter

from odoo import fields
from odoo.exceptions import AccessError, UserError
from odoo.tests import tagged

from odoo.addons.mail.tests.common import mail_new_test_user

from ..controllers import file_links
from ..models import report_card
from .common import ApiSupportHttpCase

PASSWORD = 'ScrPass1!'


def make_pdf(*lines):
    """A one-page PDF whose text can be read back."""
    text = 'BT /F1 12 Tf 60 770 Td ' + ' '.join('(%s) Tj 0 -20 Td' % line for line in lines) + ' ET'
    objects = ['<< /Type /Catalog /Pages 2 0 R >>', '<< /Type /Pages /Kids [3 0 R] /Count 1 >>',
               '<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 5 0 R >> >>'
               ' /Contents 4 0 R >>',
               '<< /Length %d >>\nstream\n%s\nendstream' % (len(text), text),
               '<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>']
    out, offsets = '%PDF-1.4\n', []
    for index, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += '%d 0 obj\n%s\nendobj\n' % (index, body)
    start = len(out)
    out += 'xref\n0 6\n0000000000 65535 f \n' + ''.join('%010d 00000 n \n' % o for o in offsets)
    return (out + 'trailer << /Size 6 /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF' % start).encode()


def make_png(size=(900, 700), blur=0):
    image = Image.new('RGB', size, 'white')
    draw = ImageDraw.Draw(image)
    for y in range(20, size[1], 14):
        for x in range(20, size[0], 30):
            draw.rectangle([x, y, x + 16, y + 6], fill='black')
    if blur:
        image = image.filter(ImageFilter.GaussianBlur(blur))
    out = io.BytesIO()
    image.save(out, 'PNG')
    return out.getvalue()


class ScreensCase(ApiSupportHttpCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()

        def user(login, groups='base.group_portal'):
            return mail_new_test_user(cls.env, login=login, password=PASSWORD, groups=groups)

        cls.student_user = user('sc_student')
        cls.parent_user = user('sc_parent')
        cls.other_user = user('sc_other')
        cls.teacher_user = user('sc_teacher', 'base.group_user,openeducat_core.group_op_faculty')
        cls.stranger_user = user('sc_stranger', 'base.group_user,openeducat_core.group_op_faculty')
        cls.nurse_user = user('sc_nurse', 'base.group_user,op_health_center.group_health_staff')
        cls.office_user = user('sc_office', 'base.group_user,openeducat_core.group_op_back_office_admin')
        cls.course, cls.section = cls._create_class('SC9')
        cls.student = cls._create_student('SC-001', first_name='Riya', last_name='Mehta', user=cls.student_user)
        cls.student.birth_date = '2012-03-05'
        cls._enroll(cls.student, cls.course, cls.section)
        cls.other = cls._create_student('SC-002', first_name='Other', user=cls.other_user)
        cls._enroll(cls.other, cls.course, cls.section)
        cls.parent = cls._create_parent(cls.parent_user, cls.student)
        cls.teacher = cls._create_faculty(cls.teacher_user, first_name='Class')
        cls.stranger = cls._create_faculty(cls.stranger_user, first_name='Stranger')
        cls.section.class_teacher_id = cls.teacher
        cls.today = fields.Date.today()

    def _get(self, url, login='sc_student'):
        return self.url_open(url, headers=self._headers(login, PASSWORD))

    def _post(self, url, body=None, login='sc_student'):
        return self.url_open(url, headers=self._headers(login, PASSWORD), json=body or {}, method='POST')

    def _data(self, resp, status=200):
        self.assertEqual(resp.status_code, status, resp.text[:500])
        return resp.json()['data']

    def _error(self, resp, status, code):
        self.assertEqual(resp.status_code, status, resp.text[:500])
        self.assertEqual(resp.json()['error']['code'], code)

    def _told(self, user, category):
        return self.env['bxi.notification'].search([('user_id', '=', user.id), ('category', '=', category)])


@tagged('post_install', '-at_install')
class TestStudentHealthApi(ScreensCase):
    URL = '/api/v1/student/health-report'

    def _checkup(self, **vals):
        return self.env['op.health.checkup'].create(dict({
            'type': 'student', 'student_id': self.student.id, 'state': 'completed', 'checkup_date': self.today,
        }, **vals))

    def _dose(self, vaccine, state='completed', **vals):
        return self.env['op.health.vaccination'].create(dict({
            'type': 'student', 'student_id': self.student.id, 'vaccine_id': vaccine.id, 'state': state,
        }, **vals))

    def test_nothing_recorded(self):
        data = self._data(self._get(self.URL))
        self.assertIsNone(data['measurements'])
        self.assertIsNone(data['lab_results'])
        self.assertEqual(data['summary'], {'health_score': None, 'assessments': 0, 'health_status': None})
        self.assertEqual((data['vaccinations'], data['medical_history']['allergies']), ([], []))

    def test_report(self):
        self._checkup(checkup_date=self.today - timedelta(days=90), height_cm=150, weight_kg=40, health_score=85,
                      fitness_status='fit')
        self._checkup(height_cm=165, weight_kg=57, body_fat=18.5, general_remarks='private remark')
        self._checkup(state='scheduled', height_cm=1, weight_kg=1, checkup_date=self.today + timedelta(days=5))
        Lab = self.env['op.health.lab.result']
        Lab.create({'student_id': self.student.id, 'name': 'Old', 'value': '1', 'test_date': '2020-01-01'})
        Lab.create({'student_id': self.student.id, 'name': 'Cholesterol', 'value': '180 mg/dL',
                    'reference_range': '<200 mg/dL', 'test_date': self.today - timedelta(days=3)})
        self.env['op.health.allergy'].create({'student_id': self.student.id, 'name': 'Penicillin',
                                              'severity': 'severe'})
        Medicine = self.env['op.health.medication']
        Medicine.create({'student_id': self.student.id, 'name': 'Vitamin D3', 'dosage': '1000 IU daily'})
        Medicine.create({'student_id': self.student.id, 'name': 'Finished', 'end_date': '2020-01-01'})
        self.student.write({'chronic_conditions': 'Asthma\n\nMigraine', 'medical_notes': 'secret note'})
        resp = self._get(self.URL)
        data = self._data(resp)
        self.assertEqual(data['summary'], {'health_score': 85, 'assessments': 4,
                                           'health_status': {'key': 'fit', 'label': 'Fit'}})
        measured = data['measurements']
        self.assertEqual((measured['height_cm'], measured['bmi'], measured['body_fat']), (165, 20.9, 18.5))
        self.assertIsNone(measured['bmi_category'], 'No adult label for a child.')
        self.assertEqual([r['test'] for r in data['lab_results']['results']], ['Cholesterol'])
        self.assertEqual(data['medical_history']['allergies'][0]['severity']['key'], 'severe')
        self.assertEqual([m['name'] for m in data['medical_history']['medications']], ['Vitamin D3'])
        self.assertEqual(data['medical_history']['conditions'], ['Asthma', 'Migraine'])
        self.assertEqual(data['last_updated'], fields.Date.to_string(self.today))
        self.assertNotIn('secret note', resp.text)
        self.assertNotIn('private remark', resp.text)

    def test_vaccinations(self):
        vaccine = {key: self.env['op.health.vaccine.type'].create({'name': 'SC ' + key, 'doses_required': 2})
                   for key in ('done', 'soon', 'late', 'missed', 'planned', 'renewed')}
        day = timedelta(days=1)
        self._dose(vaccine['done'], date_administered=self.today - 10 * day)
        self._dose(vaccine['soon'], date_administered=self.today - 10 * day, next_due_date=self.today + 10 * day)
        self._dose(vaccine['late'], date_administered=self.today - 90 * day, next_due_date=self.today - day)
        self._dose(vaccine['missed'], 'missed', scheduled_date=self.today - 10 * day)
        self._dose(vaccine['planned'], 'scheduled', scheduled_date=self.today + 60 * day)
        # The second dose settles what the first one left due.
        self._dose(vaccine['renewed'], date_administered=self.today - 90 * day, next_due_date=self.today - 30 * day)
        self._dose(vaccine['renewed'], date_administered=self.today - 30 * day, dose_number=2)
        rows = self._data(self._get(self.URL))['vaccinations']
        self.assertEqual({r['vaccine']['name'][3:]: r['status']['key'] for r in rows}, {
            'done': 'up_to_date', 'soon': 'due_soon', 'late': 'overdue', 'missed': 'overdue',
            'planned': 'scheduled', 'renewed': 'up_to_date'})

    def test_text_allergy(self):
        self.student.write({'is_allergy': True, 'allergy': 'Peanuts'})
        self.assertEqual(self._data(self._get(self.URL))['medical_history']['allergies'],
                         [{'name': 'Peanuts', 'severity': None, 'note': None}])

    def test_access(self):
        url = self.URL + '?student_id=%s' % self.student.id
        for login in ('sc_student', 'sc_parent', 'sc_nurse'):
            self._data(self._get(url, login))
        for login in ('sc_other', 'sc_teacher', 'sc_stranger', 'sc_office'):
            self._error(self._get(url, login), 403, 'forbidden')
            self._error(self._get(self.URL + '/pdf?student_id=%s' % self.student.id, login), 403, 'forbidden')
        self.assertEqual(self.url_open(url).status_code, 401)

    def test_pdf(self):
        self._error(self._get(self.URL + '/pdf'), 404, 'no_health_records')
        self._checkup(height_cm=165, weight_kg=57, health_score=85, general_remarks='private remark')
        self.env['op.health.allergy'].create({'student_id': self.student.id, 'name': 'Penicillin',
                                              'severity': 'severe'})
        data = self._data(self._get(self.URL))
        self.assertEqual(data['pdf_url'], self.URL + '/pdf?student_id=%s' % self.student.id)
        for login in ('sc_student', 'sc_parent', 'sc_nurse'):
            resp = self._get(data['pdf_url'], login)
            self.assertEqual((resp.status_code, resp.headers['Content-Type']), (200, 'application/pdf'),
                             resp.text[:300])
        # Only medical history recorded (no checkup yet) is enough for a PDF.
        self.env['op.health.checkup'].search([('student_id', '=', self.student.id)]).unlink()
        self.assertEqual(self._get(self.URL + '/pdf').status_code, 200)

        self._checkup(height_cm=165, weight_kg=57, health_score=85, general_remarks='private remark')
        from odoo.addons.bxi_api_support.controllers.student_health import _health_report
        html = self.env['ir.actions.report']._render_qweb_html(
            'bxi_api_support.action_report_health_report', self.student.ids,
            data={'report': _health_report(self.student.sudo())})[0].decode()
        self.assertIn('Penicillin', html)
        self.assertIn('165', html)
        self.assertNotIn('private remark', html)


@tagged('post_install', '-at_install')
class TestStudentReportCardApi(ScreensCase):
    URL = '/api/v1/student/report-card'
    MEETINGS = '/api/v1/student/meeting-requests'

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # A year of its own, whatever years the database has.
        cls.env['op.academic.year'].search([]).write({'start_date': '1990-01-01', 'end_date': '1990-12-31'})
        cls.year = cls.env['op.academic.year'].create({
            'name': 'SC Year', 'start_date': cls.today - timedelta(days=200),
            'end_date': cls.today + timedelta(days=100)})
        cls.grades = cls.env['op.grade.configuration'].create([
            {'min_per': 90, 'max_per': 100, 'result': 'A+', 'grade_point': 4.0},
            {'min_per': 80, 'max_per': 89, 'result': 'A', 'grade_point': 3.7},
            {'min_per': 0, 'max_per': 79, 'result': 'B', 'grade_point': 3.0}])
        cls.maths, cls.hindi = cls.env['op.subject'].create([
            {'name': 'SC Maths', 'code': 'SCMATH', 'type': 'theory', 'subject_type': 'compulsory'},
            {'name': 'SC Hindi', 'code': 'SCHIN', 'type': 'theory', 'subject_type': 'compulsory'}])
        cls.exam_type = cls.env['op.exam.type'].create({'name': 'SC Unit', 'code': 'SCUT'})
        cls.first = cls._results('SC Unit 1', 100, {cls.maths: 90, cls.hindi: 70})
        cls.second = cls._results('SC Unit 2', 50, {cls.maths: 45}, days=50)
        cls._results('SC Secret', 50, {cls.maths: 1}, days=20, publish=False)

    @classmethod
    def _results(cls, name, total, marks, days=100, publish=True, students=None):
        start = cls.today - timedelta(days=days)
        session = cls.env['op.exam.session'].create({
            'name': name, 'course_id': cls.course.id, 'batch_id': cls.section.id, 'exam_code': name[-14:],
            'start_date': start, 'end_date': start, 'exam_type': cls.exam_type.id, 'evaluation_type': 'grade',
            'state': 'done'})
        template = cls.env['op.result.template'].create({
            'name': name, 'exam_session_id': session.id, 'grade_ids': [(6, 0, cls.grades.ids)]})
        register = cls.env['op.marksheet.register'].create({
            'name': name, 'exam_session_id': session.id, 'result_template_id': template.id,
            'state': 'validated' if publish else 'draft'})
        when = fields.Datetime.to_datetime(start)
        exams = {subject: cls.env['op.exam'].create({
            'name': '%s %s' % (name, subject.name), 'session_id': session.id, 'subject_id': subject.id,
            'exam_code': '%s%s' % (name[-8:], subject.code), 'total_marks': total, 'min_marks': total // 3,
            'start_time': when, 'end_time': when + timedelta(hours=2)}) for subject in marks}
        for student in students or cls.student:
            line = cls.env['op.marksheet.line'].create({'student_id': student.id, 'marksheet_reg_id': register.id})
            for subject, value in marks.items():
                cls.env['op.result.line'].create({
                    'marksheet_line_id': line.id, 'exam_id': exams[subject].id, 'student_id': student.id,
                    'marks': value})
        return register

    def test_grades_use_the_percentage(self):
        grades = {line.exam_id.subject_id.name: line.grade for line in self.first.marksheet_line.result_line}
        self.assertEqual(grades, {'SC Maths': 'A+', 'SC Hindi': 'B'})
        self.assertEqual(self.second.marksheet_line.result_line.grade, 'A+', '45 of 50 is 90 %.')
        self.assertEqual(self.first.marksheet_line.grade, 'A')
        self.assertEqual([self.grades._for_percentage(p).result for p in (89.5, 79.9, 100, 104, 0)],
                         ['A', 'B', 'A+', 'A+', 'B'])
        self.assertFalse(self.grades[:2]._for_percentage(50))

    def test_report_card(self):
        data = self._data(self._get(self.URL))
        self.assertEqual(data['academic_year']['id'], self.year.id)
        # Maths 135/150 = 90, Hindi 70: the draft register is left out.
        self.assertEqual(data['summary'], {
            'overall_gpa': 3.5, 'overall_grade': 'A', 'average_score': 80.0, 'average_label': 'Very Good',
            'exams_completed': 2, 'exams_total': 3})
        hindi, maths = data['subjects']
        self.assertEqual((maths['percentage'], maths['grade'], maths['gpa']), (90.0, 'A+', 4.0))
        self.assertEqual([t['percentage'] for t in maths['tests']], [90.0, 90.0])
        self.assertEqual([s['label'] for s in data['trend']['labels']], ['SC Unit 1', 'SC Unit 2'])
        self.assertEqual(data['trend']['series'][0]['values'], [70.0, None])
        self.assertEqual(data['exam_breakdown'][0]['percentage'], 80.0)
        summary = data['grade_summary']
        self.assertEqual((summary['total_subjects'], summary['cumulative_gpa']), (2, 3.5))
        self.assertIsNone(summary['class_percentile'])
        self.assertIsNone(summary['class_size'])
        self.assertEqual([a['key'] for a in data['achievements']], ['honor_roll'])
        self.assertFalse(data['can_request_meeting'])
        self.assertTrue(self._data(self._get(self.URL, 'sc_parent'))['can_request_meeting'])

    def test_no_grade_points_no_gpa(self):
        # One grade without points is enough: it would count as a fail.
        self.grades[1].grade_point = 0
        data = self._data(self._get(self.URL))
        self.assertIsNone(data['summary']['overall_gpa'])
        self.assertIsNone(data['grade_summary']['cumulative_gpa'])
        self.assertEqual(data['achievements'], [])

    def test_absent_is_marked(self):
        exam = self.first.marksheet_line.result_line.exam_id.filtered(lambda e: e.subject_id == self.hindi)
        self.env['op.exam.attendees'].create({'student_id': self.student.id, 'exam_id': exam.id, 'status': 'absent'})
        hindi = self._data(self._get(self.URL))['subjects'][0]
        self.assertTrue(hindi['tests'][0]['absent'])

    def test_percentile_needs_a_class(self):
        mates = self.env['op.student']
        for index in range(9):
            mate = self._create_student('SC-M%s' % index, first_name='Mate%s' % index)
            self._enroll(mate, self.course, self.section)
            mates |= mate
        self._results('SC Mates', 100, {self.maths: 60}, days=80, students=mates[:8])
        with patch.object(report_card, 'MIN_CLASS_FOR_PERCENTILE', 10):
            self.assertIsNone(self._data(self._get(self.URL))['grade_summary']['class_percentile'])
            self._results('SC Mate9', 100, {self.maths: 95}, days=85, students=mates[8:])
            data = self._data(self._get(self.URL))
        self.assertEqual(data['grade_summary']['class_size'], 10)
        self.assertEqual(data['grade_summary']['class_percentile'], 89)
        # Hindi: nobody else took it, so there is no top.
        self.assertNotIn('top_performer', [a['key'] for a in data['achievements']])

    def test_year_and_access(self):
        old = self.env['op.academic.year'].create({
            'name': 'SC Old', 'start_date': '2001-01-01', 'end_date': '2001-12-31'})
        data = self._data(self._get(self.URL + '?academic_year_id=%s' % old.id))
        self.assertEqual((data['subjects'], data['summary']['average_score']), ([], None))
        self._error(self._get(self.URL + '?academic_year_id=999999'), 400, 'invalid_academic_year_id')
        url = self.URL + '?student_id=%s' % self.student.id
        for login in ('sc_parent', 'sc_teacher', 'sc_office'):
            self._data(self._get(url, login))
        for login in ('sc_other', 'sc_stranger'):
            self._error(self._get(url, login), 403, 'forbidden')
            self._error(self._get(self.URL + '/pdf?student_id=%s' % self.student.id, login), 403, 'forbidden')

    def test_pdf(self):
        resp = self._get(self.URL + '/pdf')
        self.assertEqual((resp.status_code, resp.headers['Content-Type']), (200, 'application/pdf'), resp.text[:300])
        self._error(self._get(self.URL + '/pdf', 'sc_other'), 404, 'no_results')
        html = self.env['ir.actions.report']._render_qweb_html(
            'bxi_api_support.action_report_report_card', self.student.ids,
            data={'card': self.student._bxi_report_card(self.year), 'year_name': 'SC Year',
                  'header': {'name': 'Riya', 'class': None, 'section': None}})[0].decode()
        self.assertIn('SC Maths', html)
        self.assertIn('Very Good', html)

    # -- remarks --------------------------------------------------------------------

    def _remark(self, login='sc_teacher', **body):
        return self._post(self.URL + '/remarks', dict({'student_id': self.student.id, 'remark': 'Very good.'}, **body),
                          login)

    def test_remarks(self):
        remark = self._data(self._remark(), 201)
        again = self._data(self._remark(remark='Even better.'), 201)
        self.assertEqual(again['id'], remark['id'])
        self._data(self._remark(subject_id=self.maths.id), 201)
        rows = self._data(self._get(self.URL))['remarks']
        self.assertEqual(sorted(r['remark'] for r in rows), ['Even better.', 'Very good.'])
        self.assertTrue(self._data(self._remark(remark=' '))['deleted'])
        self._error(self._remark(remark=''), 400, 'missing_remark')
        self._error(self._remark(remark='x' * 1001), 400, 'remark_too_long')
        self._error(self._remark(remark=5), 400, 'invalid_remark')
        for login in ('sc_student', 'sc_parent', 'sc_office', 'sc_stranger'):
            self._error(self._remark(login), 403, 'forbidden')

    def test_subject_teacher_writes_only_their_subject(self):
        self.stranger.write({'assigned_course_ids': [(4, self.course.id)], 'assigned_batch_ids': [(4, self.section.id)],
                             'faculty_subject_ids': [(4, self.hindi.id)]})
        self._data(self._remark('sc_stranger', subject_id=self.hindi.id), 201)
        self._error(self._remark('sc_stranger', subject_id=self.maths.id), 403, 'forbidden')

    def test_remarks_in_odoo(self):
        remark = self.env['bxi.student.remark'].create({
            'student_id': self.student.id, 'faculty_id': self.teacher.id, 'remark': 'Hi',
            'academic_year_id': self.year.id})
        self.assertEqual(remark.with_user(self.teacher_user).remark, 'Hi')
        with self.assertRaises(AccessError):
            remark.with_user(self.stranger_user).write({'remark': 'x'})

    # -- meeting requests -------------------------------------------------------------

    def _ask(self, login='sc_parent', **body):
        return self._post(self.MEETINGS, dict({'student_id': self.student.id}, **body), login)

    def test_meeting_request(self):
        data = self._data(self._get(self.MEETINGS, 'sc_parent'))
        self.assertEqual([t['id'] for t in data['teachers']], [self.teacher.id])
        self.assertTrue(data['can_request'])
        day = fields.Date.to_string(self.today + timedelta(days=3))
        asked = self._data(self._ask(reason='Maths', preferred_date=day, preferred_time='morning'), 201)
        self.assertEqual((asked['teacher']['id'], asked['status']['key']), (self.teacher.id, 'pending'))
        self.assertEqual(len(self._told(self.teacher_user, 'meeting')), 1)
        self._error(self._ask(), 409, 'already_requested')
        meeting = self.env['bxi.ptm.request'].browse(asked['id'])
        with self.assertRaises(UserError):
            meeting.action_confirm()
        meeting = meeting.with_user(self.teacher_user)
        meeting.write({'meeting_datetime': fields.Datetime.now() + timedelta(days=3), 'venue': 'Room 4'})
        meeting.action_confirm()
        told = self._told(self.parent_user, 'meeting')
        self.assertEqual((told.title, 'Room 4' in told.body), ('Meeting confirmed', True))
        row = self._data(self._get(self.MEETINGS))['requests'][0]
        self.assertEqual((row['status']['key'], row['venue']), ('confirmed', 'Room 4'))
        # Settled: a new one may be asked, and declined.
        again = self.env['bxi.ptm.request'].browse(self._data(self._ask(), 201)['id'])
        again.action_decline()
        with self.assertRaises(UserError):
            again.action_confirm()

    def test_meeting_request_refusals(self):
        self._error(self._ask('sc_student'), 403, 'parents_only')
        for login in ('sc_other', 'sc_teacher'):
            self._error(self._ask(login), 403, 'forbidden')
        self._error(self._ask(teacher_id=self.stranger.id), 400, 'invalid_teacher_id')
        self._error(self._ask(teacher_id=999999), 400, 'invalid_teacher_id')
        self._error(self._ask(subject_id=self.maths.id), 400, 'invalid_subject_id')
        self._error(self._ask(preferred_date='2001-01-01'), 400, 'invalid_preferred_date')
        self._error(self._ask(preferred_time='midnight'), 400, 'invalid_preferred_time')
        self._error(self._ask(reason=['x']), 400, 'invalid_reason')
        self.section.class_teacher_id = False
        self._error(self._ask(), 400, 'missing_teacher_id')


@tagged('post_install', '-at_install')
class TestStudentDocumentsApi(ScreensCase):
    URL = '/api/v1/student/documents'

    def _upload(self, content, name='file.pdf', login='sc_parent', **body):
        return self._post(self.URL, dict({
            'attachments': [{'name': name, 'data': base64.b64encode(content).decode()}]}, **body), login)

    def _doc(self, content=None, **kwargs):
        content = content or make_pdf('Official Transcript', 'Riya Mehta', 'Born 05/03/2012')
        return self._data(self._upload(content, **kwargs), 201)['documents'][0]

    def _url(self, doc, action=''):
        return '%s/%s%s' % (self.URL, doc['id'], action)

    def _record(self, doc):
        return self.env['bxi.student.document'].browse(doc['id'])

    def test_readable_pdf(self):
        doc = self._doc(name='scan1.pdf')
        self.assertEqual((doc['status']['key'], doc['doc_type']['key'], doc['format'], doc['pages']),
                         ('processing', 'transcript', 'PDF', 1))
        detail = self._data(self._get(self._url(doc)))
        self.assertEqual(detail['found_in_document'], {'text_readable': True, 'name': True, 'birth_date': True})
        self.assertEqual({c['code']: c['result']['key'] for c in detail['checks']},
                         {'format': 'pass', 'name': 'pass', 'birth_date': 'pass'})
        self.assertEqual([s['status'] for s in detail['process']], ['done', 'done', 'done', 'done', 'current'])
        self.assertFalse(detail['can_share'])
        self.assertIsNone(detail['certificate_url'])
        self.assertEqual(detail['student_information']['name'], self.student.name)
        data = self._data(self._get(self.URL))
        self.assertEqual(data['summary'], {'total': 1, 'processing': 1, 'needs_review': 0, 'verified': 0,
                                           'rejected': 0})
        self.assertEqual(self._data(self._get(self.URL + '?status=verified'))['documents'], [])
        self._error(self._get(self.URL + '?status=x'), 400, 'invalid_status')

    def test_files_that_need_a_look(self):
        for content, name, code in (
                (make_pdf('Transcript of somebody else'), 'a.pdf', 'name'),
                (b'%PDF-1.4 broken', 'b.pdf', 'format'),
                (make_png(blur=8), 'c.png', 'quality'),
                (make_png(size=(300, 300)), 'd.png', 'quality')):
            doc = self._doc(content, name=name)
            self.assertEqual(doc['status']['key'], 'needs_review', name)
            checks = self._data(self._get(self._url(doc)))['checks']
            self.assertEqual([c['code'] for c in checks if c['result']['key'] == 'warn'], [code], name)

    def test_clear_photo(self):
        doc = self._doc(make_png(), name='Aadhaar_card.png')
        self.assertEqual((doc['status']['key'], doc['doc_type']['key']), ('processing', 'id_proof'))
        self.assertEqual(doc['process'][3]['status'], 'skipped')

    def test_upload_refusals(self):
        self._doc()
        self._error(self._upload(make_pdf('Official Transcript', 'Riya Mehta', 'Born 05/03/2012')), 409,
                    'duplicate_document')
        self._error(self._upload(b'MZ\x90\x00 program', name='x.pdf'), 400, 'invalid_file_type')
        self._error(self._upload(b'<svg xmlns="http://www.w3.org/2000/svg"><script/></svg>', name='x.png'), 400,
                    'invalid_file_type')
        self._error(self._upload(make_png(), doc_type='x'), 400, 'invalid_doc_type')
        self._error(self._post(self.URL, login='sc_parent'), 400, 'missing_files')
        data = base64.b64encode(make_png()).decode()
        self._error(self._post(self.URL, {'attachments': [{'name': 'a', 'data': data}] * 6}), 400, 'too_many_files')
        # All or nothing: the second is the first again.
        self._error(self._post(self.URL, {'attachments': [{'name': 'a', 'data': data}] * 2}), 409,
                    'duplicate_document')
        self.assertEqual(self._data(self._get(self.URL))['summary']['total'], 1)

    def test_same_file_of_another_student_is_for_the_office_only(self):
        self._doc()
        resp = self._upload(make_pdf('Official Transcript', 'Riya Mehta', 'Born 05/03/2012'), login='sc_other')
        doc = self._data(resp, 201)['documents'][0]
        self.assertEqual(doc['status']['key'], 'needs_review')
        self.assertTrue(self._record(doc).shared_with_other)
        text = self._get(self._url(doc), 'sc_other').text
        self.assertNotIn('shared_with_other', text)
        self.assertNotIn('another student', text.lower())

    def test_access(self):
        doc = self._doc()
        url = self.URL + '?student_id=%s' % self.student.id
        for login in ('sc_student', 'sc_parent', 'sc_office'):
            self._data(self._get(url, login))
            self._data(self._get(self._url(doc), login))
        for login in ('sc_other', 'sc_teacher', 'sc_nurse'):
            self._error(self._get(url, login), 403, 'forbidden')
            self._error(self._get(self._url(doc), login), 404, 'not_found')
            self._error(self._post(self._url(doc, '/delete'), login=login), 404, 'not_found')
        for action in ('/delete', '/replace', '/share', '/report-issue'):
            self._error(self._post(self._url(doc, action), login='sc_office'), 403, 'forbidden')
        self._error(self._upload(make_png(), login='sc_office', student_id=self.student.id), 403, 'forbidden')
        with self.assertRaises(AccessError):
            self._record(doc).with_user(self.teacher_user).read(['name'])

    def test_office_review(self):
        doc = self._doc()
        record = self._record(doc).with_user(self.office_user)
        with self.assertRaises(UserError):
            record.action_ask_better()
        record.review_note = 'Too dark, please scan it again.'
        record.action_ask_better()
        self.assertEqual(self._data(self._get(self._url(doc)))['message'], 'Too dark, please scan it again.')
        self.assertEqual(self._told(self.parent_user, 'document').title, 'A better copy is needed')
        replaced = self._data(self._post(self._url(doc, '/replace'), {'attachments': [
            {'name': 'better.pdf', 'data': base64.b64encode(make_pdf('Riya Mehta')).decode()}]}))
        self.assertEqual((replaced['status']['key'], replaced['name']), ('processing', 'better.pdf'))
        self.assertFalse(record.review_note)
        self._error(self._post(self._url(doc, '/replace'), {'attachments': [
            {'name': 'better.pdf', 'data': base64.b64encode(make_pdf('Riya Mehta')).decode()}]}), 409,
            'duplicate_document')
        record.action_verify()
        detail = self._data(self._get(self._url(doc)))
        self.assertEqual((detail['status']['key'], detail['can_replace'], detail['can_share']),
                         ('verified', False, True))
        self._error(self._post(self._url(doc, '/replace')), 400, 'already_verified')
        self._error(self._post(self._url(doc, '/delete')), 400, 'already_verified')
        with self.assertRaises(UserError):
            record.write({'file': base64.b64encode(make_pdf('x'))})

    def test_delete(self):
        doc = self._doc()
        self._data(self._post(self._url(doc, '/delete')))
        self._error(self._get(self._url(doc)), 404, 'not_found')
        self.assertEqual(self._doc()['status']['key'], 'processing', 'It can be sent again.')

    def test_file_link(self):
        doc = self._doc()
        resp = self.url_open(doc['view_url'])
        self.assertEqual((resp.status_code, resp.content[:5]), (200, b'%PDF-'))
        self._error(self.url_open(self._url(doc, '/file') + '?token=x'), 403, 'invalid_link')
        other = self._doc(make_png(), name='o.png')
        moved = doc['view_url'].replace('/%s/file' % doc['id'], '/%s/file' % other['id'])
        self._error(self.url_open(moved), 403, 'invalid_link')
        with patch.object(file_links.time, 'time', return_value=file_links.time.time() + 2 * 3600):
            self._error(self.url_open(doc['view_url']), 403, 'link_expired')
        self.parent.student_ids = [(6, 0, self.other.ids)]
        self._error(self.url_open(doc['view_url']), 404, 'not_found')

    def test_share(self):
        doc = self._doc()
        self._error(self._post(self._url(doc, '/share')), 400, 'not_verified')
        self._record(doc).action_verify()
        self._error(self._post(self._url(doc, '/share'), {'days': 31}), 400, 'invalid_days')
        link = self._data(self._post(self._url(doc, '/share'), {'days': 2}), 201)
        token = link['url'].rsplit('/', 1)[1]
        self.assertNotIn(token, self._record(doc).share_ids.mapped('token_hash'))
        resp = self.url_open(self.URL + '/shared/' + token)
        self.assertEqual((resp.status_code, resp.content[:5], resp.headers['X-Robots-Tag']),
                         (200, b'%PDF-', 'noindex'))
        self._error(self.url_open(self.URL + '/shared/nope'), 404, 'not_found')
        self._record(doc).share_ids.expires_at = fields.Datetime.now() - timedelta(minutes=1)
        self._error(self.url_open(self.URL + '/shared/' + token), 404, 'not_found')
        self._record(doc).share_ids.expires_at = fields.Datetime.now() + timedelta(days=1)
        self._record(doc).action_reopen()
        self._error(self.url_open(self.URL + '/shared/' + token), 404, 'not_found')
        self._record(doc).action_verify()
        self.assertEqual(self._data(self._post(self._url(doc, '/share'), {'revoke': True})), {'revoked': 1})
        self._error(self.url_open(self.URL + '/shared/' + token), 404, 'not_found')

    def test_certificate(self):
        doc = self._doc()
        self._error(self._get(self._url(doc, '/certificate')), 404, 'not_verified')
        self._record(doc).action_verify()
        resp = self._get(self._url(doc, '/certificate'))
        self.assertEqual((resp.status_code, resp.headers['Content-Type']), (200, 'application/pdf'), resp.text[:300])

    def test_report_issue(self):
        doc = self._doc()
        self._error(self._post(self._url(doc, '/report-issue')), 400, 'missing_message')
        data = self._data(self._post(self._url(doc, '/report-issue'), {'message': 'Wrong <b>name</b>'}, 'sc_parent'), 201)
        ticket = self.env['helpdesk.ticket'].browse(data['ticket']['id'])
        self.assertEqual(ticket.partner_id, self.parent_user.partner_id)
        self.assertIn('&lt;b&gt;', ticket.description)


@tagged('post_install', '-at_install')
class TestAdminDocumentQueueApi(ScreensCase):
    URL = '/api/v1/admin/student-documents'

    def _doc(self):
        content = make_pdf('Official Transcript', 'Riya Mehta', 'Born 05/03/2012')
        resp = self._post('/api/v1/student/documents', {
            'attachments': [{'name': 'transcript.pdf', 'data': base64.b64encode(content).decode()}]}, 'sc_parent')
        return self.env['bxi.student.document'].browse(self._data(resp, 201)['documents'][0]['id'])

    def test_queue_and_decisions(self):
        document = self._doc()
        for login in ('sc_teacher', 'sc_parent', 'sc_nurse'):
            self._error(self._get(self.URL, login), 403, 'forbidden')
        data = self._data(self._get(self.URL, 'sc_office'))
        self.assertEqual([d['id'] for d in data['documents']], document.ids)
        row = data['documents'][0]
        self.assertEqual((row['student']['id'], row['class']['id'], row['status']['key']),
                         (self.student.id, self.course.id, 'processing'))
        self.assertTrue(row['actions']['can_verify'])
        self.assertEqual(data['summary']['waiting'], 1)
        self.assertEqual(self._data(self._get(self.URL + '?class_id=%s&search=Riya' % self.course.id,
                                              'sc_office'))['documents'][0]['id'], document.id)
        self.assertEqual(self._data(self._get(self.URL + '?state=verified', 'sc_office'))['documents'], [])
        self._error(self._get(self.URL + '?state=lost', 'sc_office'), 400, 'invalid_state')
        detail = self._data(self._get('%s/%s' % (self.URL, document.id), 'sc_office'))
        self.assertTrue(detail['view_url'])
        self.assertEqual(detail['student']['id'], self.student.id)
        self._error(self._get('%s/999999' % self.URL, 'sc_office'), 404, 'not_found')

        url = '%s/%s/' % (self.URL, document.id)
        self._error(self._post(url + 'ask-better', {}, 'sc_office'), 400, 'note_required')
        data = self._data(self._post(url + 'ask-better', {'note': 'The scan is blurry.'}, 'sc_office'))
        self.assertEqual((data['status']['key'], data['review_note']), ('needs_review', 'The scan is blurry.'))
        self.assertTrue(self._told(self.parent_user, 'document'))
        again = self._data(self._post(url + 'ask-better', {'note': 'Still blurry.'}, 'sc_office'))
        self.assertEqual(again['review_note'], 'Still blurry.', 'Asking again updates the note.')
        data = self._data(self._post(url + 'verify', {}, 'sc_office'))
        self.assertEqual((data['status']['key'], document.reviewed_by), ('verified', self.office_user))
        self._error(self._post(url + 'verify', {}, 'sc_office'), 400, 'invalid_state')
        self._error(self._post(url + 'reject', {}, 'sc_office'), 400, 'note_required')
        self.assertEqual(self._data(self._post(url + 'reopen', {}, 'sc_office'))['status']['key'], 'processing')
        data = self._data(self._post(url + 'reject', {'note': 'Not a transcript.'}, 'sc_office'))
        self.assertEqual(data['status']['key'], 'rejected')
        self._error(self._post(url + 'verify', {}, 'sc_teacher'), 403, 'forbidden')


@tagged('post_install', '-at_install')
class TestHealthProfileApi(ScreensCase):

    def _url(self, action=''):
        return '/api/v1/health/students/%s%s' % (self.student.id, action)

    def test_read_and_update_profile(self):
        self._error(self._get(self._url(), 'sc_teacher'), 403, 'forbidden')
        self._error(self._get(self._url(), 'sc_parent'), 403, 'forbidden')
        data = self._data(self._get(self._url(), 'sc_nurse'))
        self.assertEqual((data['allergies'], data['medications'], data['medical_alert']), ([], [], False))
        data = self._data(self._post(self._url('/update'), {
            'blood_group': 'B+', 'chronic_conditions': 'Asthma',
            'allergies': [{'name': 'Peanuts', 'severity': 'severe', 'note': 'EpiPen in bag'}, {'name': 'Dust'}],
            'medications': [{'name': 'Inhaler', 'dosage': '2 puffs', 'start_date': str(self.today)}],
        }, 'sc_nurse'))
        self.assertEqual(data['blood_group'], 'B+')
        self.assertEqual([(a['name'], a['severity']) for a in data['allergies']], [('Peanuts', 'severe'),
                                                                                  ('Dust', 'mild')])
        self.assertTrue(data['medications'][0]['current'])
        self.assertTrue(data['medical_alert'])
        self.assertTrue(self.student.is_allergy)
        peanuts = data['allergies'][0]['id']

        # The whole list: kept by id, added without, dropped when left out.
        data = self._data(self._post(self._url('/update'), {
            'allergies': [{'id': peanuts, 'name': 'Peanuts', 'severity': 'moderate'}, {'name': 'Pollen'}]},
            'sc_nurse'))
        self.assertEqual([(a['id'] == peanuts, a['name'], a['severity']) for a in data['allergies']],
                         [(True, 'Peanuts', 'moderate'), (False, 'Pollen', 'mild')])
        for body, code in (({'blood_group': 'Z'}, 'invalid_blood_group'),
                           ({'allergies': [{'name': ''}]}, 'invalid_allergies'),
                           ({'allergies': [{'name': 'x', 'severity': 'deadly'}]}, 'invalid_severity'),
                           ({'allergies': [{'id': 999999, 'name': 'x'}]}, 'invalid_id'),
                           ({'medications': [{'name': 'x', 'start_date': 'later'}]}, 'invalid_start_date'),
                           ({'disabilities': 5}, 'invalid_disabilities'), ({}, 'nothing_to_update')):
            self._error(self._post(self._url('/update'), body, 'sc_nurse'), 400, code)
        self._error(self._post(self._url('/update'), {'medications': [
            {'name': 'x', 'start_date': str(self.today), 'end_date': str(self.today - timedelta(days=1))}]},
            'sc_nurse'), 400, 'validation_error')
        self._error(self._post(self._url('/update'), {'blood_group': 'A+'}, 'sc_teacher'), 403, 'forbidden')
        self._error(self._get('/api/v1/health/students/999999', 'sc_nurse'), 404, 'not_found')

        # The pick list.
        rows = self._data(self._get('/api/v1/health/students?medical_alert=1&class_id=%s' % self.course.id,
                                    'sc_nurse'))['students']
        self.assertEqual([r['id'] for r in rows], self.student.ids)
        self.assertEqual(rows[0]['allergies'], 2)
        rows = self._data(self._get('/api/v1/health/students?search=SC-002', 'sc_nurse'))['students']
        self.assertEqual([r['id'] for r in rows], self.other.ids)
