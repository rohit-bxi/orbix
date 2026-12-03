# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
from odoo.tests import tagged

from odoo.addons.mail.tests.common import mail_new_test_user

from .common import ApiSupportHttpCase

URL = '/api/v1/masters/relationships'


@tagged('post_install', '-at_install')
class TestRelationshipApi(ApiSupportHttpCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        mail_new_test_user(cls.env, login='rel_admin', password='AdminPass1!',
                           groups='base.group_user,openeducat_core.group_op_back_office_admin')
        mail_new_test_user(cls.env, login='rel_teacher', password='TeacherPass1!',
                           groups='base.group_user,openeducat_core.group_op_faculty')
        mail_new_test_user(cls.env, login='rel_portal', password='PortalPass1!', groups='base.group_portal')
        cls.Relationship = cls.env['op.parent.relationship']
        cls.uncle = cls.Relationship.create({'name': 'Test Uncle'})
        cls.father = cls.Relationship.search([('name', '=ilike', 'Father')], limit=1) \
            or cls.Relationship.create({'name': 'Father'})

    def _call(self, path='', payload=None, login=('rel_admin', 'AdminPass1!')):
        return self.url_open(URL + path, json=payload if payload is not None else {}, method='POST',
                             headers=self._headers(*login) if login else None)

    def _assert_error(self, resp, status, code):
        self.assertEqual((resp.status_code, resp.json().get('error', {}).get('code')), (status, code), resp.text)
        return resp.json()['error']

    def _parent(self, name, relationship, active=True):
        return self.env['op.parent'].create({
            'name': self.env['res.partner'].create({'name': name}).id, 'relationship_id': relationship.id,
            'student_ids': [(6, 0, self._create_student('REL-%s' % name).ids)], 'active': active})

    def test_create_and_list(self):
        resp = self._call(payload={'name': '  Test   Aunt '})
        self.assertEqual(resp.status_code, 201, resp.text)
        data = resp.json()['data']
        self.assertEqual(data['name'], 'Test Aunt')
        # Reading stays open to every login, at the same address.
        items = self.url_open(URL + '?q=Test Aunt', headers=self._headers('rel_portal', 'PortalPass1!')).json()
        self.assertEqual(items['data']['items'], [data])

    def test_wrong_names(self):
        for payload, code in (({}, 'missing_name'), ({'name': '  '}, 'missing_name'), ({'name': 5}, 'invalid_name'),
                              ({'name': 'x' * 65}, 'invalid_name'), ([1], 'invalid_payload')):
            self._assert_error(self._call(payload=payload), 400, code)
            self._assert_error(self._call('/%s/update' % self.uncle.id, payload), 400, code)

    def test_same_name_twice(self):
        error = self._assert_error(self._call(payload={'name': 'test UNCLE'}), 409, 'relationship_exists')
        self.assertEqual(error['existing_id'], self.uncle.id)
        other = self.Relationship.create({'name': 'Test Aunt'})
        self._assert_error(self._call('/%s/update' % other.id, {'name': 'Test Uncle'}), 409, 'relationship_exists')

    def test_rename(self):
        parent = self._parent('One', self.uncle)
        resp = self._call('/%s/update' % self.uncle.id, {'name': 'Test uncle'})
        self.assertEqual((resp.status_code, resp.json()['data']), (200, {'id': self.uncle.id, 'name': 'Test uncle'}))
        self.assertEqual(parent.relationship_id.name, 'Test uncle')

    def test_delete(self):
        resp = self._call('/%s/delete' % self.uncle.id)
        self.assertEqual((resp.status_code, resp.json()['data']), (200, {'id': self.uncle.id, 'deleted': True}))
        self.assertFalse(self.uncle.exists())

    def test_used_one_is_not_deleted(self):
        first = self._parent('One', self.uncle)
        self._parent('Two', self.uncle, active=False)
        # Uncle of one child only; the parent's own relationship is another.
        other = self._parent('Three', self.father)
        self.env['bxi.parent.student.link'].create({
            'parent_id': other.id, 'student_id': other.student_ids.id, 'relationship_id': self.uncle.id})
        error = self._assert_error(self._call('/%s/delete' % self.uncle.id), 409, 'relationship_in_use')
        self.assertEqual(error['parent_count'], 3)
        self.assertEqual(first.relationship_id, self.uncle)

    def test_father_and_mother_stay(self):
        mother = self.Relationship.search([('name', '=ilike', 'Mother')], limit=1) \
            or self.Relationship.create({'name': 'Mother'})
        for record in (self.father, mother):
            name = record.name
            self._assert_error(self._call('/%s/update' % record.id, {'name': 'Dad'}), 409, 'relationship_protected')
            self._assert_error(self._call('/%s/delete' % record.id), 409, 'relationship_protected')
            self.assertEqual(record.name, name)
            # Only the letters' size: still the same name.
            self.assertEqual(self._call('/%s/update' % record.id, {'name': name.upper()}).status_code, 200)

    def test_office_only(self):
        for path, payload in (('', {'name': 'New'}), ('/%s/update' % self.uncle.id, {'name': 'New'}),
                              ('/%s/delete' % self.uncle.id, {})):
            self.assertEqual(self._call(path, payload, login=None).status_code, 401)
            for login in (('rel_teacher', 'TeacherPass1!'), ('rel_portal', 'PortalPass1!')):
                self._assert_error(self._call(path, payload, login), 403, 'forbidden')
        self.assertEqual(self.uncle.name, 'Test Uncle')

    def test_unknown(self):
        for path in ('/99999999/update', '/99999999/delete'):
            self._assert_error(self._call(path, {'name': 'New'}), 404, 'not_found')
