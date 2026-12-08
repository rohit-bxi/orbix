# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""The website's admission form and the office's side of it."""
import base64
import io
from datetime import timedelta
from unittest.mock import patch

from PIL import Image

from odoo import fields
from odoo.tests import tagged

from odoo.addons.bxi_api.controllers import auth as auth_module
from odoo.addons.bxi_identity_verification.models.aadhaar import verhoeff_check_digit
from odoo.addons.mail.tests.common import mail_new_test_user

from ..controllers.onboarding import MAX_FILE_BYTES
from .common import ApiSupportHttpCase

PDF = b'%PDF-1.4\n%test file\n%%EOF'
APPLY = '/api/v1/onboarding/apply'


def _aadhaar(first11):
    return first11 + verhoeff_check_digit(first11)


def _png():
    buffer = io.BytesIO()
    Image.new('RGB', (4, 4), 'red').save(buffer, 'PNG')
    return buffer.getvalue()


@tagged('post_install', '-at_install')
class TestOnboardingFormApi(ApiSupportHttpCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        mail_new_test_user(cls.env, login='ob_form_admin', password='AdminPass1!',
                           groups='base.group_user,openeducat_core.group_op_back_office_admin')
        mail_new_test_user(cls.env, login='ob_form_teacher', password='TeacherPass1!',
                           groups='base.group_user,openeducat_core.group_op_faculty')
        cls.course = cls.env['op.course'].create({'name': 'Form Class 6', 'code': 'OBF6'})
        cls.nursery = cls.env['op.course'].create(
            {'name': 'Form Nursery', 'code': 'OBFN', 'bxi_previous_docs_optional': True})
        cls.batch = cls.env['op.batch'].create({
            'name': 'Form 6 A', 'code': 'OBF6A', 'course_id': cls.course.id,
            'start_date': '2026-04-01', 'end_date': '2027-03-31'})
        cls.india = cls.env.ref('base.in')
        cls.delhi = cls.env['res.country.state'].search([('country_id', '=', cls.india.id)], limit=1)
        cls.usa_state = cls.env['res.country.state'].search([('country_id', '=', cls.env.ref('base.us').id)], limit=1)
        cls.stateless = cls.env['res.country'].create({'name': 'Stateless Land', 'code': 'Q9'})
        # These tests follow the office's review; the auto_admit tests
        # switch automatic admission back on.
        cls.env.company.bxi_onboarding_auto_admit = False

    def _fields(self, **overrides):
        values = {
            'first_name': 'Aarav', 'last_name': 'Formtest', 'gender': 'm', 'birth_date': '05/06/2015',
            'email': 'aarav@example.com', 'phone': '+91 98000 11111', 'blood_group': 'O+',
            'class_id': self.course.id, 'street': '1 MG Road', 'street2': 'Near Park', 'city': 'Delhi',
            'zip': '110001', 'state_id': self.delhi.id, 'country_id': self.india.id,
            'father_name': 'Raj Formtest', 'father_occupation': 'Engineer', 'father_phone': '9800022222',
            'father_email': 'Raj@Example.com',
            'mother_name': 'Rani Formtest', 'mother_occupation': 'Teacher', 'mother_phone': '9800033333',
            'mother_email': 'rani@example.com',
        }
        values.update(overrides)
        return {key: value for key, value in values.items() if value is not None}

    def _files(self, without=(), **extra):
        files = [('image', ('me.png', _png(), 'image/png'))]
        files += [(key, (key + '.pdf', PDF, 'application/pdf'))
                  for key in ('aadhaar_card', 'birth_certificate', 'marksheet', 'transfer_certificate')]
        return [f for f in files if f[0] not in without] + [(key, value) for key, value in extra.items()]

    def _post(self, values=None, files=None):
        # The test's own opener: no login, as a visitor of the website.
        return self.opener.post(self.base_url() + APPLY, data=values or self._fields(),
                                files=self._files() if files is None else files, timeout=60)

    def _json(self, url, payload, headers=None):
        return self.url_open(url, json=payload, headers=headers, method='POST')

    def _application(self, resp):
        self.assertEqual(resp.status_code, 201, resp.text)
        return self.env['bxi.student.onboarding'].search(
            [('admission_number', '=', resp.json()['data']['admission_number'])])

    def _assert_error(self, resp, status, code):
        self.assertEqual((resp.status_code, resp.json().get('error', {}).get('code')), (status, code), resp.text)

    def _admin(self):
        return self._headers('ob_form_admin', 'AdminPass1!')

    # -- the public form ----------------------------------------------------------

    def test_apply_saves_everything(self):
        resp = self._post()
        record = self._application(resp)
        self.assertEqual(set(resp.json()['data']), {'admission_number', 'state', 'admitted'},
                         'Nothing else is returned.')
        self.assertFalse(resp.json()['data']['admitted'])
        self.assertEqual((record.source, record.state, record.full_name), ('website', 'basic_info', 'Aarav Formtest'))
        self.assertEqual(str(record.birth_date), '2015-06-05')
        self.assertEqual((record.course_id, record.state_id, record.country_id),
                         (self.course, self.delhi, self.india))
        self.assertEqual((record.father_occupation, record.father_email, record.mother_phone),
                         ('Engineer', 'raj@example.com', '9800033333'))
        self.assertTrue(record.image_1920)
        for field in ('aadhaar_card_ids', 'birth_certificate_ids', 'previous_marksheet_ids',
                      'transfer_certificate_ids'):
            attachment = record[field]
            self.assertEqual((len(attachment), attachment.raw, attachment.mimetype), (1, PDF, 'application/pdf'))
            self.assertEqual((attachment.res_model, attachment.res_id, attachment.public),
                             ('bxi.student.onboarding', record.id, False))
            # A visitor cannot open it.
            self.assertEqual(self.url_open('/web/content/%s' % attachment.id).status_code, 404)

    def test_apply_with_json(self):
        data = base64.b64encode(PDF).decode()
        documents = {key: data for key in ('aadhaar_card', 'birth_certificate', 'marksheet')}
        documents['transfer_certificate'] = [{'filename': 'front', 'data': data}, {'filename': '../b.pdf', 'data': data}]
        record = self._application(self._json(APPLY, self._fields(
            image='data:image/png;base64,' + base64.b64encode(_png()).decode(), documents=documents)))
        self.assertTrue(record.image_1920)
        self.assertEqual(sorted(record.transfer_certificate_ids.mapped('name')), ['b.pdf', 'front.pdf'])

    def test_every_starred_field_is_required(self):
        for key in ('first_name', 'last_name', 'gender', 'birth_date', 'class_id', 'street', 'city', 'zip', 'state_id',
                    'country_id'):
            self._assert_error(self._post(self._fields(**{key: None})), 400, 'missing_' + key)
            self._assert_error(self._post(self._fields(**{key: '  '})), 400, 'missing_' + key)
        for key in ('aadhaar_card', 'birth_certificate', 'marksheet', 'transfer_certificate'):
            self._assert_error(self._post(files=self._files(without=(key,))), 400, 'missing_' + key)
        self.assertFalse(self.env['bxi.student.onboarding'].search([('last_name', '=', 'Formtest')]))

    def test_form_without_files(self):
        # Sent as a plain form: the fields are read, the papers are missing.
        self._assert_error(self._post(files=[]), 400, 'missing_aadhaar_card')

    def test_optional_fields(self):
        record = self._application(self._post(
            self._fields(email=None, phone=None, blood_group=None, street2=None), self._files(without=('image',))))
        self.assertFalse(record.email or record.phone or record.blood_group or record.image_1920)

    # -- father, mother, other: at least one --------------------------------------

    def _without(self, *sides):
        keys = {'father': ('father_name', 'father_occupation', 'father_phone', 'father_email'),
                'mother': ('mother_name', 'mother_occupation', 'mother_phone', 'mother_email')}
        return {key: None for side in sides for key in keys[side]}

    def test_apply_needs_one_parent(self):
        self._assert_error(self._post(self._fields(**self._without('father', 'mother'))), 400, 'missing_parent')
        self._assert_error(self._post(self._fields(**dict(self._without('father', 'mother'), father_name='  ',
                                                         mother_email=''))), 400, 'missing_parent')
        self.assertFalse(self.env['bxi.student.onboarding'].search([('last_name', '=', 'Formtest')]))

    def test_apply_with_one_parent(self):
        only_mother = self._application(self._post(self._fields(**self._without('father'))))
        self.assertEqual((only_mother.father_name, only_mother.mother_name), (False, 'Rani Formtest'))
        only_father = self._application(self._post(self._fields(first_name='Kabir', **self._without('mother'))))
        self.assertEqual((only_father.father_name, only_father.mother_name), ('Raj Formtest', False))
        only_other = self._application(self._post(self._fields(
            first_name='Ishaan', **self._without('father', 'mother'), **self._other())))
        self.assertEqual((only_other.father_name, only_other.mother_name, only_other.other_name),
                         (False, False, 'Hari Formtest'))
        # Name and phone are enough.
        bare = self._application(self._post(self._fields(
            first_name='Reyansh', **dict(self._without('father'), mother_occupation=None, mother_email=None))))
        self.assertEqual((bare.mother_name, bare.mother_phone, bare.mother_email), ('Rani Formtest', '9800033333', False))

    def test_parent_given_needs_name_and_phone(self):
        for values, code in (
                ({'father_name': None}, 'missing_father_name'), ({'father_phone': ' '}, 'missing_father_phone'),
                ({'mother_name': ''}, 'missing_mother_name'), ({'mother_phone': None}, 'missing_mother_phone')):
            self._assert_error(self._post(self._fields(**values)), 400, code)
        # Only the occupation of the father: he is given, without a name.
        self._assert_error(self._post(self._fields(**dict(self._without('father'), father_occupation='Engineer'))),
                           400, 'missing_father_name')

    def test_same_child_without_father(self):
        values = self._fields(**self._without('father'))
        self._application(self._post(values))
        self._assert_error(self._post(dict(values, mother_phone='+91 98000 33333')), 409, 'already_applied')
        self._application(self._post(dict(values, mother_phone='9800077777')))

    def test_office_completes_without_section(self):
        record = self._application(self._post(self._fields(first_name='Nosection')))
        headers, url = self._admin(), '/api/v1/onboarding/%s' % record.id
        for _step in range(2):
            resp = self.url_open(url + '/next', headers=headers, method='POST')
            self.assertEqual(resp.status_code, 200, resp.text)
        done = self.url_open(url + '/complete', headers=headers, method='POST')
        self.assertEqual(done.status_code, 200, done.text)
        enrollment = self.env['op.student'].browse(done.json()['data']['student_id']).course_detail_ids
        self.assertEqual((enrollment.course_id, enrollment.batch_id), (self.course, self.env['op.batch']))

    def test_office_completes_without_father(self):
        record = self._application(self._post(self._fields(**self._without('father'))))
        headers, url = self._admin(), '/api/v1/onboarding/%s' % record.id
        self.assertEqual(self.url_open(url + '/next', headers=headers, method='POST').status_code, 200)
        self._json(url + '/update', {'section_id': self.batch.id}, headers)
        self.assertEqual(self.url_open(url + '/next', headers=headers, method='POST').status_code, 200)
        done = self.url_open(url + '/complete', headers=headers, method='POST')
        self.assertEqual(done.status_code, 200, done.text)
        student = self.env['op.student'].browse(done.json()['data']['student_id'])
        self.assertEqual(student.parent_ids.name.mapped('name'), ['Rani Formtest'])

    # -- the person other than father and mother -----------------------------------

    def _other(self, **overrides):
        return dict({'other_name': 'Hari Formtest', 'other_relationship_id': self.uncle.id,
                     'other_occupation': 'Farmer', 'other_phone': '9800044444', 'other_email': 'Hari@Example.com'},
                    **overrides)

    @property
    def uncle(self):
        Relationship = self.env['op.parent.relationship']
        return Relationship.search([('name', '=', 'Form Uncle')]) or Relationship.create({'name': 'Form Uncle'})

    def test_apply_with_other_person(self):
        record = self._application(self._post(self._fields(**self._other())))
        self.assertEqual((record.other_name, record.other_relationship_id, record.other_occupation,
                          record.other_phone, record.other_email),
                         ('Hari Formtest', self.uncle, 'Farmer', '9800044444', 'hari@example.com'))
        row = self.url_open('/api/v1/onboarding/%s' % record.id, headers=self._admin()).json()['data']
        self.assertEqual(row['other'], {
            'name': 'Hari Formtest', 'occupation': 'Farmer', 'phone': '9800044444', 'email': 'hari@example.com',
            'existing_parent': None, 'relationship': {'id': self.uncle.id, 'name': 'Form Uncle'}})
        for q in ('Hari Form', '9800044444'):
            rows = self.url_open('/api/v1/onboarding?q=%s' % q, headers=self._admin()).json()['data']['onboarding']
            self.assertEqual([(r['id'], r['other_name'], r['other_phone']) for r in rows],
                             [(record.id, 'Hari Formtest', '9800044444')])

    def test_apply_other_person_is_optional(self):
        blank = dict.fromkeys(self._other(), '')
        record = self._application(self._post(self._fields(**blank)))
        self.assertFalse(record.other_name or record.other_phone or record.other_relationship_id)

    def test_apply_other_person_wrong_values(self):
        father = self.env['op.parent.relationship'].search([('name', '=ilike', 'father')], limit=1) \
            or self.env['op.parent.relationship'].create({'name': 'Father'})
        for values, code in (
                ({'other_name': None}, 'missing_other_name'), ({'other_phone': ' '}, 'missing_other_phone'),
                ({'other_phone': '12'}, 'invalid_other_phone'), ({'other_email': 'nope'}, 'invalid_other_email'),
                ({'other_name': 'x' * 129}, 'invalid_other_name'),
                ({'other_relationship_id': 99999999}, 'invalid_other_relationship_id'),
                ({'other_relationship_id': 'uncle'}, 'invalid_other_relationship_id'),
                ({'other_relationship_id': father.id}, 'invalid_other_relationship_id')):
            self._assert_error(self._post(self._fields(**self._other(**values))), 400, code)

    def test_form_options_relationships(self):
        uncle = self.uncle
        names = {r['id']: r['name'] for r in self.url_open('/api/v1/onboarding/form-options').json()['data'][
            'relationships']}
        self.assertEqual(names[uncle.id], 'Form Uncle')
        self.assertFalse({'father', 'mother'} & {name.lower() for name in names.values()})

    def test_office_other_person(self):
        resp = self._json('/api/v1/onboarding', dict(self._other(), first_name='Tara'), self._admin())
        self.assertEqual(resp.status_code, 201, resp.text)
        url = '/api/v1/onboarding/%s/update' % resp.json()['data']['id']
        data = self._json(url, {'other_relationship_id': '', 'other_occupation': 'Pilot'}, self._admin()).json()['data']
        self.assertEqual((data['other']['relationship'], data['other']['occupation'], data['other']['name']),
                         (None, 'Pilot', 'Hari Formtest'))

    def test_relationship_of_an_application_is_not_deleted(self):
        self._application(self._post(self._fields(**self._other())))
        resp = self._json('/api/v1/masters/relationships/%s/delete' % self.uncle.id, {}, self._admin())
        self._assert_error(resp, 409, 'relationship_in_use')
        self.assertEqual(resp.json()['error']['application_count'], 1)

    def test_nursery_needs_no_previous_school_papers(self):
        files = self._files(without=('marksheet', 'transfer_certificate'))
        self._assert_error(self._post(files=files), 400, 'missing_marksheet')
        self.assertEqual(self._application(self._post(self._fields(class_id=self.nursery.id), files)).course_id,
                         self.nursery)

    def test_country_without_states(self):
        record = self._application(self._post(self._fields(country_id=self.stateless.id, state_id=None)))
        self.assertFalse(record.state_id)

    def test_wrong_values(self):
        tomorrow = fields.Date.to_string(fields.Date.today() + timedelta(days=2))
        for values, code in (
                ({'gender': 'x'}, 'invalid_gender'), ({'blood_group': 'Z'}, 'invalid_blood_group'),
                ({'birth_date': tomorrow}, 'invalid_birth_date'), ({'birth_date': '31/02/2015'}, 'invalid_birth_date'),
                ({'birth_date': '01/01/0015'}, 'invalid_birth_date'),
                ({'class_id': 99999999}, 'invalid_class_id'), ({'class_id': 'six'}, 'invalid_class_id'),
                ({'country_id': 99999999}, 'invalid_country_id'), ({'state_id': self.usa_state.id}, 'state_not_in_country'),
                ({'email': 'nope'}, 'invalid_email'), ({'father_email': 'a b@c'}, 'invalid_father_email'),
                ({'father_phone': 'call me'}, 'invalid_father_phone'), ({'mother_phone': '123'}, 'invalid_mother_phone'),
                ({'first_name': 'x' * 65}, 'invalid_first_name')):
            self._assert_error(self._post(self._fields(**values)), 400, code)
        self.course.active = False
        self._assert_error(self._post(), 400, 'invalid_class_id')

    def test_wrong_files(self):
        for key, content, status, code in (
                ('aadhaar_card', b'MZ program', 400, 'invalid_file_type'),
                ('aadhaar_card', b'<html><script>alert(1)</script></html>', 400, 'invalid_file_type'),
                ('marksheet', b'', 400, 'invalid_marksheet'),
                ('birth_certificate', PDF + b'0' * MAX_FILE_BYTES, 413, 'file_too_large'),
                ('image', PDF, 400, 'invalid_file_type'),
                ('image', b'<svg xmlns="http://www.w3.org/2000/svg"/>', 400, 'invalid_file_type'),
                ('image', _png()[:30], 400, 'validation_error')):
            resp = self._post(files=self._files(without=(key,), **{key: ('file.pdf', content, 'application/pdf')}))
            self._assert_error(resp, status, code)
        four = self._files() + [('aadhaar_card', ('a.pdf', PDF, 'application/pdf'))] * 3
        self._assert_error(self._post(files=four), 400, 'too_many_files')
        self._assert_error(self._json(APPLY, self._fields(documents={'aadhaar_card': [1]})), 400,
                           'missing_aadhaar_card')
        self._assert_error(self._json(APPLY, self._fields(documents={'other': 'x'})), 400, 'invalid_documents')
        self._assert_error(self._json(APPLY, [1]), 400, 'invalid_body')
        self.assertFalse(self.env['bxi.student.onboarding'].search([('last_name', '=', 'Formtest')]))

    def test_someone_elses_file_cannot_be_claimed(self):
        theirs = self.env['ir.attachment'].create({'name': 'secret.pdf', 'raw': PDF})
        data = base64.b64encode(PDF).decode()
        documents = {key: [data] for key in ('birth_certificate', 'marksheet', 'transfer_certificate')}
        documents['aadhaar_card'] = [data, theirs.id]
        self._assert_error(self._json(APPLY, self._fields(documents=documents)), 400, 'invalid_documents')
        self.assertFalse(self.env['bxi.student.onboarding'].search([('last_name', '=', 'Formtest')]))

    def test_same_child_twice(self):
        record = self._application(self._post())
        self._assert_error(self._post(self._fields(first_name='  aarav ', father_phone='+91 98000-22222')),
                           409, 'already_applied')
        # The other request of a double click, not visible to this one yet.
        Onboarding = type(self.env['bxi.student.onboarding'])
        with patch.object(Onboarding, '_find_application', lambda self, *args: self.browse()), \
                self.assertLogs('odoo.sql_db', 'ERROR'):
            self._assert_error(self._post(), 409, 'already_applied')
        # A twin, and a namesake of other parents, are other children.
        self._application(self._post(self._fields(first_name='Vihaan')))
        self._application(self._post(self._fields(father_phone='9800099999')))
        record.unlink()
        self._application(self._post())

    def test_office_fields_cannot_be_sent(self):
        record = self._application(self._post(self._fields(
            admission_number='HACK-1', state='done', source='office', batch_id=self.batch.id,
            enrollment_status='active', parent_id=1, student_id=1)))
        self.assertNotEqual(record.admission_number, 'HACK-1')
        self.assertEqual((record.state, record.source, record.enrollment_status),
                         ('basic_info', 'website', 'new_admission'))
        self.assertFalse(record.batch_id or record.parent_id or record.student_id)

    def test_apply_is_rate_limited(self):
        auth_module._rate_buckets.clear()
        try:
            with patch.object(auth_module, 'RATE_LIMIT_DURING_TESTS', True):
                for _ in range(5):
                    self.assertEqual(self._json(APPLY, {}).status_code, 400)
                self._assert_error(self._json(APPLY, {}), 429, 'rate_limited')
        finally:
            auth_module._rate_buckets.clear()

    def test_form_options(self):
        data = self.url_open('/api/v1/onboarding/form-options?country_id=%s' % self.india.id).json()['data']
        classes = {row['id']: row for row in data['classes']}
        self.assertTrue(classes[self.course.id]['previous_documents_required'])
        self.assertFalse(classes[self.nursery.id]['previous_documents_required'])
        self.assertIn(self.delhi.id, [state['id'] for state in data['states']])
        self.assertNotIn(self.usa_state.id, [state['id'] for state in data['states']])
        self.assertEqual([g['key'] for g in data['genders']], ['m', 'f', 'o'])
        self.assertEqual(len(data['blood_groups']), 8)
        self.assertIn(self.india.id, [c['id'] for c in data['countries']])
        self.assertEqual(data['files'], {'types': ['pdf', 'jpg', 'png'], 'max_mb': 5, 'max_per_document': 3})
        types = {row['key']: row for row in data['parent_types']}
        self.assertEqual([(row['key'], row['label'], row['required']) for row in data['parent_types']],
                         [('father', 'Father', False), ('mother', 'Mother', False), ('other', 'Other', False)])
        self.assertEqual(data['min_parent_types'], 1)
        self.assertEqual(types['father']['required_fields'], ['father_name', 'father_phone'])
        self.assertEqual(types['mother']['fields'],
                         ['mother_name', 'mother_occupation', 'mother_phone', 'mother_email'])
        self.assertEqual(types['other']['fields'],
                         ['other_name', 'other_relationship_id', 'other_occupation', 'other_phone', 'other_email'])
        self.assertEqual(types['other']['required_fields'], ['other_name', 'other_phone'])
        for row in data['parent_types']:
            if row['relationship']:
                self.assertEqual(row['relationship']['name'].lower(), row['key'])
        self.assertEqual(self.url_open('/api/v1/onboarding/form-options').status_code, 200)
        self._assert_error(self.url_open('/api/v1/onboarding/form-options?country_id=x'), 400, 'invalid_country_id')

    # -- the office -----------------------------------------------------------------

    def test_office_reviews_and_completes(self):
        record = self._application(self._post())
        headers = self._admin()
        url = '/api/v1/onboarding/%s' % record.id
        data = self.url_open(url, headers=headers).json()['data']
        self.assertEqual(data['address']['city'], 'Delhi')
        self.assertEqual(data['father'], {
            'name': 'Raj Formtest', 'occupation': 'Engineer', 'phone': '9800022222', 'email': 'raj@example.com',
            'existing_parent': None})
        self.assertEqual((data['missing_documents'], data['source'], data['class_ref']['id'], data['course']),
                         ([], 'website', self.course.id, self.course.display_name))
        file = data['documents']['aadhaar_card'][0]
        download = self.url_open(file['url'], headers=headers)
        self.assertEqual((download.status_code, download.content), (200, PDF))
        self.assertIn('attachment', download.headers['Content-Disposition'])
        photo = self.url_open(data['photo_url'], headers=headers)
        self.assertEqual((photo.status_code, photo.headers['Content-Type']), (200, 'image/png'))

        self.assertEqual(self.url_open(url + '/next', headers=headers, method='POST').status_code, 200)
        update = self._json(url + '/update', {'section_id': self.batch.id, 'roll_number': 7}, headers)
        self.assertEqual((update.status_code, update.json()['data']['roll_number']), (200, '7'), update.text)
        self.assertEqual(self.url_open(url + '/next', headers=headers, method='POST').status_code, 200)
        done = self.url_open(url + '/complete', headers=headers, method='POST')
        self.assertEqual(done.status_code, 200, done.text)
        student = self.env['op.student'].browse(done.json()['data']['student_id'])
        self.assertEqual((student.first_name, student.last_name, student.gr_no),
                         ('Aarav', 'Formtest', record.admission_number))
        self.assertEqual(sorted(student.parent_ids.relationship_id.mapped('name')), ['Father', 'Mother'])
        self.assertEqual((len(student.bxi_aadhaar_card_ids), len(student.bxi_marksheet_ids)), (1, 1))
        # The files are the student's now.
        self._assert_error(self._json(url + '/update', {'documents': {'aadhaar_card': []}}, headers),
                           409, 'already_completed')

        # A brother or sister: the office is told the parents exist.
        sibling = self._application(self._post(self._fields(first_name='Ira', gender='f')))
        data = self.url_open('/api/v1/onboarding/%s' % sibling.id, headers=headers).json()['data']
        self.assertEqual(data['father']['existing_parent']['name'], 'Raj Formtest')
        self.assertEqual(data['mother']['existing_parent']['name'], 'Rani Formtest')

    def test_website_application_is_not_for_teachers(self):
        record = self._application(self._post())
        headers = self._headers('ob_form_teacher', 'TeacherPass1!')
        url = '/api/v1/onboarding/%s' % record.id
        for path in ('', '/photo', '/documents/%s' % record.aadhaar_card_ids.id):
            self.assertEqual(self.url_open(url + path, headers=headers).status_code, 403)
            self.assertEqual(self.url_open(url + path).status_code, 401)
        rows = self.url_open('/api/v1/onboarding', headers=headers).json()['data']['onboarding']
        self.assertNotIn(record.id, [row['id'] for row in rows])

    def test_document_of_another_record(self):
        first = self._application(self._post())
        second = self._application(self._post(self._fields(first_name='Other')))
        url = '/api/v1/onboarding/%s/documents/%s' % (first.id, second.aadhaar_card_ids.id)
        self._assert_error(self.url_open(url, headers=self._admin()), 404, 'not_found')

    def test_list_filters(self):
        record = self._application(self._post())
        headers = self._admin()
        office = self._json('/api/v1/onboarding', {'full_name': 'Office Formtest'}, headers).json()['data']['id']

        def ids(query):
            resp = self.url_open('/api/v1/onboarding?' + query, headers=headers)
            self.assertEqual(resp.status_code, 200, resp.text)
            return [row['id'] for row in resp.json()['data']['onboarding']]

        self.assertEqual(ids('q=Formtest'), [office, record.id])
        self.assertEqual(ids('q=Formtest&source=website'), [record.id])
        self.assertEqual(ids('q=9800022222&state=basic_info'), [record.id])
        self.assertEqual(ids('class_id=%s' % self.course.id), [record.id])
        self.assertEqual(ids('q=%00Formtest&source=website'), [record.id])
        self._assert_error(self.url_open('/api/v1/onboarding?source=x', headers=headers), 400, 'invalid_source')

    def test_office_create_and_update(self):
        headers = self._admin()
        data = base64.b64encode(PDF).decode()
        resp = self._json('/api/v1/onboarding', self._fields(documents={'aadhaar_card': [data, data]}), headers)
        self.assertEqual(resp.status_code, 201, resp.text)
        body = resp.json()['data']
        url = '/api/v1/onboarding/%s/update' % body['id']
        self.assertEqual((body['source'], body['missing_documents']),
                         ('office', ['birth_certificate', 'marksheet', 'transfer_certificate']))
        keep = body['documents']['aadhaar_card'][0]['id']
        body = self._json(url, {'documents': {'aadhaar_card': [keep]}}, headers).json()['data']
        self.assertEqual([f['id'] for f in body['documents']['aadhaar_card']], [keep])
        # Multipart: added to what is there.
        resp = self.opener.post(self.base_url() + url, headers=headers, data={'father_name': 'Raju'},
                                files=[('aadhaar_card', ('b.pdf', PDF, 'application/pdf'))], timeout=60)
        self.assertEqual(resp.status_code, 200, resp.text)
        body = resp.json()['data']
        self.assertEqual((len(body['documents']['aadhaar_card']), body['father']['name']), (2, 'Raju'))
        # A blank clears; another country clears the state; another class the section.
        self._json(url, {'batch_id': self.batch.id}, headers)
        body = self._json(url, {'email': '', 'country_id': self.env.ref('base.us').id,
                                'course_id': self.nursery.id}, headers).json()['data']
        self.assertEqual((body['email'], body['address']['state'], body['section_ref']), (False, None, None))
        for values, code in (({'batch_id': self.batch.id}, 'section_not_in_class'),
                             ({'state_id': self.delhi.id}, 'state_not_in_country'),
                             ({'parent_id': 99999999}, 'invalid_parent_id'),
                             ({'enrollment_status': 'x'}, 'invalid_enrollment_status'),
                             ({'mother_email': 'x'}, 'invalid_mother_email'),
                             ({'documents': {'marksheet': [keep]}}, 'invalid_documents')):
            self._assert_error(self._json(url, values, headers), 400, code)

    # -- admitted automatically ---------------------------------------------------

    def _auto_admit(self):
        self.env.company.bxi_onboarding_auto_admit = True

    def _existing_father(self, name, phone='9800022222'):
        father = self.env['op.parent.relationship'].search([('name', '=ilike', 'father')], limit=1) \
            or self.env['op.parent.relationship'].create({'name': 'Father'})
        partner = self.env['res.partner'].create({'name': name, 'is_parent': True})
        child = self.env['op.student'].create({'first_name': 'Elder', 'last_name': name.split()[-1],
                                               'gender': 'm', 'birth_date': '2012-01-01'})
        return self.env['op.parent'].create({'name': partner.id, 'mobile': phone, 'gender': 'm',
                                             'relationship_id': father.id, 'student_ids': [(6, 0, child.ids)]})

    def _office_notices(self, title):
        admin = self.env['res.users'].search([('login', '=', 'ob_form_admin')])
        return self.env['bxi.notification'].search([('user_id', '=', admin.id), ('category', '=', 'admission'),
                                                    ('title', '=', title)])

    def test_auto_admit_creates_the_student(self):
        self._auto_admit()
        options = self.url_open('/api/v1/onboarding/form-options').json()['data']
        self.assertTrue(options['auto_admit'])
        resp = self._post(self._fields(first_name='Auto'))
        record = self._application(resp)
        self.assertEqual(resp.json()['data'], {'admission_number': record.admission_number, 'state': 'done',
                                               'admitted': True})
        student = record.student_id
        self.assertTrue(student)
        self.assertEqual((student.first_name, student.gr_no, student.course_detail_ids.course_id),
                         ('Auto', record.admission_number, self.course))
        self.assertEqual(sorted(student.parent_ids.name.mapped('name')), ['Raj Formtest', 'Rani Formtest'])
        self.assertEqual((len(student.bxi_aadhaar_card_ids), len(student.bxi_marksheet_ids)), (1, 1))
        self.assertFalse(record.review_note)
        self.assertIn('Admitted automatically', ' '.join(record.message_ids.mapped('body')))
        self.assertEqual(len(self._office_notices('New admission: Auto Formtest')), 1)
        # Still one application per child.
        self._assert_error(self._post(self._fields(first_name='Auto')), 409, 'already_applied')
        # Done: the office cannot send it through again.
        self._assert_error(self.url_open('/api/v1/onboarding/%s/back' % record.id, headers=self._admin(),
                                         method='POST'), 409, 'already_completed')

    def test_auto_admit_with_one_parent(self):
        self._auto_admit()
        record = self._application(self._post(self._fields(first_name='Solo', **self._without('father'))))
        self.assertEqual(record.state, 'done')
        self.assertEqual(record.student_id.parent_ids.name.mapped('name'), ['Rani Formtest'])

    def test_auto_admit_links_the_same_parent(self):
        self._auto_admit()
        father = self._existing_father('Raj Formtest', phone='+91 98000 22222')
        record = self._application(self._post(self._fields(first_name='Sibling')))
        self.assertEqual(record.state, 'done')
        self.assertIn(record.student_id, father.student_ids)

    def test_phone_of_somebody_else_waits_for_the_office(self):
        """A phone number already in the system under another name: never
        linked without a person checking (the child would show in that
        family's app)."""
        self._auto_admit()
        stranger = self._existing_father('Vikram Unrelated')
        resp = self._post(self._fields(first_name='Check'))
        record = self._application(resp)
        self.assertEqual((resp.json()['data']['state'], resp.json()['data']['admitted']), ('documents', False))
        self.assertFalse(record.student_id)
        self.assertEqual(stranger.student_ids.mapped('first_name'), ['Elder'])
        self.assertIn('Vikram Unrelated', record.review_note)
        self.assertEqual(len(self._office_notices('Admission to check: Check Formtest')), 1)
        headers = self._admin()
        listed = self.url_open('/api/v1/onboarding?needs_review=1', headers=headers).json()['data']['onboarding']
        self.assertEqual([r['id'] for r in listed], [record.id])
        self.assertIn('Vikram Unrelated', listed[0]['review_note'])
        # The office checked it is the same father: Complete links him.
        done = self.url_open('/api/v1/onboarding/%s/complete' % record.id, headers=headers, method='POST')
        self.assertEqual(done.status_code, 200, done.text)
        self.assertIn(record.student_id, stranger.student_ids)
        self.assertFalse(done.json()['data']['review_note'])
        self.assertFalse(self.url_open('/api/v1/onboarding?needs_review=1', headers=headers).json()['data']['onboarding'])

    def test_email_of_somebody_else_waits_for_the_office(self):
        self._auto_admit()
        self.env['res.partner'].create({'name': 'Email Owner', 'email': 'taken@example.com'})
        record = self._application(self._post(self._fields(first_name='Mail', email='taken@example.com')))
        self.assertEqual(record.state, 'documents')
        self.assertFalse(record.student_id)
        self.assertIn('taken@example.com', record.review_note)

    def test_no_auto_admit_when_switched_off(self):
        self.assertFalse(self.url_open('/api/v1/onboarding/form-options').json()['data']['auto_admit'])
        resp = self._post(self._fields(first_name='Manual'))
        record = self._application(resp)
        self.assertEqual((resp.json()['data']['state'], record.student_id, record.review_note),
                         ('basic_info', self.env['op.student'], False))
        self.assertEqual(len(self._office_notices('Admission to check: Manual Formtest')), 1)

    # -- Aadhaar number -------------------------------------------------------------

    def test_apply_with_aadhaar_number(self):
        number = _aadhaar('29876543210')
        spaced = '%s %s %s' % (number[:4], number[4:8], number[8:])
        record = self._application(self._post(self._fields(first_name='Aadhaar', aadhaar_number=spaced)))
        self.assertEqual(record.aadhaar_number, number)
        # Optional on the form.
        self.assertFalse(self._application(self._post(self._fields(first_name='NoAadhaar'))).aadhaar_number)
        # JSON too.
        data = base64.b64encode(PDF).decode()
        documents = {key: data for key in ('aadhaar_card', 'birth_certificate', 'marksheet', 'transfer_certificate')}
        json_number = _aadhaar('39876543210')
        record = self._application(self._json(APPLY, self._fields(
            first_name='JsonAadhaar', aadhaar_number=json_number, documents=documents)))
        self.assertEqual(record.aadhaar_number, json_number)
        wrong = number[:-1] + str((int(number[-1]) + 1) % 10)
        for value in ('12345', wrong, '0' + number[1:]):
            self._assert_error(self._post(self._fields(first_name='Bad', aadhaar_number=value)), 400,
                               'invalid_aadhaar')
        # The message says which rule failed.
        for value, words in (('2315 6489 1124', 'check digit'), ('1234 5678 9012', 'cannot start with 0 or 1'),
                             ('2315 6489', '12 digits')):
            resp = self._post(self._fields(first_name='Bad', aadhaar_number=value))
            self.assertIn(words, resp.json()['error']['message'], value)

    def test_auto_admit_copies_the_aadhaar_number(self):
        self._auto_admit()
        number = _aadhaar('49876543210')
        record = self._application(self._post(self._fields(first_name='Copied', aadhaar_number=number)))
        student = record.student_id
        self.assertEqual(record.state, 'done')
        # Sent by the family: an Identity Reviewer checks it.
        self.assertEqual((student.aadhar_card, student.aadhar_verification_status), (number, 'pending'))
        self.assertEqual((student.id_document_type, student.id_document_status, len(student.id_document_ids)),
                         ('aadhaar', 'pending', 1))
        # Everything else of the form is on the student too.
        self.assertEqual((student.email, student.phone, student.blood_group, student.birth_date.isoformat()),
                         ('aarav@example.com', '+91 98000 11111', 'O+', '2015-06-05'))
        self.assertEqual((student.street, student.street2, student.city, student.zip, student.state_id,
                          student.country_id), ('1 MG Road', 'Near Park', 'Delhi', '110001', self.delhi, self.india))
        self.assertTrue(student.image_1920)
        self.assertEqual((len(student.birth_certificate_ids), len(student.transfer_certificate_ids),
                          len(student.bxi_marksheet_ids), len(student.bxi_aadhaar_card_ids)), (1, 1, 1, 1))

    def test_aadhaar_number_of_somebody_else_waits_for_the_office(self):
        self._auto_admit()
        number = _aadhaar('59876543210')
        self._existing_father('Aadhaar Holder', phone='9811100000').student_ids.aadhar_card = number
        resp = self._post(self._fields(first_name='Held', aadhaar_number=number))
        record = self._application(resp)
        # Nothing said to the visitor about whose number it is.
        self.assertEqual(set(resp.json()['data']), {'admission_number', 'state', 'admitted'})
        self.assertEqual((record.state, record.student_id.id), ('documents', False))
        self.assertIn('Aadhaar', record.review_note)
        headers = self._admin()
        self._assert_error(self.url_open('/api/v1/onboarding/%s/complete' % record.id, headers=headers,
                                         method='POST'), 400, 'invalid_transition')
        # The office corrects it, then completes.
        url = '/api/v1/onboarding/%s/update' % record.id
        self._assert_error(self._json(url, {'aadhaar_number': number}, headers), 409, 'aadhaar_in_use')
        other = _aadhaar('69876543210')
        body = self._json(url, {'aadhaar_number': other}, headers).json()['data']
        self.assertEqual(body['aadhaar_number'], 'XXXX XXXX %s' % other[-4:])
        done = self.url_open('/api/v1/onboarding/%s/complete' % record.id, headers=headers, method='POST')
        self.assertEqual(done.status_code, 200, done.text)
        self.assertEqual(record.student_id.aadhar_card, other)

    def test_office_aadhaar_number(self):
        headers = self._admin()
        number = _aadhaar('79876543210')
        resp = self._json('/api/v1/onboarding', self._fields(aadhaar_number=number), headers)
        self.assertEqual(resp.status_code, 201, resp.text)
        body = resp.json()['data']
        masked = 'XXXX XXXX %s' % number[-4:]
        self.assertEqual(body['aadhaar_number'], masked)
        self.assertNotIn(number, resp.text)
        url = '/api/v1/onboarding/%s' % body['id']
        record = self.env['bxi.student.onboarding'].browse(body['id'])
        # The masked number sent back leaves it as it is; blank clears it.
        self._json(url + '/update', {'aadhaar_number': masked, 'father_name': 'Raj K'}, headers)
        self.assertEqual(record.aadhaar_number, number)
        self._assert_error(self._json(url + '/update', {'aadhaar_number': 'abc'}, headers), 400, 'invalid_aadhaar')
        self.assertIsNone(self._json(url + '/update', {'aadhaar_number': ''}, headers).json()['data']['aadhaar_number'])
        self._json(url + '/update', {'aadhaar_number': number}, headers)
        done = self.url_open(url + '/complete', headers=headers, method='POST')
        self.assertEqual(done.status_code, 200, done.text)
        # Typed by the office: verified on the student.
        student = record.student_id
        self.assertEqual((student.aadhar_card, student.aadhar_verification_status), (number, 'verified'))
        self.assertEqual(self.url_open(url, headers=headers).json()['data']['aadhaar_number'], masked)
        # Completed: the number is changed on the student now.
        self._assert_error(self._json(url + '/update', {'aadhaar_number': _aadhaar('89876543210')}, headers), 409,
                           'already_completed')
        self.assertEqual(self._json(url + '/update', {'aadhaar_number': masked}, headers).status_code, 200)
