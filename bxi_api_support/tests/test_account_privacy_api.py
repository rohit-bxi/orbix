# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""Settings > Privacy & Security: the two switches, Download My Data and
Delete Account with the office's decision."""
import base64
import io
import json
import zipfile
from datetime import timedelta

from odoo import fields
from odoo.tests import tagged

from odoo.addons.mail.tests.common import mail_new_test_user

from .common import ApiSupportHttpCase

PDF = b'%PDF-1.4\n%privacy test\n%%EOF'


@tagged('post_install', '-at_install')
class TestAccountPrivacyApi(ApiSupportHttpCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.student_user = mail_new_test_user(cls.env, login='ap_student', password='StudentPass1!',
                                              groups='base.group_portal')
        cls.parent_user = mail_new_test_user(cls.env, login='ap_parent', password='ParentPass1!',
                                             groups='base.group_portal')
        cls.office_user = mail_new_test_user(cls.env, login='ap_office', password='OfficePass1!',
                                             groups='base.group_user,openeducat_core.group_op_back_office_admin')
        cls.teacher_user = mail_new_test_user(cls.env, login='ap_teacher', password='TeacherPass1!',
                                              groups='base.group_user,openeducat_core.group_op_faculty')
        cls.course, cls.section = cls._create_class('AP7')
        cls.student = cls._create_student('AP-001', first_name='Asha', last_name='Privacy', user=cls.student_user)
        cls._enroll(cls.student, cls.course, cls.section)
        cls._create_parent(cls.parent_user, cls.student)
        Attachment = cls.env['ir.attachment']
        cls.student.bxi_marksheet_ids = Attachment.create({'name': 'marksheet.pdf', 'raw': PDF})
        cls.student.bxi_aadhaar_card_ids = Attachment.create({'name': 'aadhaar.pdf', 'raw': PDF})
        cls.Notification = cls.env['bxi.notification'].sudo()

    def _get(self, url, login='ap_student', password='StudentPass1!'):
        return self.url_open(url, headers=self._headers(login, password))

    def _post(self, url, body=None, login='ap_student', password='StudentPass1!', headers=None):
        return self.url_open(url, headers=headers or self._headers(login, password), json=body or {}, method='POST')

    def _data(self, resp, status=200):
        self.assertEqual(resp.status_code, status, resp.text)
        return resp.json()['data']

    def _error(self, resp, status, code):
        self.assertEqual((resp.status_code, resp.json()['error']['code']), (status, code), resp.text)

    # -- switches -----------------------------------------------------------------

    def test_privacy_switches(self):
        data = self._data(self._get('/api/v1/me/preferences'))
        self.assertEqual(data['privacy'], {'data_analytics': False, 'location_services': False}, 'Both start off.')
        updated = self._data(self._post('/api/v1/me/preferences', {'privacy': {'data_analytics': True}}))
        self.assertEqual(updated['privacy'], {'data_analytics': True, 'location_services': False})
        self.assertTrue(self.student_user.bxi_privacy_analytics)
        self._error(self._post('/api/v1/me/preferences', {'privacy': {'camera': True}}), 400,
                    'invalid_privacy_setting')
        self._error(self._post('/api/v1/me/preferences', {'privacy': {'location_services': 'yes'}}), 400,
                    'invalid_value')
        self._error(self._post('/api/v1/me/preferences', {'privacy': ['x']}), 400, 'invalid_payload')
        self.assertFalse(self._data(self._get('/api/v1/me/profile'))['two_factor_enabled'])

    # -- Download My Data ---------------------------------------------------------------

    def _zip(self, url):
        resp = self.url_open(url)
        self.assertEqual(resp.status_code, 200, resp.text)
        self.assertIn('attachment', resp.headers['Content-Disposition'])
        return zipfile.ZipFile(io.BytesIO(resp.content))

    def test_download_my_data(self):
        self.assertIsNone(self._data(self._get('/api/v1/me/data-export'))['export'])
        first = self._data(self._post('/api/v1/me/data-export'), 201)['export']
        self.assertEqual((first['state'], first['download_url']), ('requested', None))
        again = self._data(self._post('/api/v1/me/data-export'))['export']
        self.assertEqual(again['id'], first['id'], 'One at a time: the same request comes back.')

        self.env['bxi.data.export.request']._cron_bxi_data_exports()
        ready = self._data(self._get('/api/v1/me/data-export'))['export']
        self.assertEqual(ready['state'], 'ready')
        self.assertTrue(ready['download_url'] and ready['expires_at'] and ready['size'])
        archive = self._zip(ready['download_url'])
        names = archive.namelist()
        folder = 'students/%s-Asha-Privacy/' % self.student.id
        for name in ('account.json', 'contact.json', 'notifications.json', 'support_tickets.json', 'README.txt',
                     folder + 'profile.json', folder + 'attendance.json', folder + 'documents.json'):
            self.assertIn(name, names)
        account = json.loads(archive.read('account.json'))
        self.assertEqual((account['login'], account['roles']), ('ap_student', ['student']))
        self.assertEqual(json.loads(archive.read(folder + 'profile.json'))['gr_no'], 'AP-001')
        documents = {d['name']: d for d in json.loads(archive.read(folder + 'documents.json'))}
        self.assertTrue(documents['marksheet.pdf']['included'])
        self.assertFalse(documents['aadhaar.pdf']['included'], 'Identity papers are listed, not copied.')
        self.assertEqual([n for n in names if n.startswith(folder + 'documents/')],
                         [folder + 'documents/%s-marksheet.pdf' % self.student.bxi_marksheet_ids.id])
        self.assertEqual(archive.read(folder + 'documents/%s-marksheet.pdf' % self.student.bxi_marksheet_ids.id), PDF)
        self.assertEqual(self.Notification.search([('category', '=', 'data_export')]).user_id, self.student_user)

        # Wrong token, then a new request too soon.
        self._error(self.url_open('/api/v1/me/data-export/file?token=nope'), 403, 'invalid_link')
        self._error(self.url_open('/api/v1/me/data-export/file'), 403, 'invalid_link')
        self.assertEqual(self._data(self._post('/api/v1/me/data-export'))['export']['id'], first['id'])

        # Expiry: the link stops, the cron removes the file.
        export = self.env['bxi.data.export.request'].browse(first['id'])
        export.expires_at = fields.Datetime.now() - timedelta(minutes=1)
        self.assertEqual(self._data(self._get('/api/v1/me/data-export'))['export']['state'], 'expired')
        self._error(self.url_open(ready['download_url']), 403, 'link_expired')
        attachment = export.attachment_id
        self.env['bxi.data.export.request']._cron_bxi_data_exports()
        self.assertEqual(export.state, 'expired')
        self.assertFalse(attachment.exists())
        self._error(self._post('/api/v1/me/data-export'), 429, 'too_soon')
        self.env.cr.execute("UPDATE bxi_data_export_request SET create_date = create_date - interval '2 days' "
                            "WHERE id = %s", [export.id])
        export.invalidate_recordset(['create_date'])
        self._data(self._post('/api/v1/me/data-export'), 201)

    def test_parent_export_has_the_child(self):
        self._data(self._post('/api/v1/me/data-export', login='ap_parent', password='ParentPass1!'), 201)
        self.env['bxi.data.export.request']._cron_bxi_data_exports()
        export = self._data(self._get('/api/v1/me/data-export', 'ap_parent', 'ParentPass1!'))['export']
        names = self._zip(export['download_url']).namelist()
        self.assertIn('parent.json', names)
        self.assertIn('students/%s-Asha-Privacy/profile.json' % self.student.id, names)
        # The student's own request is not the parent's.
        self.assertIsNone(self._data(self._get('/api/v1/me/data-export'))['export'])

    # -- Delete Account ---------------------------------------------------------------

    def test_delete_account_flow(self):
        url = '/api/v1/me/account/deletion-request'
        self._error(self._post(url, {}), 400, 'missing_password')
        self._error(self._post(url, {'password': 'wrong'}), 400, 'invalid_password')
        self._error(self._post(url, {'password': 'StudentPass1!', 'reason': 5}), 400, 'invalid_reason')
        created = self._data(self._post(url, {'password': 'StudentPass1!', 'reason': 'Leaving the school'}), 201)
        self.assertEqual((created['request']['state'], created['request']['reason']), ('pending', 'Leaving the school'))
        office_note = self.Notification.search([('category', '=', 'account_deletion')])
        self.assertIn(self.office_user, office_note.user_id)
        self.assertNotIn(self.student_user, office_note.user_id)
        self._error(self._post(url, {'password': 'StudentPass1!'}), 409, 'already_requested')

        # Cancelled by the student, asked again, rejected by the office.
        self.assertEqual(self._data(self._post(url + '/cancel'))['request']['state'], 'cancelled')
        self._error(self._post(url + '/cancel'), 404, 'not_found')
        second = self._data(self._post(url, {'password': 'StudentPass1!'}), 201)['request']
        office = self._headers('ap_office', 'OfficePass1!')
        listed = self._data(self.url_open('/api/v1/admin/account-deletion-requests?state=pending', headers=office))
        self.assertEqual([(r['id'], r['user']['login'], r['roles']) for r in listed['requests']],
                         [(second['id'], 'ap_student', 'student')])
        self._error(self._get('/api/v1/admin/account-deletion-requests'), 403, 'forbidden')
        self._error(self._post('/api/v1/admin/account-deletion-requests/%s/approve' % second['id']), 403,
                    'forbidden')
        rejected = self._data(self._post('/api/v1/admin/account-deletion-requests/%s/reject' % second['id'],
                                         {'note': 'Fees are still open.'}, headers=office))['request']
        self.assertEqual((rejected['state'], rejected['decided_by']['name']), ('rejected', self.office_user.name))
        told = self.Notification.search([('category', '=', 'account_deletion'), ('user_id', '=', self.student_user.id)])
        self.assertEqual(told.body, 'Fees are still open.')
        self._error(self._post('/api/v1/admin/account-deletion-requests/%s/approve' % second['id'], headers=office),
                    409, 'already_decided')

        # Approved: the login and its app data go, the school's records stay.
        student_headers = self._headers('ap_student', 'StudentPass1!')
        self.env['bxi.api.device'].sudo()._register_device(self.student_user, 'ap-fcm-token')
        self.student_user.write({'bxi_privacy_analytics': True, 'bxi_app_theme': 'dark'})
        self.student_user._bxi_set_notification_switches({'grade_updates': False})
        third = self._data(self._post(url, {'password': 'StudentPass1!'}, headers=student_headers), 201)['request']
        approved = self._data(self._post('/api/v1/admin/account-deletion-requests/%s/approve' % third['id'],
                                         headers=office))['request']
        self.assertEqual((approved['state'], approved['user']['active']), ('approved', False))
        self.assertFalse(self.student_user.active)
        self.assertEqual(self.url_open('/api/v1/me/profile', headers=student_headers).status_code, 401)
        self.assertFalse(self.env['bxi.api.device'].sudo().with_context(active_test=False).search(
            [('user_id', '=', self.student_user.id)]))
        self.assertFalse(self.student_user.bxi_privacy_analytics or self.student_user.bxi_muted_notification_categories)
        self.assertEqual(self.student_user.bxi_app_theme, 'auto')
        self.assertTrue(self.student.exists() and self.student.gr_no == 'AP-001')

    def test_admin_account_is_not_closed_from_the_app(self):
        mail_new_test_user(self.env, login='ap_admin', password='AdminPass1!', groups='base.group_user,base.group_system')
        self._error(self._post('/api/v1/me/account/deletion-request', {'password': 'AdminPass1!'},
                               login='ap_admin', password='AdminPass1!'), 403, 'forbidden')

    def test_office_backend_buttons(self):
        Deletion = self.env['bxi.account.deletion.request']
        request = Deletion._bxi_request(self.teacher_user, 'Moving away')
        self.assertIn('teacher', request.roles)
        request.with_user(self.office_user).action_reject()
        self.assertEqual((request.state, request.decided_by_id), ('rejected', self.office_user))
        with self.assertRaises(Exception):
            request.action_approve()
