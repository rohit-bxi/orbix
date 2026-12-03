# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
import base64
import hashlib
import secrets
from datetime import timedelta

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError
from odoo.tools.mimetypes import guess_mimetype

from .document_checks import ALLOWED_MIMETYPES, analyse

STUDENT_DOCUMENT_TYPES = [
    ('transcript', 'Academic Transcript'),
    ('marksheet', 'Marksheet / Score Report'),
    ('id_proof', 'Government ID'),
    ('birth_certificate', 'Birth Certificate'),
    ('transfer_certificate', 'Transfer Certificate'),
    ('certificate', 'Certificate'),
    ('other', 'Other'),
]
STATES = [
    ('processing', 'Processing'),
    ('needs_review', 'Needs Review'),
    ('verified', 'Verified'),
    ('rejected', 'Rejected'),
]


class BxiStudentDocument(models.Model):
    """A document a family uploaded. The automatic checks only sort it:
    nothing found -> Processing (waiting for the school), something odd ->
    Needs Review. Only a person makes it Verified."""
    _name = 'bxi.student.document'
    _description = 'Student Document'
    _inherit = ['mail.thread']
    _order = 'create_date desc, id desc'

    name = fields.Char(string='File Name', required=True)
    student_id = fields.Many2one('op.student', string='Student', required=True, index=True, ondelete='cascade')
    doc_type = fields.Selection(STUDENT_DOCUMENT_TYPES, string='Type', required=True, default='other', tracking=True)
    type_detected = fields.Boolean(string='Type Found Automatically', readonly=True)
    file = fields.Binary(attachment=True, required=True)
    mimetype = fields.Char(readonly=True)
    file_size = fields.Integer(readonly=True)
    page_count = fields.Integer(string='Pages', readonly=True)
    checksum = fields.Char(readonly=True, index=True)
    uploaded_by = fields.Many2one('res.users', readonly=True, default=lambda self: self.env.user)
    uploaded_at = fields.Datetime(readonly=True, default=fields.Datetime.now)
    state = fields.Selection(STATES, default='processing', required=True, readonly=True, tracking=True, copy=False)
    check_ids = fields.One2many('bxi.student.document.check', 'document_id', string='Automatic Checks')
    text_found = fields.Boolean(string='Text Readable', readonly=True)
    name_found = fields.Boolean(string='Name Found', readonly=True)
    birth_date_found = fields.Boolean(readonly=True)
    # For the school only: the family must not learn of other families' files.
    shared_with_other = fields.Boolean(
        string='Same File for Another Student', readonly=True,
        help='The very same file was uploaded for another student too.')
    review_note = fields.Text(string='Message to the Family', tracking=True, copy=False)
    reviewed_by = fields.Many2one('res.users', readonly=True, copy=False)
    reviewed_at = fields.Datetime(readonly=True, copy=False)
    share_ids = fields.One2many('bxi.student.document.share', 'document_id')
    company_id = fields.Many2one('res.company', default=lambda self: self.env.company)

    _unique_file = models.UniqueIndex('(student_id, checksum)', 'This file was already uploaded for the student.')

    # -- file -----------------------------------------------------------------------

    @api.model
    def _file_vals(self, data):
        content = base64.b64decode(data or b'')
        mimetype = guess_mimetype(content) if content else False
        if mimetype not in ALLOWED_MIMETYPES:
            raise ValidationError(_('Send a PDF, JPG, PNG or DOCX file.'))
        return {'mimetype': mimetype, 'file_size': len(content), 'checksum': hashlib.sha256(content).hexdigest()}

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            vals.update(self._file_vals(vals.get('file')))
        documents = super().create(vals_list)
        for document, vals in zip(documents, vals_list):
            document._run_checks(base64.b64decode(vals['file']), detect='doc_type' not in vals)
        return documents

    def write(self, vals):
        if not vals.get('file'):
            return super().write(vals)
        for document in self:
            if document.state == 'verified':
                raise UserError(_('A verified document cannot be replaced.'))
        vals = dict(vals, **self._file_vals(vals['file']))
        vals.update({'uploaded_by': self.env.uid, 'uploaded_at': fields.Datetime.now(), 'review_note': False,
                     'reviewed_by': False, 'reviewed_at': False})
        res = super().write(vals)
        for document in self:
            document._run_checks(base64.b64decode(vals['file']), detect=False)
        return res

    def _run_checks(self, content, detect):
        self.ensure_one()
        student = self.student_id.sudo()
        found = analyse(content, self.mimetype, self.name, [student.first_name or student.name, student.last_name],
                        student.birth_date)
        checks = list(found['checks'])
        shared = bool(self.sudo().search_count([
            ('checksum', '=', self.checksum), ('student_id', '!=', student.id)], limit=1))
        if shared:
            checks.append({'code': 'manual', 'name': 'Manual check', 'result': 'warn',
                           'detail': 'The school needs to look at this file.'})
        vals = {
            'page_count': found['pages'], 'text_found': found['text_found'], 'name_found': bool(found['name_found']),
            'birth_date_found': bool(found['birth_date_found']), 'shared_with_other': shared,
            'state': 'needs_review' if any(c['result'] == 'warn' for c in checks) else 'processing',
            'check_ids': [(5, 0, 0)] + [(0, 0, c) for c in checks],
        }
        if detect:
            vals['type_detected'] = bool(found['doc_type'])
            vals['doc_type'] = found['doc_type'] or 'other'
        self.write(vals)

    # -- the school decides -----------------------------------------------------------

    def _review(self, state, note_required=False):
        for document in self:
            if note_required and not (document.review_note or '').strip():
                raise UserError(_('Write a message to the family first: what is wrong with the document?'))
        self.write({'state': state, 'reviewed_by': self.env.uid, 'reviewed_at': fields.Datetime.now()})

    def action_verify(self):
        self._review('verified')

    def action_ask_better(self):
        self._review('needs_review', note_required=True)

    def action_reject(self):
        self._review('rejected', note_required=True)

    def action_reopen(self):
        self.write({'state': 'processing', 'reviewed_by': False, 'reviewed_at': False})

    # -- share links ------------------------------------------------------------------

    def _share(self, days):
        """A new link's secret. Only its hash is kept."""
        self.ensure_one()
        token = secrets.token_urlsafe(32)
        share = self.env['bxi.student.document.share'].create({
            'document_id': self.id, 'token_hash': self._token_hash(token),
            'expires_at': fields.Datetime.now() + timedelta(days=days)})
        return token, share

    @api.model
    def _token_hash(self, token):
        return hashlib.sha256(token.encode()).hexdigest()

    @api.model
    def _from_share(self, token):
        """The document behind a live link, or empty: an expired link, or a
        document that is no longer verified, opens nothing."""
        share = self.env['bxi.student.document.share'].sudo().search([
            ('token_hash', '=', self._token_hash(token or '')), ('expires_at', '>', fields.Datetime.now())], limit=1)
        return share.document_id.filtered(lambda d: d.state == 'verified')


class BxiStudentDocumentCheck(models.Model):
    _name = 'bxi.student.document.check'
    _description = 'Student Document Check'
    _order = 'id'

    document_id = fields.Many2one('bxi.student.document', required=True, index=True, ondelete='cascade')
    code = fields.Char(required=True)
    name = fields.Char(string='Check', required=True)
    result = fields.Selection([('pass', 'Passed'), ('warn', 'Look at this'), ('skip', 'Not checked')], required=True)
    detail = fields.Char()


class BxiStudentDocumentShare(models.Model):
    _name = 'bxi.student.document.share'
    _description = 'Student Document Share Link'
    _order = 'id desc'

    document_id = fields.Many2one('bxi.student.document', required=True, index=True, ondelete='cascade')
    token_hash = fields.Char(required=True, index=True)
    expires_at = fields.Datetime(required=True)


class OpStudent(models.Model):
    _inherit = 'op.student'

    bxi_document_ids = fields.One2many('bxi.student.document', 'student_id', string='Uploaded Documents',
                                       groups='openeducat_core.group_op_back_office_admin')
