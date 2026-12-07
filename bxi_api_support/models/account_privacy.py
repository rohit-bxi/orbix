# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""The app's Privacy & Security settings: the Data Analytics and Location
Services switches, Download My Data (a ZIP built in the background) and
Delete Account (a request the school office approves: school records are
kept, the login and the app's personal data go)."""
import io
import json
import re
import secrets
import zipfile
from datetime import timedelta

from odoo import _, api, fields, models
from odoo.exceptions import UserError
from odoo.tools import html2plaintext

EXPORT_TTL_DAYS = 7
EXPORT_BATCH = 10
# Files put in the ZIP at most; the rest are listed only.
EXPORT_MAX_FILE_BYTES = 200 * 1024 * 1024
# Identity papers are listed, never copied into a file that leaves the school.
SENSITIVE_DOCUMENT = re.compile(r'aadhaar|pan_card|id_proof|id_document', re.I)
OFFICE_GROUPS = ('openeducat_core.group_op_back_office_admin', 'base.group_system')

STUDENT_FIELDS = (
    'name', 'first_name', 'middle_name', 'last_name', 'gender', 'birth_date', 'blood_group', 'email', 'phone',
    'mobile', 'street', 'street2', 'city', 'zip', 'state_id', 'country_id', 'nationality', 'gr_no',
    'admission_date', 'enrollment_status', 'category_id', 'religion_id',
)
ENROLLMENT_FIELDS = ('course_id', 'batch_id', 'roll_number', 'academic_years_id', 'state')
ATTENDANCE_FIELDS = ('attendance_date', 'present', 'absent', 'excused', 'late', 'remark', 'course_id', 'batch_id')
RESULT_FIELDS = ('exam_id', 'marks', 'grade', 'status')
HOMEWORK_FIELDS = ('assignment_id', 'description', 'state', 'submission_date', 'marks', 'note')
FACULTY_FIELDS = ('name', 'first_name', 'middle_name', 'last_name', 'gender', 'birth_date', 'email', 'phone',
                  'mobile', 'blood_group')
CONTACT_FIELDS = ('name', 'email', 'phone', 'street', 'street2', 'city', 'zip', 'state_id', 'country_id')


def _value(record, name):
    field = record._fields[name]
    value = record[name]
    if field.type == 'many2one':
        return value.display_name or None
    if field.type in ('one2many', 'many2many'):
        return value.mapped('display_name')
    if field.type == 'date':
        return fields.Date.to_string(value) or None
    if field.type == 'datetime':
        return fields.Datetime.to_string(value) or None
    if field.type == 'html':
        return html2plaintext(value or '') or None
    if field.type == 'boolean':
        return bool(value)
    return value if value not in (False, None) else None


def _rows(records, names):
    names = [name for name in names if name in records._fields and records._fields[name].type != 'binary']
    return [dict({'id': record.id}, **{name: _value(record, name) for name in names}) for record in records]


def _slug(text):
    return re.sub(r'[^A-Za-z0-9]+', '-', text or '').strip('-')[:60] or 'record'


class ResUsers(models.Model):
    _inherit = 'res.users'

    bxi_privacy_analytics = fields.Boolean(
        'Share App Usage Analytics', copy=False,
        help='Data Analytics switch of the app: anonymous usage data to improve the app. Off unless the user '
             'turns it on.')
    bxi_privacy_location = fields.Boolean(
        'Location Services', copy=False,
        help='Location Services switch of the app. Only the choice is kept; the phone asks its own permission.')

    def _bxi_privacy(self):
        self.ensure_one()
        return {'data_analytics': self.bxi_privacy_analytics, 'location_services': self.bxi_privacy_location}

    def _bxi_erase_app_data(self):
        """What an approved account deletion removes besides the login:
        sign-ins, devices, two-factor secret, app settings and app usage.
        Modules with more personal data of their own extend it."""
        self.ensure_one()
        env = self.env
        env['bxi.api.token'].sudo()._revoke_all_for_user(self)
        env['bxi.api.device'].sudo().with_context(active_test=False).search([('user_id', '=', self.id)]).unlink()
        env['bxi.data.export.request'].sudo().search([('user_id', '=', self.id)]).unlink()
        student = env['op.student'].sudo().search([('user_id', '=', self.id)], limit=1)
        if student and student.bxi_usage_consent:
            student._bxi_set_usage_consent(False, self)
        elif student:
            env['bxi.device.usage'].sudo().search([('student_id', '=', student.id)]).unlink()
        vals = {
            'bxi_app_theme': 'auto', 'bxi_app_offline_mode': False, 'bxi_app_auto_sync': True,
            'bxi_privacy_analytics': False, 'bxi_privacy_location': False,
        }
        if self.totp_enabled:
            vals['totp_secret'] = False
        self.sudo().write(vals)
        self.sudo()._bxi_set_muted_categories(set())

    # -- Download My Data --------------------------------------------------------

    def _bxi_export_files(self):
        """[(path in the ZIP, bytes)] of the personal data of this login and,
        for a parent, of their children."""
        self.ensure_one()
        user = self.sudo()
        env = user.env
        context = user._bxi_school_context()
        files = []

        def add_json(path, data):
            files.append((path, json.dumps(data, indent=2, ensure_ascii=False, default=str).encode()))

        add_json('account.json', {
            'name': user.name, 'login': user.login, 'language': user.lang, 'timezone': user.tz,
            'created_on': fields.Datetime.to_string(user.create_date), 'roles': user._bxi_roles(context),
            'two_factor_enabled': user.totp_enabled,
            'notification_settings': user._bxi_notification_switches(),
            'app_preferences': {'theme': user.bxi_app_theme or 'auto', 'offline_mode': user.bxi_app_offline_mode,
                                'auto_sync': user.bxi_app_auto_sync},
            'privacy': user._bxi_privacy(),
        })
        add_json('contact.json', _rows(user.partner_id, CONTACT_FIELDS)[0])
        add_json('devices.json', _rows(env['bxi.api.device'].sudo().search([('user_id', '=', user.id)]),
                                       ('device_name', 'platform', 'app_version', 'last_seen_at')))
        add_json('notifications.json', _rows(
            env['bxi.notification'].sudo().search([('user_id', '=', user.id)]),
            ('title', 'body', 'category', 'create_date', 'read_at')))
        partners = user.partner_id | context['student'].partner_id | context['parent'].name \
            | context['faculty'].partner_id
        tickets = env['helpdesk.ticket'].sudo().search([('partner_id', 'in', partners.ids)])
        add_json('support_tickets.json', [dict(row, messages=[{
            'author': message.author_id.display_name, 'date': fields.Datetime.to_string(message.date),
            'body': html2plaintext(message.body or ''),
        } for message in ticket.message_ids.filtered(
            lambda m: m.message_type in ('comment', 'email')
            and (not m.subtype_id.internal or m.author_id in partners)).sorted('id')])
            for ticket, row in zip(tickets, _rows(tickets, ('name', 'description', 'stage_id', 'create_date')))])
        if context['faculty']:
            add_json('teacher.json', _rows(context['faculty'].sudo(), FACULTY_FIELDS)[0])
        if context['parent']:
            add_json('parent.json', _rows(context['parent'].sudo(), ('name', 'mobile', 'email', 'relationship_id',
                                                                    'student_ids'))[0])
        budget = [EXPORT_MAX_FILE_BYTES]
        for student in context['students'].sudo():
            files += self._bxi_export_student(student, 'students/%s-%s/' % (student.id, _slug(student.name)), budget)
        files.append(('README.txt', _(
            'Your personal data in the school app, exported on %(date)s.\n'
            'JSON files can be opened with any text editor. Identity papers (Aadhaar, PAN, ID proofs) are '
            'listed in documents.json but not copied here: ask the school office for them.\n',
            date=fields.Date.to_string(fields.Date.today())).encode()))
        return files

    def _bxi_export_student(self, student, folder, budget):
        env = self.env
        files = []

        def add_json(name, data):
            files.append((folder + name, json.dumps(data, indent=2, ensure_ascii=False, default=str).encode()))

        def add_file(name, attachment):
            size = attachment.file_size or 0
            if size > budget[0]:
                return False
            budget[0] -= size
            files.append((folder + name, attachment.raw or b''))
            return True

        add_json('profile.json', dict(_rows(student, STUDENT_FIELDS)[0], enrollments=_rows(
            student.course_detail_ids, ENROLLMENT_FIELDS)))
        if 'op.attendance.line' in env:
            add_json('attendance.json', _rows(env['op.attendance.line'].sudo().search(
                [('student_id', '=', student.id)], order='attendance_date'), ATTENDANCE_FIELDS))
        if 'op.result.line' in env:
            add_json('results.json', _rows(env['op.result.line'].sudo().search(
                [('student_id', '=', student.id)]), RESULT_FIELDS))
        documents = []
        if 'op.assignment.sub.line' in env:
            submissions = env['op.assignment.sub.line'].sudo().search([('student_id', '=', student.id)])
            add_json('homework.json', _rows(submissions, HOMEWORK_FIELDS))
            for attachment in env['ir.attachment'].sudo().search(
                    [('res_model', '=', 'op.assignment.sub.line'), ('res_id', 'in', submissions.ids)]):
                included = add_file('homework_files/%s-%s' % (attachment.id, attachment.name), attachment)
                documents.append({'document': 'Homework file', 'name': attachment.name, 'included': included})
        for name, field in student._fields.items():
            if field.type != 'many2many' or field.comodel_name != 'ir.attachment':
                continue
            sensitive = bool(SENSITIVE_DOCUMENT.search(name))
            for attachment in student[name]:
                included = not sensitive and add_file(
                    'documents/%s-%s' % (attachment.id, attachment.name), attachment)
                documents.append({'document': field.string, 'name': attachment.name, 'included': included,
                                  'reason': 'identity paper: ask the school office' if sensitive else (
                                      None if included else 'too large for the export')})
        add_json('documents.json', documents)
        return files


class BxiDataExportRequest(models.Model):
    _name = 'bxi.data.export.request'
    _description = 'Download My Data Request'
    _order = 'id desc'

    user_id = fields.Many2one('res.users', required=True, index=True, ondelete='cascade')
    state = fields.Selection([
        ('requested', 'Requested'),
        ('ready', 'Ready'),
        ('failed', 'Failed'),
        ('expired', 'Expired'),
    ], default='requested', required=True, index=True)
    attachment_id = fields.Many2one('ir.attachment', ondelete='set null', copy=False)
    access_token = fields.Char(copy=False, groups='base.group_system')
    ready_at = fields.Datetime(readonly=True)
    expires_at = fields.Datetime(readonly=True)
    error = fields.Char(readonly=True)

    def _bxi_is_active(self):
        self.ensure_one()
        return self.state == 'requested' or (self.state == 'ready' and self.expires_at > fields.Datetime.now())

    @api.model
    def _bxi_request(self, user):
        request = self.sudo().create({'user_id': user.id})
        cron = self.env.ref('bxi_api_support.ir_cron_bxi_data_exports', raise_if_not_found=False)
        if cron:
            cron._trigger()
        return request

    def _bxi_build(self):
        for request in self.sudo():
            try:
                with self.env.cr.savepoint():
                    buffer = io.BytesIO()
                    with zipfile.ZipFile(buffer, 'w', zipfile.ZIP_DEFLATED) as archive:
                        for path, content in request.user_id._bxi_export_files():
                            archive.writestr(path, content)
                    attachment = self.env['ir.attachment'].sudo().create({
                        'name': 'my-data-%s.zip' % fields.Date.to_string(fields.Date.today()),
                        'raw': buffer.getvalue(), 'mimetype': 'application/zip',
                        'res_model': self._name, 'res_id': request.id,
                    })
                    now = fields.Datetime.now()
                    request.write({
                        'state': 'ready', 'attachment_id': attachment.id, 'ready_at': now,
                        'expires_at': now + timedelta(days=EXPORT_TTL_DAYS),
                        'access_token': secrets.token_urlsafe(32),
                    })
            except Exception as exc:  # noqa: BLE001 - one bad export must not stop the others
                request.write({'state': 'failed', 'error': str(exc)[:200]})
                continue
            self.env['bxi.notification'].sudo()._notify(
                request.user_id, _('Your data is ready'),
                _('Download it from Settings > Download My Data within %s days.', EXPORT_TTL_DAYS),
                category='data_export', record=request)

    @api.model
    def _cron_bxi_data_exports(self):
        now = fields.Datetime.now()
        old = self.sudo().search([('state', '=', 'ready'), ('expires_at', '<', now)])
        old.attachment_id.unlink()
        old.write({'state': 'expired', 'access_token': False})
        pending = self.sudo().search([('state', '=', 'requested')], order='id', limit=EXPORT_BATCH)
        pending._bxi_build()
        if len(pending) == EXPORT_BATCH:
            self.env.ref('bxi_api_support.ir_cron_bxi_data_exports')._trigger()

    def unlink(self):
        self.sudo().attachment_id.unlink()
        return super().unlink()


class BxiAccountDeletionRequest(models.Model):
    _name = 'bxi.account.deletion.request'
    _description = 'Account Deletion Request'
    _inherit = ['mail.thread']
    _order = 'id desc'

    user_id = fields.Many2one('res.users', string='Account', required=True, index=True, ondelete='cascade',
                              tracking=True)
    name = fields.Char(related='user_id.name', string='Name')
    login = fields.Char(related='user_id.login')
    roles = fields.Char(readonly=True, help='What the account is in the school when it asked.')
    reason = fields.Text()
    state = fields.Selection([
        ('pending', 'Waiting for the Office'),
        ('approved', 'Approved - Account Closed'),
        ('rejected', 'Rejected'),
        ('cancelled', 'Cancelled'),
    ], default='pending', required=True, index=True, tracking=True)
    decided_by_id = fields.Many2one('res.users', string='Decided By', readonly=True)
    decided_at = fields.Datetime(readonly=True)
    decision_note = fields.Text(help='Told to the account holder when the request is rejected.')

    @api.model
    def _bxi_office_users(self):
        groups = self.env['res.groups']
        for xmlid in OFFICE_GROUPS:
            groups |= self.env.ref(xmlid, raise_if_not_found=False) or self.env['res.groups']
        return groups.sudo().all_user_ids.filtered(lambda u: u.active and not u.share)

    @api.model
    def _bxi_request(self, user, reason):
        request = self.sudo().create({
            'user_id': user.id, 'reason': reason or False,
            'roles': ', '.join(user._bxi_roles()) or False,
        })
        self.env['bxi.notification'].sudo()._notify(
            self._bxi_office_users(), _('Account deletion request'),
            _('%s asked to delete their app account.', user.name), category='account_deletion', record=request)
        return request

    def _bxi_check_pending(self):
        for request in self:
            if request.state != 'pending':
                raise UserError(_('This request was already decided.'))

    def action_approve(self, note=None):
        """Close the account: the login is archived and its app data erased;
        the school's records of the person stay."""
        self._bxi_check_pending()
        for request in self.sudo():
            user = request.user_id.with_context(active_test=False)
            if user.has_group('base.group_system'):
                raise UserError(_('An administrator account is closed from the Odoo settings.'))
            user._bxi_erase_app_data()
            user.active = False
            request.write({'state': 'approved', 'decided_by_id': self.env.uid, 'decided_at': fields.Datetime.now(),
                           'decision_note': note or request.decision_note or False})
        return True

    def action_reject(self, note=None):
        self._bxi_check_pending()
        for request in self.sudo():
            request.write({'state': 'rejected', 'decided_by_id': self.env.uid, 'decided_at': fields.Datetime.now(),
                           'decision_note': note or request.decision_note or False})
            self.env['bxi.notification'].sudo()._notify(
                request.user_id, _('Account deletion request rejected'),
                request.decision_note or _('Contact the school office for details.'),
                category='account_deletion', record=request)
        return True

    def action_cancel(self):
        self._bxi_check_pending()
        self.sudo().write({'state': 'cancelled'})
        return True
