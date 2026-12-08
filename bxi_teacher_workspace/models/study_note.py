# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""Auto Notes: notes the AI writes in a chosen style, which the teacher
approves, links to the period they taught it in, and shows to students
when they want."""
import io
import re
import zipfile
from html import unescape

from markupsafe import escape

from odoo import api, fields, models

FORMAT_STYLES = [
    ('simple', 'Simple Explanation'),
    ('exam_ready', 'Exam-Oriented Notes'),
    ('bullet', 'Bullet Summary'),
    ('concept_examples', 'Concept + Examples'),
    ('detailed', 'Detailed'),
    ('concise', 'Concise'),
    ('qa', 'Question & Answer'),
]
# What students get: the Notes Generator's "Download Format".
DOWNLOAD_FORMATS = [
    ('pdf', 'PDF (Printable)'),
    ('online', 'View Online Only'),
    ('both', 'PDF + Online View'),
]


class BxiStudyNote(models.Model):
    _inherit = 'bxi.study.note'

    bxi_source = fields.Selection([('manual', 'Written by the teacher'), ('ai', 'AI generated')],
                                  string='Source', default='manual', required=True)
    bxi_format_style = fields.Selection(FORMAT_STYLES, string='Format Style')
    bxi_instructions = fields.Text('AI Instructions')
    bxi_topic = fields.Char('Topic')
    bxi_chapter_id = fields.Many2one('bxi.syllabus.chapter', string='Syllabus Chapter', ondelete='set null')
    bxi_session_id = fields.Many2one('op.session', string='Lecture', ondelete='set null',
                                     help='The period the notes were taught in.')
    bxi_taught_on = fields.Datetime('Taught On')
    bxi_approved = fields.Boolean('Approved', copy=False, tracking=True)
    bxi_approved_by = fields.Many2one('res.users', copy=False)
    bxi_approved_on = fields.Datetime(copy=False)
    bxi_visible_to_students = fields.Boolean('Visible to Students', default=True, tracking=True)
    bxi_reference_ids = fields.Many2many('ir.attachment', 'bxi_study_note_reference_rel', 'note_id', 'attachment_id',
                                         string='Reference Material')
    bxi_download_format = fields.Selection(
        DOWNLOAD_FORMATS, string='Download Format', default='both', required=True,
        help='PDF (Printable): students get the PDF only. View Online Only: they read it in the app, no PDF. '
             'PDF + Online View: both.')
    bxi_in_library = fields.Boolean(
        'In Notes Library', default=True, copy=False, index=True,
        help='Off for notes the AI has just written and the teacher has not saved or published yet: the '
             'Notes Generator\'s Cancel throws such a draft away.')

    def _bxi_student_can_pdf(self):
        self.ensure_one()
        return self.bxi_download_format in ('pdf', 'both')

    def _bxi_student_can_read_online(self):
        self.ensure_one()
        return self.bxi_download_format in ('online', 'both')

    @api.model
    def _bxi_student_domain(self, enrollment):
        return super()._bxi_student_domain(enrollment) + [('bxi_visible_to_students', '=', True)]

    def action_bxi_approve(self):
        self.write({'bxi_approved': True, 'bxi_approved_by': self.env.user.id,
                    'bxi_approved_on': fields.Datetime.now()})

    def _bxi_docx(self):
        """The note as a Word file (bytes), built without extra libraries."""
        self.ensure_one()
        paragraphs = [('title', self.name)]
        meta = ' | '.join(filter(None, [self.subject_id.name, self.course_id.name, self.chapter or '']))
        if meta:
            paragraphs.append(('meta', meta))
        if self.summary:
            paragraphs.append(('p', self.summary))
        if self.key_points:
            paragraphs.append(('h', 'Key Points'))
            paragraphs += [('li', line.strip()) for line in self.key_points.splitlines() if line.strip()]
        paragraphs += html_paragraphs(str(self.content or ''))
        return docx_bytes(paragraphs)


def html_paragraphs(html):
    """[(kind, text)] from simple HTML: headings, list items, paragraphs and
    table rows."""
    result = []
    for match in re.finditer(r'<(h[1-6]|li|p|tr)[^>]*>(.*?)</\1>', html, re.S | re.I):
        tag = match.group(1).lower()
        inner = match.group(2)
        if tag == 'tr':
            cells = [_text(c) for c in re.findall(r'<t[hd][^>]*>(.*?)</t[hd]>', inner, re.S | re.I)]
            text = ' | '.join(c for c in cells if c)
        else:
            text = _text(inner)
        if text:
            result.append(('h' if tag.startswith('h') else 'li' if tag == 'li' else 'p', text))
    if not result and html:
        text = _text(html)
        if text:
            result.append(('p', text))
    return result


def _text(fragment):
    return re.sub(r'\s+', ' ', unescape(re.sub(r'<[^>]+>', ' ', fragment))).strip()


def docx_bytes(paragraphs):
    """A minimal .docx: [(kind, text)] where kind is title, meta, h, li or p."""
    styles = {
        'title': '<w:rPr><w:b/><w:sz w:val="36"/></w:rPr>',
        'meta': '<w:rPr><w:i/><w:color w:val="666666"/><w:sz w:val="20"/></w:rPr>',
        'h': '<w:rPr><w:b/><w:sz w:val="28"/></w:rPr>',
        'li': '',
        'p': '',
    }
    body = []
    for kind, text in paragraphs:
        value = ('• ' + text) if kind == 'li' else text
        indent = '<w:pPr><w:ind w:left="360"/></w:pPr>' if kind == 'li' else ''
        body.append('<w:p>%s<w:r>%s<w:t xml:space="preserve">%s</w:t></w:r></w:p>'
                    % (indent, styles[kind], escape(value)))
    document = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                '<w:body>%s<w:sectPr/></w:body></w:document>' % ''.join(body))
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w', zipfile.ZIP_DEFLATED) as archive:
        archive.writestr('[Content_Types].xml', (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/word/document.xml" ContentType="application/'
            'vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>'))
        archive.writestr('_rels/.rels', (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/'
            'officeDocument" Target="word/document.xml"/></Relationships>'))
        archive.writestr('word/document.xml', document)
    return buffer.getvalue()
