# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
from psycopg2 import IntegrityError

from odoo.exceptions import AccessError, ValidationError
from odoo.tests import Form
from odoo.tests.common import TransactionCase, tagged
from odoo.tools import mute_logger

from odoo.addons.bxi_identity_verification.models.aadhaar import verhoeff_check_digit


@tagged('post_install', '-at_install')
class TestStudentOnboarding(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.course = cls.env['op.course'].create({
            'name': 'Onboarding Course', 'code': 'OBC',
        })
        cls.batch = cls.env['op.batch'].create({
            'name': 'Batch OB', 'code': 'OBB',
            'course_id': cls.course.id,
            'start_date': '2026-06-01', 'end_date': '2027-05-31',
        })
        cls.relationship = cls.env['op.parent.relationship'].create({
            'name': 'Onboarding Guardian',
        })
        cls.other_student = cls.env['op.student'].create({
            'first_name': 'Sibling', 'last_name': 'Roe',
            'gr_no': 'OB-SIB-001', 'gender': 'm',
        })
        cls.parent_partner = cls.env['res.partner'].create({
            'name': 'Robert Roe', 'is_parent': True,
        })
        cls.parent = cls.env['op.parent'].create({
            'name': cls.parent_partner.id,
            'relationship_id': cls.relationship.id,
            'student_ids': [(6, 0, [cls.other_student.id])],
        })

    def _basic_info_vals(self, **overrides):
        vals = {
            'full_name': 'Jane Middle Doe',
            'gender': 'f',
            'birth_date': '2015-05-10',
            'email': 'jane.doe@example.com',
            'phone': '1234567890',
        }
        vals.update(overrides)
        return vals

    def _academic_vals(self, **overrides):
        vals = {
            'course_id': self.course.id,
            'batch_id': self.batch.id,
            'roll_number': '1',
            'enrollment_status': 'new_admission',
        }
        vals.update(overrides)
        return vals

    def test_admission_number_auto_assigned_on_create(self):
        onboarding = self.env['bxi.student.onboarding'].create({})
        self.assertTrue(onboarding.admission_number)
        self.assertNotEqual(onboarding.admission_number, '/')

    def test_next_from_basic_info_requires_fields(self):
        onboarding = self.env['bxi.student.onboarding'].create({})
        with self.assertRaises(ValidationError):
            onboarding.action_next()
        self.assertEqual(onboarding.state, 'basic_info')

    def test_next_from_basic_info_succeeds_when_filled(self):
        onboarding = self.env['bxi.student.onboarding'].create(
            self._basic_info_vals())
        onboarding.action_next()
        self.assertEqual(onboarding.state, 'academic_info')

    def test_next_from_academic_info_requires_fields(self):
        onboarding = self.env['bxi.student.onboarding'].create(
            self._basic_info_vals())
        onboarding.action_next()
        with self.assertRaises(ValidationError):
            onboarding.action_next()
        self.assertEqual(onboarding.state, 'academic_info')

    def test_next_from_academic_info_succeeds_when_filled(self):
        onboarding = self.env['bxi.student.onboarding'].create(
            self._basic_info_vals())
        onboarding.action_next()
        onboarding.write(self._academic_vals())
        onboarding.action_next()
        self.assertEqual(onboarding.state, 'documents')

    def test_action_back_moves_to_previous_step(self):
        onboarding = self.env['bxi.student.onboarding'].create(
            self._basic_info_vals())
        onboarding.action_next()
        onboarding.write(self._academic_vals())
        onboarding.action_next()
        self.assertEqual(onboarding.state, 'documents')
        onboarding.action_back()
        self.assertEqual(onboarding.state, 'academic_info')

    def test_onchange_course_clears_batch(self):
        onboarding = self.env['bxi.student.onboarding'].new(
            self._academic_vals())
        onboarding.course_id = self.course.id
        onboarding._onchange_course_id()
        self.assertFalse(onboarding.batch_id)

    def test_complete_onboarding_creates_student(self):
        onboarding = self.env['bxi.student.onboarding'].create(
            self._basic_info_vals(**self._academic_vals()))
        onboarding.action_complete_onboarding()
        self.assertEqual(onboarding.state, 'done')
        self.assertTrue(onboarding.student_id)
        student = onboarding.student_id
        self.assertEqual(student.first_name, 'Jane')
        self.assertEqual(student.last_name, 'Doe')
        self.assertEqual(student.middle_name, 'Middle')
        self.assertEqual(student.gr_no, onboarding.admission_number)
        self.assertEqual(student.enrollment_status, 'new_admission')
        self.assertEqual(student.course_detail_ids.course_id, self.course)
        self.assertEqual(student.course_detail_ids.batch_id, self.batch)

    def test_complete_onboarding_links_existing_parent(self):
        onboarding = self.env['bxi.student.onboarding'].create(
            self._basic_info_vals(**self._academic_vals(),
                                   parent_id=self.parent.id))
        onboarding.action_complete_onboarding()
        self.assertIn(self.parent, onboarding.student_id.parent_ids)

    def test_complete_onboarding_twice_blocked(self):
        onboarding = self.env['bxi.student.onboarding'].create(
            self._basic_info_vals(**self._academic_vals()))
        onboarding.action_complete_onboarding()
        with self.assertRaises(ValidationError):
            onboarding.action_complete_onboarding()

    def test_completed_onboarding_cannot_go_back(self):
        onboarding = self.env['bxi.student.onboarding'].create(
            self._basic_info_vals(**self._academic_vals()))
        onboarding.action_complete_onboarding()
        for method in ('action_back', 'action_next'):
            with self.assertRaises(ValidationError):
                getattr(onboarding, method)()
        self.assertEqual(onboarding.state, 'done')

    def test_complete_checks_every_step(self):
        onboarding = self.env['bxi.student.onboarding'].create(
            self._basic_info_vals(**self._academic_vals()))
        onboarding.action_next()
        onboarding.action_next()
        onboarding.gender = False
        self.assertEqual([f[0] for f in onboarding._missing_fields()], ['gender'])
        with self.assertRaises(ValidationError):
            onboarding.action_complete_onboarding()
        self.assertFalse(onboarding.student_id)

    def test_auto_admit_keeps_the_application_when_it_fails(self):
        self.env.company.bxi_onboarding_auto_admit = True
        onboarding = self.env['bxi.student.onboarding'].create(self._basic_info_vals(source='website'))
        self.assertFalse(onboarding._auto_admit())  # no class: cannot complete
        self.assertEqual(onboarding.state, 'documents')
        self.assertFalse(onboarding.student_id)
        self.assertIn('Class', onboarding.review_note)
        onboarding.write(self._academic_vals())
        onboarding.action_complete_onboarding()
        self.assertFalse(onboarding.review_note)

    def test_auto_admit_switched_off(self):
        self.env.company.bxi_onboarding_auto_admit = False
        onboarding = self.env['bxi.student.onboarding'].create(
            self._basic_info_vals(source='website', **self._academic_vals()))
        self.assertFalse(onboarding._auto_admit())
        self.assertEqual((onboarding.state, onboarding.review_note), ('basic_info', False))
        self.env.company.bxi_onboarding_auto_admit = True
        self.assertTrue(onboarding._auto_admit())
        self.assertEqual(onboarding.state, 'done')

    def test_duplicate_admission_number_blocked(self):
        first = self.env['bxi.student.onboarding'].create(
            self._basic_info_vals())
        with mute_logger('odoo.sql_db'), self.assertRaises(IntegrityError):
            self.env['bxi.student.onboarding'].create(
                self._basic_info_vals(admission_number=first.admission_number))

    # -- names ------------------------------------------------------------------

    def _names(self, record):
        return record.first_name, record.middle_name or '', record.last_name or '', record.full_name

    def test_full_name_fills_the_parts(self):
        record = self.env['bxi.student.onboarding'].create({'full_name': 'Jane Middle Van Doe'})
        self.assertEqual(self._names(record), ('Jane', 'Middle Van', 'Doe', 'Jane Middle Van Doe'))
        record.full_name = 'Solo'
        self.assertEqual(self._names(record), ('Solo', '', '', 'Solo'))

    def test_parts_fill_the_full_name(self):
        record = self.env['bxi.student.onboarding'].create({'first_name': 'Mary Ann', 'last_name': 'Doe'})
        self.assertEqual(self._names(record), ('Mary Ann', '', 'Doe', 'Mary Ann Doe'))
        # The same full name sent back does not cut the first name in two.
        record.full_name = 'Mary Ann Doe'
        self.assertEqual(self._names(record), ('Mary Ann', '', 'Doe', 'Mary Ann Doe'))
        record.middle_name = 'Rose'
        self.assertEqual(record.full_name, 'Mary Ann Rose Doe')
        other = self.env['bxi.student.onboarding'].create({'full_name': 'Tom Hill'})
        (record + other).write({'last_name': 'Roe'})
        self.assertEqual((record.full_name, other.full_name), ('Mary Ann Rose Roe', 'Tom Roe'))

    def test_next_works_without_email(self):
        record = self.env['bxi.student.onboarding'].create(self._basic_info_vals(email=False))
        record.action_next()
        self.assertEqual(record.state, 'academic_info')

    # -- parents ----------------------------------------------------------------

    def _family_vals(self, **overrides):
        vals = {
            'father_name': 'Ravi Doe', 'father_occupation': 'Engineer',
            'father_phone': '+91 98111 22233', 'father_email': 'ravi.doe@example.com',
            'mother_name': 'Sita Doe', 'mother_occupation': 'Doctor',
            'mother_phone': '9811144455', 'mother_email': 'sita.doe@example.com',
            'street': '12 Park Road', 'city': 'Delhi', 'zip': '110001',
        }
        vals.update(overrides)
        # Siblings cannot share a roll number.
        vals.setdefault('roll_number', False)
        return self._basic_info_vals(**dict(self._academic_vals(), **vals))

    def _complete(self, **overrides):
        # Each student has an email of their own (or none).
        overrides.setdefault('email', False)
        record = self.env['bxi.student.onboarding'].create(self._family_vals(**overrides))
        record.action_complete_onboarding()
        return record

    def _by_relationship(self, student):
        return {parent.relationship_id.name: parent for parent in student.parent_ids}

    def test_complete_creates_father_and_mother(self):
        record = self._complete()
        parents = self._by_relationship(record.student_id)
        self.assertEqual(set(parents), {'Father', 'Mother'})
        father, mother = parents['Father'], parents['Mother']
        self.assertEqual((father.name.name, father.name.function, father.mobile, father.email, father.gender),
                         ('Ravi Doe', 'Engineer', '+91 98111 22233', 'ravi.doe@example.com', 'm'))
        self.assertEqual((mother.name.name, mother.name.function, mother.gender, mother.city),
                         ('Sita Doe', 'Doctor', 'f', 'Delhi'))
        self.assertTrue(father.name.is_parent)
        self.assertFalse(father.user_id, 'No login is created.')

    def test_sibling_is_linked_to_the_same_parents(self):
        first = self._complete()
        # The same numbers, written differently.
        record = self.env['bxi.student.onboarding'].create(self._family_vals(
            full_name='Tim Doe', email=False, father_phone='098111-22233', mother_phone='+919811144455'))
        self.assertEqual(record.father_match_id, first.student_id.parent_ids.filtered(lambda p: p.gender == 'm'))
        record.action_complete_onboarding()
        self.assertEqual(record.student_id.parent_ids, first.student_id.parent_ids)
        self.assertFalse(record.father_match_id, 'Nothing left to link.')
        for parent in first.student_id.parent_ids:
            self.assertEqual(parent.student_ids, first.student_id + record.student_id)

    def test_couple_sharing_one_number_stays_two_parents(self):
        first = self._complete(mother_phone='+91 98111 22233')
        self.assertEqual(len(first.student_id.parent_ids), 2)
        second = self._complete(full_name='Tim Doe', mother_phone='+91 98111 22233')
        self.assertEqual(second.student_id.parent_ids, first.student_id.parent_ids)
        self.assertEqual(set(self._by_relationship(second.student_id)), {'Father', 'Mother'})

    def test_only_blanks_of_an_existing_parent_are_filled(self):
        first = self._complete(father_occupation=False)
        father = self._by_relationship(first.student_id)['Father']
        father.email = False
        self._complete(full_name='Tim Doe', father_name='Someone Else', father_occupation='Pilot',
                       father_email='new@example.com', street='Other', source='website')
        self.assertEqual((father.name.name, father.name.function, father.street), ('Ravi Doe', 'Pilot', '12 Park Road'))
        self.assertFalse(father.email, 'Login codes go to the email: never taken from the website form.')
        self._complete(full_name='Kim Doe', father_email='office@example.com')
        self.assertEqual(father.email, 'office@example.com', 'Typed by the office.')

    def test_guardian_is_kept_with_father_and_mother(self):
        record = self._complete(parent_id=self.parent.id)
        self.assertEqual(len(record.student_id.parent_ids), 3)
        self.assertIn(self.parent, record.student_id.parent_ids)

    def _other_vals(self, **overrides):
        return dict({'other_name': 'Hari Doe', 'other_occupation': 'Farmer', 'other_phone': '9811166677',
                     'other_email': 'hari.doe@example.com', 'other_relationship_id': self.relationship.id}, **overrides)

    def test_other_person_is_created_with_the_relationship(self):
        record = self._complete(**self._other_vals())
        parents = self._by_relationship(record.student_id)
        self.assertEqual(set(parents), {'Father', 'Mother', 'Onboarding Guardian'})
        other = parents['Onboarding Guardian']
        self.assertEqual((other.name.name, other.name.function, other.mobile, other.email, other.city),
                         ('Hari Doe', 'Farmer', '9811166677', 'hari.doe@example.com', 'Delhi'))
        self.assertTrue(other.name.is_parent)
        self.assertFalse(other.user_id, 'No login is created.')

    def test_other_person_without_a_relationship(self):
        record = self._complete(**self._other_vals(other_relationship_id=False))
        self.assertEqual(set(self._by_relationship(record.student_id)), {'Father', 'Mother', 'Other'})

    def test_other_person_of_a_sibling_is_linked(self):
        first = self._complete(**self._other_vals())
        other = self._by_relationship(first.student_id)['Onboarding Guardian']
        record = self.env['bxi.student.onboarding'].create(self._family_vals(
            full_name='Tim Doe', email=False, **self._other_vals(other_phone='+91 98111-66677')))
        self.assertEqual(record.other_match_id, other)
        record.action_complete_onboarding()
        self.assertEqual(other.student_ids, first.student_id + record.student_id)
        # No relationship chosen: the one already known is kept.
        third = self._complete(full_name='Kim Doe', **self._other_vals(other_relationship_id=False))
        self.assertEqual(third.student_id.parent_ids, first.student_id.parent_ids)
        self.assertEqual(other.relationship_id, self.relationship)

    def test_other_person_sharing_a_phone_is_somebody_else(self):
        first = self._complete()
        record = self._complete(full_name='Tim Doe', **self._other_vals(other_phone='9811122233'))
        self.assertEqual(len(record.student_id.parent_ids), 3)
        self.assertEqual(self._by_relationship(record.student_id)['Onboarding Guardian'].name.name, 'Hari Doe')
        self.assertEqual(first.student_id.parent_ids & record.student_id.parent_ids, first.student_id.parent_ids)

    def test_father_entered_again_as_other_person(self):
        record = self._complete(**self._other_vals(other_name='ravi  DOE', other_phone='9811122233'))
        self.assertEqual(set(self._by_relationship(record.student_id)), {'Father', 'Mother'})
        self.assertIn('kept once', ' '.join(record.message_ids.mapped('body')))

    def test_uncle_who_is_the_father_of_another_student(self):
        cousin = self._complete()
        uncle = self._by_relationship(cousin.student_id)['Father']
        record = self._complete(
            full_name='Tim Roe', father_name='Amit Roe', father_phone='9700011111', father_email=False,
            mother_name=False, **self._other_vals(other_name='Ravi Doe', other_phone='9811122233', other_email=False))
        self.assertIn(uncle, record.student_id.parent_ids)
        self.assertEqual(uncle.relationship_id.name, 'Father', 'Still the father of the cousin.')

    def test_other_person_is_not_father_or_mother(self):
        relationship = self.env['op.parent.relationship'].search([('name', '=ilike', 'father')], limit=1) \
            or self.env['op.parent.relationship'].create({'name': 'Father'})
        with self.assertRaises(ValidationError):
            self.env['bxi.student.onboarding'].create(self._other_vals(other_relationship_id=relationship.id))

    def test_student_email_same_as_other_person(self):
        record = self._complete(email='hari.doe@example.com', **self._other_vals())
        self.assertFalse(record.student_id.email)
        self.assertEqual(self._by_relationship(record.student_id)['Onboarding Guardian'].email, 'hari.doe@example.com')

    def test_teacher_chooses_the_relationship(self):
        teacher = self._user('ob_rel_teacher', 'openeducat_core.group_op_faculty')
        form = Form(self.env['bxi.student.onboarding'].with_user(teacher))
        form.first_name = 'Asha'
        form.other_name = 'Hari Doe'
        form.other_relationship_id = self.relationship
        self.assertEqual(form.save().other_relationship_id, self.relationship)
        self.assertTrue(self.env['op.parent.relationship'].with_user(teacher).name_search('Onboarding Guardian'))

    def test_other_details_need_a_name(self):
        form = Form(self.env['bxi.student.onboarding'])
        form.first_name = 'Asha'
        form.other_phone = '9811166677'
        with self.assertRaises(AssertionError):
            form.save()
        form.other_name = 'Hari Doe'
        self.assertEqual(form.save().other_name, 'Hari Doe')

    def test_one_email_for_the_whole_family(self):
        record = self._complete(email='Family@example.com', father_email='family@example.com',
                                mother_email='family@example.com')
        parents = self._by_relationship(record.student_id)
        self.assertEqual((record.student_id.email, parents['Father'].email, parents['Mother'].email),
                         (False, 'family@example.com', False))
        notes = ' '.join(record.message_ids.mapped('body'))
        self.assertIn('kept on the parent only', notes)
        self.assertIn('already belongs to Ravi Doe', notes)
        # A brother or sister with the same address again.
        sibling = self._complete(full_name='Tim Doe', email='family@example.com', father_email=False,
                                 mother_email=False)
        self.assertFalse(sibling.student_id.email)
        self.assertEqual(sibling.student_id.parent_ids, record.student_id.parent_ids)

    def test_email_of_somebody_else_is_refused(self):
        self.env['res.partner'].create({'name': 'Mr Other', 'email': 'Taken@example.com'})
        record = self.env['bxi.student.onboarding'].create(self._family_vals(email='taken@example.com'))
        with self.assertRaisesRegex(ValidationError, 'Mr Other'):
            record.action_complete_onboarding()
        self.assertFalse(record.student_id)

    def test_no_parent_without_a_name(self):
        record = self._complete(mother_name=False)
        self.assertEqual(set(self._by_relationship(record.student_id)), {'Father'})

    # -- documents and access ------------------------------------------------------

    def _file(self, name, user=None):
        return self.env['ir.attachment'].with_user(user or self.env.user).create({'name': name, 'raw': b'x'})

    def test_new_documents_reach_the_student(self):
        aadhaar, marks = self._file('aadhaar.pdf'), self._file('marks.pdf')
        record = self._complete(aadhaar_card_ids=[(6, 0, aadhaar.ids)], previous_marksheet_ids=[(6, 0, marks.ids)])
        self.assertEqual(record.student_id.bxi_aadhaar_card_ids, aadhaar)
        self.assertEqual(record.student_id.bxi_marksheet_ids, marks)

    def _user(self, login, group):
        return self.env['res.users'].create({
            'name': login, 'login': login,
            'group_ids': [(6, 0, [self.env.ref('base.group_user').id, self.env.ref(group).id])]})

    def test_teacher_completes_but_cannot_read_the_aadhaar(self):
        teacher = self._user('ob_teacher', 'openeducat_core.group_op_faculty')
        record = self.env['bxi.student.onboarding'].with_user(teacher).create(self._family_vals())
        record.aadhaar_card_ids = [(6, 0, self._file('aadhaar.pdf', teacher).ids)]
        record.sudo().action_complete_onboarding()
        with self.assertRaises(AccessError):
            record.student_id.with_user(teacher).read(['bxi_aadhaar_card_ids'])

    def test_office_sees_website_applications_and_teachers_do_not(self):
        record = self.env['bxi.student.onboarding'].create(self._family_vals(source='website'))
        Onboarding = self.env['bxi.student.onboarding']
        admin = self._user('ob_admin', 'openeducat_core.group_op_back_office_admin')
        teacher = self._user('ob_teacher', 'openeducat_core.group_op_faculty')
        self.assertIn(record, Onboarding.with_user(admin).search([]))
        self.assertNotIn(record, Onboarding.with_user(teacher).search([]))

    def test_forms_open(self):
        for model in ('bxi.student.onboarding', 'op.course', 'op.student'):
            self.assertTrue(self.env[model].get_view(view_type='form')['arch'])
        form = Form(self.env['bxi.student.onboarding'])
        form.first_name = 'Asha'
        form.last_name = 'Rao'
        self.assertEqual(form.save().full_name, 'Asha Rao')

    # -- Aadhaar number --------------------------------------------------------------

    @staticmethod
    def _aadhaar(first11):
        return first11 + verhoeff_check_digit(first11)

    def test_aadhaar_number_reaches_the_student(self):
        number = self._aadhaar('23456789012')
        files = self._file('aadhaar.pdf')
        record = self._complete(aadhaar_number='%s %s-%s' % (number[:4], number[4:8], number[8:]),
                                aadhaar_card_ids=[(6, 0, files.ids)])
        self.assertEqual(record.aadhaar_number, number)
        self.assertEqual(record.aadhaar_masked, 'XXXX XXXX %s' % number[-4:])
        student = record.student_id
        # Typed by the school office: verified.
        self.assertEqual((student.aadhar_card, student.aadhar_verification_status), (number, 'verified'))
        self.assertEqual(student.bxi_aadhaar_card_ids, files)
        # The Aadhaar card is also the student's ID proof to review, own copies.
        self.assertEqual(len(student.id_document_ids), 1)
        self.assertNotEqual(student.id_document_ids, files)
        self.assertEqual(student.id_document_ids.raw, files.raw)
        self.assertEqual((student.id_document_type, student.id_document_status), ('aadhaar', 'pending'))

    def test_website_aadhaar_number_waits_for_review(self):
        number = self._aadhaar('34567890123')
        record = self._complete(aadhaar_number=number, source='website')
        self.assertEqual(record.student_id.aadhar_card, number)
        self.assertEqual(record.student_id.aadhar_verification_status, 'pending')

    def test_no_aadhaar_number_leaves_the_student_unverified(self):
        student = self._complete().student_id
        self.assertFalse(student.aadhar_card)
        self.assertEqual(student.aadhar_verification_status, 'unverified')
        self.assertFalse(student.id_document_ids)

    def test_invalid_aadhaar_number_refused(self):
        with self.assertRaises(ValidationError):
            self.env['bxi.student.onboarding'].create(self._family_vals(aadhaar_number='123456789012'))
        number = self._aadhaar('45678901234')
        wrong_check = number[:-1] + str((int(number[-1]) + 1) % 10)
        with self.assertRaises(ValidationError):
            self.env['bxi.student.onboarding'].create(self._family_vals(aadhaar_number=wrong_check))

    def test_aadhaar_number_of_somebody_else(self):
        number = self._aadhaar('56789012345')
        self.other_student.aadhar_card = number
        record = self.env['bxi.student.onboarding'].create(self._family_vals(aadhaar_number=number, email=False))
        with self.assertRaisesRegex(ValidationError, 'already registered'):
            record.action_complete_onboarding()
        self.assertFalse(record.student_id)
        # A website application waits for the office instead.
        self.env.company.bxi_onboarding_auto_admit = True
        website = self.env['bxi.student.onboarding'].create(self._family_vals(
            aadhaar_number=number, email=False, source='website', full_name='Other Child'))
        self.assertFalse(website._auto_admit())
        self.assertEqual(website.state, 'documents')
        self.assertIn('XXXX XXXX %s' % number[-4:], website.review_note)
        self.assertNotIn(number, website.review_note)

    def test_two_applications_with_one_aadhaar_number(self):
        number = self._aadhaar('67890123456')
        first = self.env['bxi.student.onboarding'].create(self._family_vals(aadhaar_number=number))
        second = self.env['bxi.student.onboarding'].create(self._family_vals(
            aadhaar_number=number, source='website', full_name='Twin Doe', email=False))
        self.assertTrue(any(first.admission_number in reason for reason in second._website_review_reasons()))
        # The first completed takes it; the second cannot be completed with it.
        first.write({'email': False})
        first.action_complete_onboarding()
        with self.assertRaises(ValidationError):
            second.action_complete_onboarding()

    def test_teacher_sees_the_aadhaar_number_masked(self):
        teacher = self._user('ob_teacher', 'openeducat_core.group_op_faculty')
        number = self._aadhaar('78901234567')
        record = self.env['bxi.student.onboarding'].create(self._family_vals(aadhaar_number=number))
        record = record.with_user(teacher)
        self.assertEqual(record.aadhaar_masked, 'XXXX XXXX %s' % number[-4:])
        with self.assertRaises(AccessError):
            record.read(['aadhaar_number'])
        arch = self.env['bxi.student.onboarding'].with_user(teacher).get_view(view_type='form')['arch']
        self.assertNotIn('name="aadhaar_number"', arch)
        self.assertIn('name="aadhaar_masked"', arch)
        admin = self._user('ob_admin', 'openeducat_core.group_op_back_office_admin')
        admin_arch = self.env['bxi.student.onboarding'].with_user(admin).get_view(view_type='form')['arch']
        self.assertIn('name="aadhaar_number"', admin_arch)
