# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""Broken data sent to a save route is the sender's mistake: the answer is a
JSON error, never a server error."""
import re

from odoo.tests import HttpCase, tagged

NO_RECORD = 999999999
# Ends the session the test is using.
SKIP = ('/api/v1/auth/logout',)


@tagged('post_install', '-at_install')
class TestBadBodies(HttpCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.admin = cls.env.ref('base.user_admin')
        cls.admin.bxi_must_change_password = False

    def _paths(self):
        paths = set()
        for rule in self.env['ir.http'].routing_map().iter_rules():
            if not rule.rule.startswith('/api/v1/') or 'POST' not in rule.methods or rule.rule in SKIP:
                continue
            path = re.sub(r'<any\("([^"]+)"[^>]*>', r'\1', rule.rule)
            path = re.sub(r'<int:\w+>', str(NO_RECORD), path)
            paths.add(re.sub(r'<[^>]+>', 'x', path))
        return sorted(paths)

    def _post(self, path, body, token=None):
        headers = {'Content-Type': 'application/json'}
        if token:
            headers['Authorization'] = 'Bearer %s' % token
        # method: an empty body would make it a GET.
        return self.url_open(path, data=body, headers=headers, method='POST')

    def test_every_save_route(self):
        paths = self._paths()
        self.assertGreater(len(paths), 100)
        for path in paths:
            for body in (b'{bad', b'[1]', b'"text"', b'5', b''):
                # A fresh session each time: some routes end or limit one.
                token = self.env['bxi.api.token']._issue_for_user(self.admin)
                with self.subTest(path=path, body=body):
                    resp = self._post(path, body, token)
                    self.assertLess(resp.status_code, 500)
                    self.assertIn('application/json', resp.headers['Content-Type'])

    def test_answers(self):
        for body, code in ((b'{bad', 'invalid_json'), (b'[1]', 'invalid_payload'), (b'5', 'invalid_payload'),
                           (b'', 'missing_credentials'), (b'null', 'missing_credentials')):
            resp = self._post('/api/v1/auth/login', body)
            self.assertEqual((resp.status_code, resp.json()['error']['code']), (400, code), body)

    def test_browser_can_read_the_error(self):
        resp = self.url_open('/api/v1/auth/login', data=b'{bad', headers={
            'Content-Type': 'application/json', 'Origin': 'https://portal.example.com'})
        self.assertEqual((resp.status_code, resp.headers.get('Access-Control-Allow-Origin')), (400, '*'))

    def test_bad_attachments(self):
        token = self.env['bxi.api.token']._issue_for_user(self.admin)
        for attachments in (b'5', b'[5]', b'[{"data": [1]}]', b'[{"data": {"a": 1}}]'):
            resp = self._post('/api/v1/student/documents', b'{"attachments": %s}' % attachments, token)
            self.assertEqual((resp.status_code, resp.json()['error']['code']), (400, 'invalid_attachment'), attachments)
