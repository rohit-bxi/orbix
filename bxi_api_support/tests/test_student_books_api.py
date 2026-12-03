# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""A student's books and their PDFs: the list's new filters, the book
details with links, opening the links, uploading PDFs to a Smart Book and
the Digital Library download."""
import base64
from unittest.mock import patch

from odoo.tests import tagged

from odoo.addons.mail.tests.common import mail_new_test_user

from ..controllers import file_links, student_books
from .common import ApiSupportHttpCase

PDF = b'%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n'


@tagged('post_install', '-at_install')
class TestStudentBooksApi(ApiSupportHttpCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()

        def user(login, groups):
            return mail_new_test_user(cls.env, login=login, password='BooksPass1!', groups=groups)

        cls.student_user = user('sb2_student', 'base.group_portal')
        cls.other_user = user('sb2_other', 'base.group_portal')
        cls.parent_user = user('sb2_parent', 'base.group_portal')
        cls.teacher_user = user('sb2_teacher', 'base.group_user,openeducat_core.group_op_faculty')
        cls.stranger_user = user('sb2_stranger', 'base.group_user,openeducat_core.group_op_faculty')
        user('sb2_coord', 'base.group_user,bxi_academic_management.group_academic_coordinator')
        user('sb2_office', 'base.group_user,openeducat_core.group_op_back_office_admin')
        cls.course, cls.section = cls._create_class('SB29')
        cls.other_course, cls.other_section = cls._create_class('SB28')
        cls.maths = cls.env['op.subject'].create({'name': 'SB2 Mathematics', 'code': 'SB2-MATH'})
        cls.student = cls._create_student('SB2-001', first_name='Riya', user=cls.student_user)
        cls.enrollment = cls._enroll(cls.student, cls.course, cls.section)
        cls.other = cls._create_student('SB2-002', first_name='Other', user=cls.other_user)
        cls._enroll(cls.other, cls.other_course, cls.other_section)
        cls._create_parent(cls.parent_user, cls.student)
        cls.teacher = cls._create_faculty(cls.teacher_user)
        cls.section.class_teacher_id = cls.teacher
        cls._create_faculty(cls.stranger_user)
        board = cls.env['bxi.board'].create({'name': 'SB2 Board'})
        Curriculum = cls.env['bxi.curriculum']
        cls.approved = Curriculum.create({'name': 'SB2 Approved', 'board_id': board.id, 'description': 'x',
                                          'approval_status': 'approved'})
        cls.draft = Curriculum.create({'name': 'SB2 Draft', 'board_id': board.id, 'description': 'x'})
        cls.book = cls._book('SB2 Mathematics', cls.approved, cls.course, files=['Chapter 1.pdf', 'Chapter 2.pdf'])
        cls.empty = cls._book('SB2 Science', cls.approved, cls.course)
        cls.draft_book = cls._book('SB2 Draft Book', cls.draft, cls.course, files=['draft.pdf'])
        cls.other_book = cls._book('SB2 Other Class', cls.approved, cls.other_course, files=['other.pdf'])
        cls.plain = cls._book('SB2 Story Book', None, cls.course, files=['story.pdf'])

    @classmethod
    def _book(cls, name, curriculum, course, files=()):
        vals = {'name': name, 'course_ids': [(6, 0, course.ids)], 'subject_ids': [(6, 0, cls.maths.ids)]}
        if curriculum:
            vals['curriculum_id'] = curriculum.id
        else:
            vals.update({
                'author_ids': [(0, 0, {'name': 'SB2 Author'})], 'publisher_ids': [(0, 0, {'name': 'SB2 Publisher'})],
                'genre_id': cls.env['op.media.genre'].create({'name': 'SB2 Genre'}).id})
        vals['attachment_ids'] = [(0, 0, {'name': f, 'raw': PDF + f.encode(), 'mimetype': 'application/pdf'})
                                  for f in files]
        return cls.env['op.media'].create(vals)

    def _get(self, url, login='sb2_student'):
        return self.url_open(url, headers=self._headers(login, 'BooksPass1!'))

    def _data(self, resp, status=200):
        self.assertEqual(resp.status_code, status, resp.text)
        return resp.json()['data']

    def _error(self, resp, status, code):
        self.assertEqual(resp.status_code, status, resp.text)
        self.assertEqual(resp.json()['error']['code'], code)

    def _details(self, book, login='sb2_student', query=''):
        return self._get('/api/v1/student/books/%s%s' % (book.id, query), login)

    # -- list ---------------------------------------------------------------------

    def test_list(self):
        resp = self._get('/api/v1/student/books')
        data = self._data(resp)
        self.assertEqual([b['title'] for b in data['smart_books']],
                         ['SB2 Mathematics', 'SB2 Science', 'SB2 Story Book'],
                         'Approved Smart Books and class books without a curriculum.')
        row = data['smart_books'][0]
        self.assertEqual((row['pdf_count'], row['has_file'], row['classes'][0]['id']), (2, True, self.course.id))
        self.assertEqual(row['details_url'], '/api/v1/student/books/%s' % self.book.id)
        self.assertEqual(resp.json()['meta'], {'total': 3, 'limit': None, 'offset': 0})

        def ids(query):
            return [b['id'] for b in self._data(self._get('/api/v1/student/books?' + query))['smart_books']]

        self.assertEqual(ids('has_pdf=1'), [self.book.id, self.plain.id])
        self.assertEqual(ids('q=scien'), [self.empty.id])
        self.assertEqual(ids('limit=1&offset=1'), [self.empty.id])
        self.assertEqual(self._get('/api/v1/student/books?limit=1').json()['meta']['total'], 3)

    # -- details ------------------------------------------------------------------

    def test_details_and_links(self):
        self.env['bxi.reading.progress'].create({'student_id': self.student.id, 'media_id': self.book.id,
                                                 'percent': 40, 'current_page': 20, 'total_pages': 50})
        data = self._data(self._details(self.book))
        self.assertEqual((data['title'], data['progress']['percent'], data['pdf_count']), ('SB2 Mathematics', 40.0, 2))
        self.assertEqual([f['name'] for f in data['files']], ['Chapter 1.pdf', 'Chapter 2.pdf'])
        for file in data['files']:
            # No login header, as a PDF viewer would open it.
            view = self.url_open(file['view_url'])
            self.assertEqual(view.status_code, 200, view.text)
            self.assertEqual(view.content, PDF + file['name'].encode())
            self.assertEqual(view.headers['Content-Type'], 'application/pdf')
            self.assertTrue(view.headers['Content-Disposition'].startswith('inline'))
            self.assertIn('private', view.headers['Cache-Control'])
            saved = self.url_open(file['download_url'])
            self.assertTrue(saved.headers['Content-Disposition'].startswith('attachment'))
        part = self.url_open(data['files'][0]['view_url'], headers={'Range': 'bytes=0-3'})
        self.assertEqual((part.status_code, part.content), (206, b'%PDF'))

        self.assertEqual(self._data(self._details(self.empty))['files'], [], 'A book without a PDF still opens.')
        self.assertEqual(len(self._data(self._details(self.plain))['files']), 1)

    def test_who_may_see_a_book(self):
        self.assertEqual(self.url_open('/api/v1/student/books/%s' % self.book.id).status_code, 401)
        for hidden in (self.draft_book, self.other_book):
            self._error(self._details(hidden), 404, 'not_found')
        self._error(self._details(self.book, 'sb2_other'), 404, 'not_found')
        self._data(self._details(self.book, 'sb2_parent'))
        ask = '?student_id=%s' % self.student.id
        for login in ('sb2_teacher', 'sb2_coord', 'sb2_office'):
            file = self._data(self._details(self.book, login, ask))['files'][0]
            self.assertEqual(self.url_open(file['view_url']).status_code, 200, login)
        self._error(self._details(self.book, 'sb2_teacher'), 400, 'missing_student_id')
        for login in ('sb2_stranger', 'sb2_other'):
            self._error(self._details(self.book, login, ask), 403, 'forbidden')
        self.book.active = False
        self._error(self._details(self.book), 404, 'not_found')

    def test_links_cannot_be_changed_or_outlive_access(self):
        url = self._data(self._details(self.book))['files'][0]['view_url']
        first, second = self.book.attachment_ids.sorted('id')
        foreign = self.other_book.attachment_ids
        base, token = url.split('?token=')
        uid, student, expires, signature = token.split('.')
        for changed in (
                base,                                                           # no token
                base + '?token=abc',
                url[:-1] + ('0' if url[-1] != '0' else '1'),                    # signature
                url.replace('files/%s' % first.id, 'files/%s' % second.id),     # another file
                url.replace('books/%s/files/%s' % (self.book.id, first.id),
                            'books/%s/files/%s' % (self.other_book.id, foreign.id)),
                '%s?token=%s.%s.%s.%s' % (base, uid, self.other.id, expires, signature),
                '%s?token=%s.%s.%s.%s' % (base, uid, student, int(expires) + 9999, signature)):
            self._error(self.url_open(changed), 403, 'invalid_link')
        with patch.object(file_links, 'LINK_TTL', -1):
            old = self._data(self._details(self.book))['files'][0]['view_url']
        self._error(self.url_open(old), 403, 'link_expired')

        self.assertEqual(self.url_open(url).status_code, 200)
        self.approved.approval_status = 'draft'
        self._error(self.url_open(url), 404, 'not_found')
        self.approved.approval_status = 'approved'
        self.enrollment.state = 'finished'
        self._error(self.url_open(url), 404, 'not_found')
        self.enrollment.state = 'running'
        self.student_user.active = False
        self._error(self.url_open(url), 404, 'not_found')
        self.student_user.active = True
        self.book.attachment_ids = [(3, first.id)]
        self._error(self.url_open(url), 404, 'not_found')

    def test_other_file_types(self):
        self.book.attachment_ids = [
            (0, 0, {'name': 'page.html', 'raw': b'<script>1</script>', 'mimetype': 'text/html'}),
            (0, 0, {'name': 'Video lesson', 'type': 'url', 'url': 'https://example.com/lesson'})]
        files = {f['name']: f for f in self._data(self._details(self.book))['files']}
        self.assertEqual(files['Video lesson']['kind'], 'link')
        self.assertEqual(files['Video lesson']['view_url'], 'https://example.com/lesson')
        html = self.url_open(files['page.html']['view_url'])
        self.assertTrue(html.headers['Content-Disposition'].startswith('attachment'), 'Never run in the browser.')

    # -- upload -------------------------------------------------------------------

    def _upload(self, book, files, login='sb2_coord'):
        return self.url_open('/api/v1/academic/smart-books/%s/files' % book.id, files=files, method='POST',
                             headers=self._headers(login, 'BooksPass1!'))

    def test_upload(self):
        files = [('files', ('One.pdf', PDF, 'application/pdf')), ('files', ('Two', PDF + b'2', 'application/pdf'))]
        data = self._data(self._upload(self.empty, files), 201)
        self.assertEqual((data['pdf_count'], [f['name'] for f in data['files']]), (2, ['One.pdf', 'Two.pdf']))
        student = self._data(self._details(self.empty))['files']
        self.assertEqual(self.url_open(student[1]['view_url']).content, PDF + b'2')
        as_json = self.url_open(
            '/api/v1/academic/smart-books/%s/files' % self.empty.id, method='POST',
            headers=self._headers('sb2_coord', 'BooksPass1!'),
            json={'attachments': [{'name': 'Three.pdf', 'data': base64.b64encode(PDF).decode()}]})
        self.assertEqual(self._data(as_json, 201)['pdf_count'], 3, 'Earlier PDFs are kept.')

        good = [('files', ('a.pdf', PDF, 'application/pdf'))]
        self._error(self._upload(self.empty, good, 'sb2_teacher'), 403, 'forbidden')
        self._error(self._upload(self.plain, good), 404, 'not_found')
        self._error(self._upload(self.empty, [('files', ('a.pdf', b'not a pdf', 'application/pdf'))]), 400,
                    'invalid_file_type')
        self._error(self._upload(self.empty, [('files', ('a.pdf', b'', 'application/pdf'))]), 400, 'empty_file')
        with patch.object(student_books, 'MAX_BOOK_BYTES', 10):
            self._error(self._upload(self.empty, good), 413, 'file_too_large')
        self.empty.bxi_locked = True
        self._error(self._upload(self.empty, good), 409, 'smart_book_locked')
        self.assertEqual(len(self.empty.attachment_ids), 3)

    # -- website and digital library download -----------------------------------------

    def test_website_does_not_hand_out_book_pdfs(self):
        for login, status in (('sb2_other', 404), ('sb2_student', 404)):
            self.authenticate(login, 'BooksPass1!')
            resp = self.url_open('/web/content/op.media/%s/attachment_pdf' % self.book.id)
            self.assertEqual(resp.status_code, status, login)
            attachment = self.book.attachment_ids[:1]
            self.assertEqual(self.url_open('/web/content/%s' % attachment.id).status_code, status, login)
        self.assertTrue(self.book.attachment_pdf, 'Staff and the backend keep it.')

    def test_library_download_of_a_smart_book(self):
        url = '/api/v1/library/catalog/%s/file'
        for login in ('sb2_student', 'sb2_parent', 'sb2_teacher', 'sb2_coord', 'sb2_office'):
            self.assertEqual(self._get(url % self.book.id, login).status_code, 200, login)
        for login in ('sb2_other', 'sb2_stranger'):
            self._error(self._get(url % self.book.id, login), 404, 'not_found')
            self.assertEqual(self._get(url % self.plain.id, login).status_code, 200, 'An ordinary library book.')
