# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""The code emailed to someone registering for a demo, to prove the
address is theirs. Only a hash is stored; the mail is not kept."""
import hashlib
import logging
import secrets
from datetime import timedelta

from odoo import api, fields, models
from odoo.fields import Command

_logger = logging.getLogger(__name__)

CODE_MINUTES = 10
MAX_ATTEMPTS = 5
RESEND_SECONDS = 60
MAX_PER_HOUR = 5
# A verified code may be used to register for this long.
VERIFIED_MINUTES = 30


def _hash(code):
    return hashlib.sha256((code or '').encode()).hexdigest()


class BxiDemoEmailCode(models.Model):
    _name = 'bxi.demo.email.code'
    _description = 'Demo Registration Email Code'
    _order = 'create_date desc, id desc'

    email = fields.Char(required=True, index=True)
    code_hash = fields.Char(required=True)
    expires_at = fields.Datetime(required=True)
    attempts = fields.Integer(default=0)
    verified_at = fields.Datetime()
    used = fields.Boolean(help='Spent on a registration.')

    @api.model
    def _bxi_sender(self):
        return self.env['bxi.otp.request']._bxi_email_sender(self.env.company) \
            if 'bxi.otp.request' in self.env else (self.env.company.email_formatted or False)

    @api.model
    def _bxi_request(self, email):
        """Email a new code to `email`. Returns 'sent', 'throttled' (the
        last code is still the one to use) or 'failed'."""
        email = email.strip().lower()
        now = fields.Datetime.now()
        recent = self.sudo().search([('email', '=', email), ('create_date', '>=', now - timedelta(hours=1))])
        if len(recent) >= MAX_PER_HOUR or (recent and recent[0].create_date > now - timedelta(
                seconds=RESEND_SECONDS)):
            return 'throttled'
        code = f'{secrets.randbelow(1000000):06d}'
        self.sudo().create({'email': email, 'code_hash': _hash(code),
                            'expires_at': now + timedelta(minutes=CODE_MINUTES)})
        template = self.env.ref('bxi_demo_access.mail_template_demo_code', raise_if_not_found=False)
        if not template:
            return 'failed'
        mail_id = template.sudo().with_context(demo_code=code, demo_minutes=CODE_MINUTES).send_mail(
            self.env.company.id, email_values={
                'email_to': email, 'recipient_ids': [Command.clear()], 'email_from': self._bxi_sender(),
                'auto_delete': True})
        mail = self.env['mail.mail'].sudo().browse(mail_id)
        try:
            mail.send(raise_exception=False)
        except Exception:  # noqa: BLE001 - reported as 'failed'
            _logger.exception('Demo registration code email to %s failed.', email)
        sent = not mail.exists() or mail.state == 'sent'
        if mail.exists():
            mail.unlink()
        return 'sent' if sent else 'failed'

    @api.model
    def _bxi_verify(self, email, code):
        """Check `code` for `email`: (ok, reason). Reason: 'not_found',
        'expired', 'too_many_attempts' or 'invalid_code'."""
        otp = self.sudo().search([('email', '=', (email or '').strip().lower()), ('verified_at', '=', False),
                                  ('used', '=', False)], limit=1)
        if not otp:
            return False, 'not_found'
        if otp.expires_at < fields.Datetime.now():
            return False, 'expired'
        if otp.attempts >= MAX_ATTEMPTS:
            return False, 'too_many_attempts'
        otp.attempts += 1
        if otp.code_hash != _hash(str(code)):
            return False, 'invalid_code'
        otp.write({'verified_at': fields.Datetime.now(), 'used': True})
        return True, None

    @api.autovacuum
    def _gc_codes(self):
        self.sudo().search([('create_date', '<', fields.Datetime.now() - timedelta(days=2))]).unlink()
