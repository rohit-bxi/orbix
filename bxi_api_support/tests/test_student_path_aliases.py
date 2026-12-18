# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
from odoo.tests import tagged
from odoo.addons.mail.tests.common import mail_new_test_user

from odoo.addons.bxi_api.controllers.auth import canonical_api_path

from .common import ApiSupportHttpCase

# (shared path, student-app path) of every read the student screens make.
GET_PAIRS = [
    ('/api/v1/support/help-categories', '/api/v1/student/support/help-categories'),
    ('/api/v1/support/faqs', '/api/v1/student/support/faqs'),
    ('/api/v1/support/contact', '/api/v1/student/support/contact'),
    ('/api/v1/support/topics', '/api/v1/student/support/topics'),
    ('/api/v1/support/ticket-options', '/api/v1/student/support/ticket-options'),
    ('/api/v1/support/tickets', '/api/v1/student/support/tickets'),
    ('/api/v1/support/chat', '/api/v1/student/support/chat'),
    ('/api/v1/library/digital', '/api/v1/student/library/digital'),
    ('/api/v1/library/catalog?q=Spa', '/api/v1/student/library/catalog?q=Spa'),
    ('/api/v1/library/reading-list', '/api/v1/student/library/reading-list'),
    ('/api/v1/library/my-loans', '/api/v1/student/library/my-loans'),
    ('/api/v1/library/history', '/api/v1/student/library/history'),
    ('/api/v1/me/profile', '/api/v1/student/settings/profile'),
    ('/api/v1/me/preferences', '/api/v1/student/settings/preferences'),
    ('/api/v1/me/data-export', '/api/v1/student/settings/data-export'),
    ('/api/v1/me/account/deletion-request', '/api/v1/student/settings/account/deletion-request'),
    ('/api/v1/auth/2fa', '/api/v1/student/settings/2fa'),
]


@tagged('post_install', '-at_install')
class TestStudentPathAliases(ApiSupportHttpCase):
    """The student app's own paths for Help & Support, Settings and the
    Digital Library answer exactly like the shared paths."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.student_user = mail_new_test_user(cls.env, login='spa_student', password='StudentPass1!',
                                              groups='base.group_portal')
        cls.course, cls.section = cls._create_class('SPA9')
        cls.student = cls._create_student('SPA-001', first_name='Spa', last_name='Learner', user=cls.student_user)
        cls._enroll(cls.student, cls.course, cls.section)
        genre = cls.env['op.media.genre'].create({'name': 'Spa Genre'})
        cls.book = cls.env['op.media'].create({
            'name': 'Spa Space Atlas', 'genre_id': genre.id,
            'author_ids': [(0, 0, {'name': 'Spa Author'})], 'publisher_ids': [(0, 0, {'name': 'Spa Publisher'})]})

    def setUp(self):
        super().setUp()
        self.headers = self._headers('spa_student', 'StudentPass1!')

    def _json(self, method, path, body=None, headers=None):
        headers = headers or self.headers
        resp = self.url_open(path, json=body, headers=headers, method='POST') if method == 'POST' \
            else self.url_open(path, headers=headers)
        return resp.status_code, resp.json() if 'json' in resp.headers.get('Content-Type', '') else None

    def test_canonical_api_path(self):
        cases = {
            '/api/v1/student/support/faqs': '/api/v1/support/faqs',
            '/api/v1/student/support/tickets/7/reply/': '/api/v1/support/tickets/7/reply',
            '/api/v1/student/library/catalog/3/file': '/api/v1/library/catalog/3/file',
            '/api/v1/student/settings/sessions/4/revoke': '/api/v1/auth/sessions/4/revoke',
            '/api/v1/student/settings/password/change': '/api/v1/auth/password/change',
            '/api/v1/student/settings/2fa/setup': '/api/v1/auth/2fa/setup',
            '/api/v1/student/settings/preferences': '/api/v1/me/preferences',
            '/api/v1/student/notes': '/api/v1/student/notes',
            '/api/v1/student/settingsx': '/api/v1/student/settingsx',
            '/api/v1/support/faqs': '/api/v1/support/faqs',
        }
        for path, shared in cases.items():
            self.assertEqual(canonical_api_path(path), shared, path)

    def test_reads_answer_like_the_shared_path(self):
        for shared, alias in GET_PAIRS:
            s1, d1 = self._json('GET', shared)
            s2, d2 = self._json('GET', alias)
            # The same answer, whatever it is (a student without a library
            # card gets the same 400 from both paths of My Loans).
            self.assertEqual((s2, d2), (s1, d1), alias)
            if 'loans' not in shared and 'history' not in shared:
                self.assertEqual(s1, 200, shared)
        s1, d1 = self._json('GET', '/api/v1/auth/sessions')
        s2, d2 = self._json('GET', '/api/v1/student/settings/sessions')
        self.assertEqual((s1, s2), (200, 200))
        self.assertEqual(len(d1['data']['sessions']), len(d2['data']['sessions']))
        s1, d1 = self._json('GET', f'/api/v1/library/catalog/{self.book.id}')
        s2, d2 = self._json('GET', f'/api/v1/student/library/catalog/{self.book.id}')
        self.assertEqual((s2, d2), (s1, d1))
        self.assertEqual(s1, 200)

    def test_changes_through_the_student_paths(self):
        # Settings: preferences saved through one path show through the other.
        status, data = self._json('POST', '/api/v1/student/settings/preferences',
                                  {'privacy': {'data_analytics': True}})
        self.assertEqual(status, 200, data)
        status, data = self._json('GET', '/api/v1/me/preferences')
        self.assertTrue(data['data']['privacy']['data_analytics'])
        # Digital Library: the reading list.
        status, data = self._json('POST', f'/api/v1/student/library/reading-list/{self.book.id}', {})
        self.assertEqual(status, 200, data)
        status, data = self._json('GET', '/api/v1/library/reading-list')
        self.assertIn(self.book.id, [b['id'] for b in data['data']['books']])
        # Help & Support: a ticket raised and answered through the student paths.
        status, data = self._json('POST', '/api/v1/student/support/tickets',
                                  {'subject': 'Spa cannot open notes', 'description': 'The notes screen is blank.'})
        self.assertIn(status, (200, 201), data)
        ticket_id = data['data']['id']
        status, data = self._json('GET', '/api/v1/support/tickets')
        self.assertIn(ticket_id, [t['id'] for t in data['data']['tickets']])
        status, data = self._json('POST', f'/api/v1/student/support/tickets/{ticket_id}/reply',
                                  {'body': 'Still blank today.'})
        self.assertIn(status, (200, 201), data)
        status, data = self._json('GET', f'/api/v1/student/support/tickets/{ticket_id}/messages')
        self.assertEqual(status, 200, data)

    def test_one_time_password_gate_uses_the_shared_path(self):
        user = mail_new_test_user(self.env, login='spa_new', password='Placeholder1!', groups='base.group_portal')
        self._create_student('SPA-002', first_name='Spa', last_name='Newcomer', user=user)
        password = user._bxi_set_temporary_password()
        headers = self._headers('spa_new', password)
        status, data = self._json('GET', '/api/v1/student/settings/profile', headers=headers)
        self.assertEqual((status, data['error']['code']), (403, 'password_change_required'))
        status, data = self._json('POST', '/api/v1/student/settings/password/change',
                                  {'old_password': password, 'new_password': 'MyOwnPass#2026'}, headers=headers)
        self.assertEqual(status, 200, data)
        status, data = self._json('GET', '/api/v1/student/settings/profile', headers=headers)
        self.assertEqual(status, 200, data)

    def test_needs_a_login(self):
        for _shared, alias in GET_PAIRS:
            resp = self.url_open(alias)
            self.assertEqual(resp.status_code, 401, alias)
