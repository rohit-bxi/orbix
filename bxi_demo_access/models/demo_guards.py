# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""What a demo must not do to the school, and what the school must not
send to a demo:
- emails: nothing from inside a demo reaches a school person, and no
  school email (a notice, a fee reminder) reaches a demo person;
- app notifications: the same, both ways;
- AI: a few calls a day per demo (the AI quota is the school's);
- help tickets from a demo go to the office's Demo Leads team."""
from datetime import date

from odoo import _, api, models
from odoo.exceptions import UserError
from odoo.tools import email_normalize, email_split

from .demo_registration import int_param
from .demo_scope import HIDE_KEY, SCOPE_KEY, SCOPED_MODELS, demo_scope

DEFAULT_AI_CALLS = 5
# Emails about these always go to their recipients: the demo's own emails,
# sign-in codes and account security notices.
ACCOUNT_MODELS = {'bxi.demo.registration', 'bxi.demo.email.code', 'res.users', 'res.company', 'bxi.otp.request'}
# App notifications with no record that a demo login may still get.
GENERAL_CATEGORIES = {'app_update', 'security'}


def _plain_env(env):
    """`env` without the demo keys: to look at demo and school records alike."""
    return env(context=dict(env.context, **{SCOPE_KEY: False, HIDE_KEY: False}), su=True)


def _demo_partner_ids(env):
    """Contacts that belong to the demo: demo logins and demo people."""
    for model, fnames in (('res.users', ['bxi_demo_registration_id', 'partner_id']),
                          ('op.student', ['is_demo', 'partner_id']), ('op.faculty', ['is_demo', 'partner_id']),
                          ('op.parent', ['is_demo', 'name'])):
        env[model].flush_model(fnames)
    cr = env.cr
    cr.execute("""
        SELECT partner_id FROM res_users WHERE bxi_demo_registration_id IS NOT NULL
        UNION SELECT partner_id FROM op_student WHERE is_demo AND partner_id IS NOT NULL
        UNION SELECT partner_id FROM op_faculty WHERE is_demo AND partner_id IS NOT NULL
        UNION SELECT name FROM op_parent WHERE is_demo AND name IS NOT NULL
    """)
    return {row[0] for row in cr.fetchall()}


def _demo_emails(env):
    env['bxi.demo.registration'].flush_model(['email', 'state', 'data_purged'])
    env.cr.execute("SELECT lower(email) FROM bxi_demo_registration WHERE state IN ('pending', 'approved', "
                   "'expired', 'revoked') AND data_purged IS NOT TRUE")
    return {row[0] for row in env.cr.fetchall()}


def _record_is_demo(env, model, res_id, scope=0):
    """Whether model/res_id is a demo record (of `scope`, if given)."""
    if not model or not res_id or model not in SCOPED_MODELS or model not in env:
        return False
    record = _plain_env(env)[model].browse(res_id).exists()
    if not record or not record.is_demo:
        return False
    return not scope or record.demo_owner in (0, scope)


class MailMail(models.Model):
    _inherit = 'mail.mail'

    @api.model_create_multi
    def create(self, vals_list):
        emptied = [self._bxi_demo_filter_recipients(vals) for vals in vals_list]
        mails = super().create(vals_list)
        stopped = mails.browse([mail.id for mail, empty in zip(mails, emptied) if empty])
        if stopped:
            stopped.sudo().write({'state': 'cancel',
                                  'failure_reason': 'Not sent: demo and school emails are kept apart.'})
        return mails

    @api.model
    def _bxi_demo_filter_recipients(self, vals):
        env = self.env
        scope = demo_scope(env)
        model, res_id = vals.get('model'), vals.get('res_id')
        if vals.get('mail_message_id') and not model:
            message = _plain_env(env)['mail.message'].browse(vals['mail_message_id'])
            model, res_id = message.model, message.res_id
        if model in ACCOUNT_MODELS:
            return False
        demo_partners, demo_emails = _demo_partner_ids(env), _demo_emails(env)
        if scope:
            # From inside a demo: to demo people only.
            keep_partner = demo_partners.__contains__
            keep_email = demo_emails.__contains__
        elif _record_is_demo(env, model, res_id):
            return False
        else:
            # A school email: never to a demo person.
            keep_partner = lambda pid: pid not in demo_partners  # noqa: E731
            keep_email = lambda email: email not in demo_emails  # noqa: E731
        changed = False
        if vals.get('recipient_ids'):
            ids = self._bxi_command_ids(vals['recipient_ids'])
            kept = [pid for pid in ids if keep_partner(pid)]
            if kept != ids:
                vals['recipient_ids'] = [(6, 0, kept)]
                changed = True
        for key in ('email_to', 'email_cc'):
            if vals.get(key):
                emails = email_split(vals[key])
                kept = [e for e in emails if keep_email(email_normalize(e) or e.lower())]
                if kept != emails:
                    vals[key] = ','.join(kept)
                    changed = True
        # True: every recipient was taken out, so the mail must not go.
        return changed and not self._bxi_command_ids(vals.get('recipient_ids') or []) \
            and not vals.get('email_to') and not vals.get('email_cc')

    @staticmethod
    def _bxi_command_ids(commands):
        ids = []
        for command in commands:
            if isinstance(command, int):
                ids.append(command)
            elif command[0] == 6:
                ids = list(command[2])
            elif command[0] == 4:
                ids.append(command[1])
        return ids


class BxiNotification(models.Model):
    _inherit = 'bxi.notification'

    @api.model
    def _notify(self, users, title, body=None, category=None, record=None, push=True):
        scope = demo_scope(self.env)
        demo_of = {user.id: user.sudo().bxi_demo_registration_id.id for user in users}
        if scope:
            users = users.filtered(lambda u: demo_of[u.id] == scope)
        elif any(demo_of.values()):
            record_demo = bool(record) and record._name in SCOPED_MODELS and _record_is_demo(
                self.env, record._name, record.id)
            owner = _plain_env(self.env)[record._name].browse(record.id).demo_owner if record_demo else None

            def keep(user):
                reg = demo_of[user.id]
                if not reg:
                    return True
                if record_demo:
                    return owner in (0, reg)
                return not record and category in GENERAL_CATEGORIES
            users = users.filtered(keep)
        return super()._notify(users, title, body=body, category=category, record=record, push=push)


class BxiAiClient(models.AbstractModel):
    _inherit = 'bxi.ai.client'

    def _request(self, messages, max_tokens=2000):
        scope = demo_scope(self.env)
        if scope:
            reg = _plain_env(self.env)['bxi.demo.registration'].browse(scope)
            limit = int_param(self.env, 'ai_calls_per_day', DEFAULT_AI_CALLS)
            today = date.today()
            used = reg.ai_calls_count if reg.ai_calls_day == today else 0
            if used >= limit:
                raise UserError(_('The demo allows %s AI requests a day. Try again tomorrow.') % limit)
            reg.write({'ai_calls_day': today, 'ai_calls_count': used + 1})
        return super()._request(messages, max_tokens=max_tokens)


class HelpdeskTicket(models.Model):
    _inherit = 'helpdesk.ticket'

    @api.model_create_multi
    def create(self, vals_list):
        scope = demo_scope(self.env)
        if scope:
            team = self.env.ref('bxi_demo_access.helpdesk_team_demo_leads', raise_if_not_found=False)
            reg = _plain_env(self.env)['bxi.demo.registration'].browse(scope)
            for vals in vals_list:
                if team:
                    vals['team_id'] = team.id
                vals['name'] = '[%s] %s' % (reg.reference, vals.get('name') or _('Demo question'))
        return super().create(vals_list)

