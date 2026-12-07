# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
import json

from odoo.tests import HttpCase, tagged

from odoo.addons.mail.tests.common import mail_new_test_user


@tagged('post_install', '-at_install')
class TestBxiTeacherSupport(HttpCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.teacher_user = mail_new_test_user(
            cls.env, login='support_teacher', groups='base.group_user', password='TeacherPass1!')
        # The seeded FAQs are tested on their own; these tests count their own.
        cls.env['bxi.faq'].search([]).active = False
        cls.env['bxi.faq'].create([
            {'question': 'How do I reset my password?', 'answer': '<p>Go to Settings.</p>', 'category': 'Account'},
            {'question': 'Where do I mark attendance?', 'answer': '<p>Attendance tab.</p>', 'category': 'Attendance'},
            {'question': 'Archived FAQ', 'answer': '<p>hidden</p>', 'active': False},
        ])

        cls.student_user = mail_new_test_user(
            cls.env, login='support_student', groups='base.group_portal', password='StudentPass1!')
        cls.student = cls.env['op.student'].create({
            'first_name': 'Support', 'last_name': 'Student', 'gr_no': 'SUP-001', 'gender': 'f',
            'user_id': cls.student_user.id,
        })

        cls.parent_user = mail_new_test_user(
            cls.env, login='support_parent', groups='base.group_portal', password='ParentPass1!')
        relationship = cls.env['op.parent.relationship'].search([], limit=1) or cls.env['op.parent.relationship'].create({
            'name': 'Guardian',
        })
        cls.parent = cls.env['op.parent'].create({
            'name': cls.env['res.partner'].create({'name': 'Support Parent', 'is_parent': True}).id,
            'relationship_id': relationship.id,
            'user_id': cls.parent_user.id,
            'student_ids': [(6, 0, [cls.student.id])],
        })

        cls.faculty = cls.env['op.faculty'].create({
            'first_name': 'Support', 'last_name': 'Teacher', 'birth_date': '1985-01-01', 'gender': 'male',
            'user_id': cls.teacher_user.id,
        })

    def _headers(self, login, password):
        resp = self.url_open('/api/v1/auth/login', json={'login': login, 'password': password})
        return {'Authorization': f'Bearer {resp.json()["data"]["token"]}'}

    def test_list_faqs_excludes_archived(self):
        resp = self.url_open('/api/v1/support/faqs', headers=self._headers('support_teacher', 'TeacherPass1!'))
        self.assertEqual(resp.status_code, 200)
        faqs = resp.json()['data']['faqs']
        self.assertEqual(len(faqs), 2)

    def test_list_faqs_filtered_by_category(self):
        resp = self.url_open(
            '/api/v1/support/faqs?category=Attendance', headers=self._headers('support_teacher', 'TeacherPass1!'))
        faqs = resp.json()['data']['faqs']
        self.assertEqual(len(faqs), 1)
        self.assertEqual(faqs[0]['category'], 'Attendance')

    def test_list_faqs_filtered_by_audience(self):
        self.env['bxi.faq'].create({
            'question': 'Parent only FAQ', 'answer': '<p>x</p>', 'audience': 'parent',
        })
        resp = self.url_open(
            '/api/v1/support/faqs?audience=parent', headers=self._headers('support_parent', 'ParentPass1!'))
        faqs = resp.json()['data']['faqs']
        # 2 'all' + the 1 parent-specific FAQ
        self.assertEqual(len(faqs), 3)
        self.assertIn('Parent only FAQ', [f['question'] for f in faqs])

    def test_create_ticket_assigns_teacher_support_team(self):
        headers = self._headers('support_teacher', 'TeacherPass1!')
        resp = self.url_open('/api/v1/support/tickets', headers=headers, json={
            'subject': 'Cannot access my timetable', 'description': 'Blank screen on load.',
        })
        self.assertEqual(resp.status_code, 200)
        ticket_id = resp.json()['data']['id']
        ticket = self.env['helpdesk.ticket'].sudo().browse(ticket_id)
        self.assertEqual(ticket.team_id, self.env.ref('bxi_teacher_support.helpdesk_team_teacher_support'))
        self.assertEqual(ticket.partner_id, self.faculty.partner_id)

    def test_create_ticket_missing_subject_rejected(self):
        resp = self.url_open('/api/v1/support/tickets', headers=self._headers('support_teacher', 'TeacherPass1!'), json={
            'description': 'no subject',
        })
        self.assertEqual(resp.status_code, 400)

    def test_create_ticket_with_category_tag(self):
        headers = self._headers('support_teacher', 'TeacherPass1!')
        tag = self.env.ref('bxi_teacher_support.tag_login_issues')
        resp = self.url_open('/api/v1/support/tickets', headers=headers, json={
            'subject': 'Cannot log in', 'category_tag_id': tag.id,
        })
        ticket = self.env['helpdesk.ticket'].sudo().browse(resp.json()['data']['id'])
        self.assertIn(tag, ticket.tag_ids)

    def test_list_tickets_only_shows_own(self):
        headers = self._headers('support_teacher', 'TeacherPass1!')
        self.url_open('/api/v1/support/tickets', headers=headers, json={'subject': 'My ticket'})

        other_user = mail_new_test_user(self.env, login='support_other', groups='base.group_user', password='OtherPass1!')
        self.env['helpdesk.ticket'].sudo().create({'name': 'Someone else ticket', 'partner_id': other_user.partner_id.id})

        resp = self.url_open('/api/v1/support/tickets', headers=headers)
        tickets = resp.json()['data']['tickets']
        self.assertTrue(all(t['name'] != 'Someone else ticket' for t in tickets))
        self.assertTrue(any(t['name'] == 'My ticket' for t in tickets))

    def test_endpoints_require_auth(self):
        self.assertEqual(self.url_open('/api/v1/support/faqs').status_code, 401)
        self.assertEqual(self.url_open('/api/v1/support/tickets').status_code, 401)

    def test_create_ticket_requires_auth(self):
        resp = self.url_open('/api/v1/support/tickets', json={'subject': 'No token'})
        self.assertEqual(resp.status_code, 401)

    def test_invalid_token_rejected(self):
        headers = {'Authorization': 'Bearer not-a-real-token'}
        resp = self.url_open('/api/v1/support/faqs', headers=headers)
        self.assertEqual(resp.status_code, 401)
        self.assertEqual(resp.json()['error']['code'], 'unauthorized')

    def test_list_faqs_unknown_category_returns_empty(self):
        resp = self.url_open(
            '/api/v1/support/faqs?category=NoSuchCategory',
            headers=self._headers('support_teacher', 'TeacherPass1!'))
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()['data']['faqs'], [])

    def test_list_faqs_ordered_by_sequence(self):
        self.env['bxi.faq'].create([
            {'question': 'Second', 'answer': '<p>b</p>', 'category': 'Order', 'sequence': 20},
            {'question': 'First', 'answer': '<p>a</p>', 'category': 'Order', 'sequence': 5},
        ])
        resp = self.url_open(
            '/api/v1/support/faqs?category=Order',
            headers=self._headers('support_teacher', 'TeacherPass1!'))
        faqs = resp.json()['data']['faqs']
        self.assertEqual([f['question'] for f in faqs], ['First', 'Second'])

    def test_create_ticket_blank_subject_rejected(self):
        headers = self._headers('support_teacher', 'TeacherPass1!')
        resp = self.url_open('/api/v1/support/tickets', headers=headers, json={
            'subject': '   ', 'description': 'whitespace only subject',
        })
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.json()['error']['code'], 'missing_subject')

    def test_create_ticket_without_description_defaults_empty(self):
        headers = self._headers('support_teacher', 'TeacherPass1!')
        resp = self.url_open('/api/v1/support/tickets', headers=headers, json={
            'subject': 'No description provided',
        })
        self.assertEqual(resp.status_code, 200)
        ticket = self.env['helpdesk.ticket'].sudo().browse(resp.json()['data']['id'])
        self.assertFalse(ticket.description)

    # -- role resolution ----------------------------------------------------

    def test_create_ticket_resolves_student_role(self):
        headers = self._headers('support_student', 'StudentPass1!')
        resp = self.url_open('/api/v1/support/tickets', headers=headers, json={'subject': 'Student issue'})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()['data']['role'], 'student')
        ticket = self.env['helpdesk.ticket'].sudo().browse(resp.json()['data']['id'])
        self.assertEqual(ticket.partner_id, self.student.partner_id)
        self.assertIn(self.env.ref('bxi_teacher_support.tag_role_student'), ticket.tag_ids)

    def test_create_ticket_resolves_parent_role(self):
        headers = self._headers('support_parent', 'ParentPass1!')
        resp = self.url_open('/api/v1/support/tickets', headers=headers, json={'subject': 'Parent issue'})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()['data']['role'], 'parent')
        ticket = self.env['helpdesk.ticket'].sudo().browse(resp.json()['data']['id'])
        self.assertEqual(ticket.partner_id, self.parent.name)
        self.assertIn(self.env.ref('bxi_teacher_support.tag_role_parent'), ticket.tag_ids)

    def test_create_ticket_resolves_teacher_role(self):
        headers = self._headers('support_teacher', 'TeacherPass1!')
        resp = self.url_open('/api/v1/support/tickets', headers=headers, json={'subject': 'Teacher issue'})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()['data']['role'], 'teacher')
        self.assertIn(
            self.env.ref('bxi_teacher_support.tag_role_teacher'),
            self.env['helpdesk.ticket'].sudo().browse(resp.json()['data']['id']).tag_ids)

    # -- ticket detail / reply -----------------------------------------------

    def test_get_ticket_returns_messages(self):
        headers = self._headers('support_student', 'StudentPass1!')
        create_resp = self.url_open('/api/v1/support/tickets', headers=headers, json={'subject': 'Need help'})
        ticket_id = create_resp.json()['data']['id']

        resp = self.url_open(f'/api/v1/support/tickets/{ticket_id}', headers=headers)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()['data']['id'], ticket_id)

    def test_get_ticket_not_owned_returns_404(self):
        headers_student = self._headers('support_student', 'StudentPass1!')
        create_resp = self.url_open('/api/v1/support/tickets', headers=headers_student, json={'subject': 'Private'})
        ticket_id = create_resp.json()['data']['id']

        headers_teacher = self._headers('support_teacher', 'TeacherPass1!')
        resp = self.url_open(f'/api/v1/support/tickets/{ticket_id}', headers=headers_teacher)
        self.assertEqual(resp.status_code, 404)

    def test_reply_ticket_posts_message(self):
        headers = self._headers('support_student', 'StudentPass1!')
        create_resp = self.url_open('/api/v1/support/tickets', headers=headers, json={'subject': 'Need help'})
        ticket_id = create_resp.json()['data']['id']

        resp = self.url_open(f'/api/v1/support/tickets/{ticket_id}/reply', headers=headers, json={'body': 'Any update?'})
        self.assertEqual(resp.status_code, 200)

        detail = self.url_open(f'/api/v1/support/tickets/{ticket_id}', headers=headers)
        bodies = [m['body'] for m in detail.json()['data']['messages']]
        self.assertTrue(any('Any update?' in b for b in bodies))

    def test_reply_rejected_for_non_owner(self):
        headers_student = self._headers('support_student', 'StudentPass1!')
        create_resp = self.url_open('/api/v1/support/tickets', headers=headers_student, json={'subject': 'Private'})
        ticket_id = create_resp.json()['data']['id']

        headers_teacher = self._headers('support_teacher', 'TeacherPass1!')
        resp = self.url_open(f'/api/v1/support/tickets/{ticket_id}/reply', headers=headers_teacher, json={'body': 'Nope'})
        self.assertEqual(resp.status_code, 404)

    def test_reply_missing_body_rejected(self):
        headers = self._headers('support_student', 'StudentPass1!')
        create_resp = self.url_open('/api/v1/support/tickets', headers=headers, json={'subject': 'Need help'})
        ticket_id = create_resp.json()['data']['id']

        resp = self.url_open(f'/api/v1/support/tickets/{ticket_id}/reply', headers=headers, json={'body': ''})
        self.assertEqual(resp.status_code, 400)

    def test_faq_search_and_support_contact(self):
        headers = self._headers('support_student', 'StudentPass1!')
        found = self.url_open('/api/v1/support/faqs?q=password', headers=headers).json()['data']['faqs']
        self.assertEqual([f['question'] for f in found], ['How do I reset my password?'])
        by_answer = self.url_open('/api/v1/support/faqs?q=attendance%20tab', headers=headers).json()['data']['faqs']
        self.assertEqual(len(by_answer), 1)

        self.env.company.write({
            'bxi_support_email': 'help@school.test', 'bxi_support_phone': '+91 80000 00000',
            'bxi_support_weekday_open': 9.0, 'bxi_support_weekday_close': 18.0,
            'bxi_support_sunday_open': 0.0, 'bxi_support_sunday_close': 0.0})
        contact = self.url_open('/api/v1/support/contact', headers=headers).json()['data']
        self.assertEqual((contact['email'], contact['phone'], contact['live_chat']),
                         ('help@school.test', '+91 80000 00000', True))
        self.assertEqual(contact['hours'][0], {'days': 'Monday - Friday', 'opens': '09:00', 'closes': '18:00',
                                               'closed': False})
        self.assertTrue(contact['hours'][2]['closed'], 'Sunday is closed.')
        self.assertIn('currently_open', contact)

    def test_support_hours_validated(self):
        from odoo.exceptions import ValidationError
        with self.assertRaises(ValidationError):
            self.env.company.write({'bxi_support_weekday_open': 18.0, 'bxi_support_weekday_close': 9.0})


@tagged('post_install', '-at_install')
class TestHelpAndSupportScreen(HttpCase):
    """Help categories, FAQs by role, guides, Live Chat and the desk's
    replies."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env['bxi.faq'].search([]).active = False
        cls.env['bxi.help.category'].search([]).active = False
        Category = cls.env['bxi.help.category']
        cls.start = Category.create({'name': 'Start Here', 'subtitle': 'Basics', 'icon': 'book', 'sequence': 1})
        cls.contact = Category.create({'name': 'Reach Us', 'action': 'contact', 'sequence': 2})
        cls.staff_only = Category.create({'name': 'Staff Room', 'audience': 'teacher', 'sequence': 3})
        guide = cls.env['ir.attachment'].create({'name': 'guide.pdf', 'raw': b'%PDF-1.4 guide'})
        Faq = cls.env['bxi.faq']
        cls.student_faq = Faq.create({'question': 'Student Q', 'answer': '<p>s</p>', 'audience': 'student',
                                      'category_id': cls.start.id, 'featured': True, 'sequence': 1,
                                      'video_url': 'https://videos.test/1', 'attachment_ids': [(6, 0, guide.ids)]})
        cls.all_faq = Faq.create({'question': 'Everyone Q', 'answer': '<p>a</p>', 'category_id': cls.start.id,
                                  'sequence': 2})
        cls.teacher_faq = Faq.create({'question': 'Teacher Q', 'answer': '<p>t</p>', 'audience': 'teacher',
                                      'category_id': cls.start.id, 'featured': True, 'sequence': 3})
        cls.guide = guide
        cls.student_user = mail_new_test_user(cls.env, login='help_student', groups='base.group_portal',
                                              password='StudentPass1!')
        cls.student = cls.env['op.student'].create({
            'first_name': 'Help', 'last_name': 'Student', 'gr_no': 'HLP-001', 'gender': 'f',
            'user_id': cls.student_user.id})
        cls.teacher_user = mail_new_test_user(cls.env, login='help_teacher', groups='base.group_user',
                                              password='TeacherPass1!')
        cls.env['op.faculty'].create({'first_name': 'Help', 'last_name': 'Teacher', 'birth_date': '1985-01-01',
                                      'gender': 'male', 'user_id': cls.teacher_user.id})
        cls.desk_user = mail_new_test_user(cls.env, login='help_desk', groups='base.group_user,helpdesk.group_helpdesk_user',
                                           password='DeskPass1!')
        cls.env.company.bxi_support_chat_enabled = True

    def _headers(self, login='help_student', password='StudentPass1!'):
        resp = self.url_open('/api/v1/auth/login', json={'login': login, 'password': password})
        return {'Authorization': f'Bearer {resp.json()["data"]["token"]}'}

    def _get(self, url, **kw):
        resp = self.url_open(url, headers=self._headers(**kw))
        self.assertEqual(resp.status_code, 200, resp.text)
        return resp.json()

    def _post(self, url, body, status=200, **kw):
        resp = self.url_open(url, headers=self._headers(**kw), json=body, method='POST')
        self.assertEqual(resp.status_code, status, resp.text)
        return resp.json()

    def test_help_categories_for_the_role(self):
        rows = self._get('/api/v1/support/help-categories')['data']['categories']
        self.assertEqual([(r['name'], r['action'], r['faq_count']) for r in rows],
                         [('Start Here', 'faqs', 2), ('Reach Us', 'contact', 0)])
        self.assertEqual((rows[0]['subtitle'], rows[0]['icon']), ('Basics', 'book'))
        teacher = self._get('/api/v1/support/help-categories', login='help_teacher',
                            password='TeacherPass1!')['data']['categories']
        self.assertEqual([(r['name'], r['faq_count']) for r in teacher],
                         [('Start Here', 2), ('Reach Us', 0), ('Staff Room', 0)])

    def test_faqs_default_to_the_callers_role(self):
        questions = [f['question'] for f in self._get('/api/v1/support/faqs')['data']['faqs']]
        self.assertEqual(questions, ['Student Q', 'Everyone Q'], 'No teacher FAQs for a student.')
        teacher = self._get('/api/v1/support/faqs', login='help_teacher', password='TeacherPass1!')['data']['faqs']
        self.assertEqual([f['question'] for f in teacher], ['Everyone Q', 'Teacher Q'])
        featured = self._get('/api/v1/support/faqs?featured=1')['data']['faqs']
        self.assertEqual([f['question'] for f in featured], ['Student Q'])
        by_card = self._get('/api/v1/support/faqs?category_id=%s' % self.start.id)
        self.assertEqual(by_card['meta']['total'], 2)
        page = self._get('/api/v1/support/faqs?limit=1&offset=1')
        self.assertEqual(([f['question'] for f in page['data']['faqs']], page['meta']['total']), (['Everyone Q'], 2))
        faq = self._get('/api/v1/support/faqs?q=Student')['data']['faqs'][0]
        self.assertEqual((faq['category'], faq['video_url'], faq['featured']),
                         ('Start Here', 'https://videos.test/1', True))
        resp = self.url_open('/api/v1/support/faqs?audience=nobody', headers=self._headers())
        self.assertEqual(resp.status_code, 400)
        resp = self.url_open('/api/v1/support/faqs?limit=x', headers=self._headers())
        self.assertEqual(resp.status_code, 400)

    def test_faq_guide_file(self):
        faq = self._get('/api/v1/support/faqs?q=Student')['data']['faqs'][0]
        self.assertEqual(faq['files'][0]['name'], 'guide.pdf')
        resp = self.url_open(faq['files'][0]['url'], headers=self._headers())
        self.assertEqual((resp.status_code, resp.content), (200, b'%PDF-1.4 guide'))
        # A teacher does not see the student FAQ, nor its file.
        resp = self.url_open(faq['files'][0]['url'], headers=self._headers('help_teacher', 'TeacherPass1!'))
        self.assertEqual(resp.status_code, 404)
        self.assertEqual(self.url_open(faq['files'][0]['url']).status_code, 401)

    def test_live_chat(self):
        started = self._post('/api/v1/support/chat', {'body': 'Hello, the app is slow'}, status=201)['data']
        chat = started['chat']
        self.assertEqual((chat['channel'], chat['is_open']), ('chat', True))
        self.assertEqual([(m['body'], m['is_mine']) for m in chat['messages']],
                         [('<p>Hello, the app is slow</p>', True)])
        again = self._post('/api/v1/support/chat', {'body': 'Still there?'})['data']['chat']
        self.assertEqual(again['id'], chat['id'], 'The open chat is used again.')
        last_id = again['messages'][-1]['id']

        ticket = self.env['helpdesk.ticket'].browse(chat['id'])
        self.assertEqual(ticket.bxi_user_id, self.student_user)
        Notification = self.env['bxi.notification'].sudo()
        ticket.with_user(self.desk_user).message_post(body='Internal: check logs', message_type='comment',
                                                      subtype_xmlid='mail.mt_note')
        self.assertFalse(Notification.search([('category', '=', 'support_reply')]), 'A note is not pushed.')
        ticket.with_user(self.desk_user).message_post(body='Please update the app', message_type='comment',
                                                      subtype_xmlid='mail.mt_comment')
        pushed = Notification.search([('category', '=', 'support_reply')])
        self.assertEqual((pushed.user_id, pushed.res_id, pushed.body),
                         (self.student_user, ticket.id, 'Please update the app'))

        new = self._get('/api/v1/support/tickets/%s/messages?after_id=%s' % (ticket.id, last_id))['data']
        self.assertEqual([(m['body'], m['is_mine']) for m in new['messages']],
                         [('<p>Please update the app</p>', False)], 'Internal notes stay hidden.')
        detail = self._get('/api/v1/support/tickets/%s' % ticket.id)['data']
        self.assertNotIn('check logs', json.dumps(detail['messages']))
        self.assertEqual(self._get('/api/v1/support/chat')['data']['chat']['id'], ticket.id)

        # A closed chat: Start Chat opens a new one.
        ticket.stage_id = self.env['helpdesk.stage'].create({'name': 'Solved Test', 'fold': True})
        self.assertIsNone(self._get('/api/v1/support/chat')['data']['chat'])
        fresh = self._post('/api/v1/support/chat', {}, status=201)['data']['chat']
        self.assertNotEqual(fresh['id'], ticket.id)

        self.env.company.bxi_support_chat_enabled = False
        resp = self.url_open('/api/v1/support/chat', headers=self._headers(), json={}, method='POST')
        self.assertEqual((resp.status_code, resp.json()['error']['code']), (403, 'live_chat_disabled'))

    def test_customer_reply_reaches_the_desk(self):
        ticket_id = self._post('/api/v1/support/tickets', {'subject': 'Email me', 'channel': 'email'})['data']['id']
        ticket = self.env['helpdesk.ticket'].browse(ticket_id)
        self.assertEqual(ticket.bxi_channel, 'email')
        self._post('/api/v1/support/tickets/%s/reply' % ticket_id, {'body': 'More details'})
        message = ticket.message_ids.filtered(lambda m: 'More details' in (m.body or ''))
        self.assertFalse(message.subtype_id.internal, 'A public message, so the desk is told.')
        self.assertFalse(self.env['bxi.notification'].sudo().search([('category', '=', 'support_reply')]),
                         "The customer's own message is not pushed back to them.")

    def test_ticket_input_checks(self):
        for body, code in (({'subject': 'x', 'channel': 'fax'}, 'invalid_channel'),
                           ({'subject': 'x', 'category_tag_id': 99999999}, 'invalid_category_tag_id'),
                           ({'subject': 'x', 'description': ['a']}, 'invalid_description'),
                           ({'subject': 5}, 'missing_subject')):
            resp = self.url_open('/api/v1/support/tickets', headers=self._headers(), json=body, method='POST')
            self.assertEqual((resp.status_code, resp.json()['error']['code']), (400, code), body)

    def test_seeded_help_content(self):
        self.assertEqual(self.env.ref('bxi_teacher_support.help_category_contact').action, 'contact')
        self.assertEqual(self.env.ref('bxi_teacher_support.faq_student_reset_password').category_id,
                         self.env.ref('bxi_teacher_support.help_category_getting_started'))
