# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""The Orbix app's latest / minimum version per store (Settings > Orbix
Notifications), the "App Update Available" notification sent to phones
on an older version, and the office's "Send App Notification" action
(the Notifications screen's System tab)."""
import re

from odoo import _, api, fields, models
from odoo.exceptions import UserError

STORE_PLATFORMS = ('android', 'ios')
PARAM = 'bxi_notification_gateway.app_%s_%s'  # (latest|minimum|store_url, platform)
APP_UPDATE_CATEGORY = 'app_update'
SYSTEM_CATEGORY = 'system'


def version_tuple(text):
    """'2.10.1-beta' -> (2, 10, 1); None for no digits at all."""
    numbers = re.findall(r'\d+', text or '')
    return tuple(int(n) for n in numbers[:4]) or None


def is_older(version, than):
    mine, other = version_tuple(version), version_tuple(than)
    if not mine or not other:
        return False
    width = max(len(mine), len(other))
    return mine + (0,) * (width - len(mine)) < other + (0,) * (width - len(other))


def app_version_info(env, platform):
    get = env['ir.config_parameter'].sudo().get_param
    return {
        'latest': get(PARAM % ('latest', platform)) or None,
        'minimum': get(PARAM % ('minimum', platform)) or None,
        'store_url': get(PARAM % ('store_url', platform)) or None,
        'message': get('bxi_notification_gateway.app_update_message') or None,
    }


class BxiApiDevice(models.Model):
    _inherit = 'bxi.api.device'

    @api.model
    def _bxi_notify_outdated(self, platform, latest):
        """Tell the users of phones on `platform` that report a version
        older than `latest`: once per user and version."""
        devices = self.sudo().search([('platform', '=', platform), ('app_version', '!=', False)])
        users = devices.filtered(lambda d: is_older(d.app_version, latest)).user_id.filtered('active')
        title = _('App Update Available')
        Notification = self.env['bxi.notification'].sudo()
        already = Notification.search([('category', '=', APP_UPDATE_CATEGORY), ('user_id', 'in', users.ids),
                                       ('body', 'ilike', 'v%s ' % latest)]).user_id
        users -= already
        message = self.env['ir.config_parameter'].sudo().get_param('bxi_notification_gateway.app_update_message')
        body = _('Orbix v%(version)s is available. %(message)s', version=latest,
                 message=message or _('Update now for new features, fixes and the best experience.'))
        return Notification._notify(users, title, body, category=APP_UPDATE_CATEGORY)


class ResConfigSettings(models.TransientModel):
    _inherit = 'res.config.settings'

    bxi_app_latest_android = fields.Char(
        'Latest Android version', config_parameter=PARAM % ('latest', 'android'),
        help='Phones on an older version get an "App Update Available" notification when this changes.')
    bxi_app_minimum_android = fields.Char(
        'Minimum Android version', config_parameter=PARAM % ('minimum', 'android'),
        help='Older versions are asked to update before they can go on.')
    bxi_app_store_url_android = fields.Char('Play Store link', config_parameter=PARAM % ('store_url', 'android'))
    bxi_app_latest_ios = fields.Char(
        'Latest iOS version', config_parameter=PARAM % ('latest', 'ios'),
        help='Phones on an older version get an "App Update Available" notification when this changes.')
    bxi_app_minimum_ios = fields.Char(
        'Minimum iOS version', config_parameter=PARAM % ('minimum', 'ios'),
        help='Older versions are asked to update before they can go on.')
    bxi_app_store_url_ios = fields.Char('App Store link', config_parameter=PARAM % ('store_url', 'ios'))
    bxi_app_update_message = fields.Char(
        'Update message', config_parameter='bxi_notification_gateway.app_update_message',
        help='What is new, e.g. "New features and bug fixes." Shown in the update notification.')

    def set_values(self):
        get = self.env['ir.config_parameter'].sudo().get_param
        before = {platform: get(PARAM % ('latest', platform)) for platform in STORE_PLATFORMS}
        super().set_values()
        for platform in STORE_PLATFORMS:
            latest = (self['bxi_app_latest_%s' % platform] or '').strip()
            if latest and latest != (before[platform] or '') and version_tuple(latest):
                self.env['bxi.api.device']._bxi_notify_outdated(platform, latest)


class BxiAppNotificationWizard(models.TransientModel):
    _name = 'bxi.app.notification.wizard'
    _description = 'Send App Notification'

    title = fields.Char(required=True)
    body = fields.Text('Message', required=True)
    audience = fields.Selection([
        ('all', 'Everyone using the app'),
        ('outdated', 'Phones on an older app version'),
    ], required=True, default='all')
    platform = fields.Selection([('all', 'Android and iOS'), ('android', 'Android'), ('ios', 'iOS')],
                                required=True, default='all')

    def _recipients(self):
        self.ensure_one()
        platforms = list(STORE_PLATFORMS) + ['web'] if self.platform == 'all' else [self.platform]
        devices = self.env['bxi.api.device'].sudo().search([('platform', 'in', platforms)])
        if self.audience == 'outdated':
            latest = {platform: app_version_info(self.env, platform)['latest'] for platform in STORE_PLATFORMS}
            if not any(latest.values()):
                raise UserError(_('Set the latest app version in Settings > Orbix Notifications first.'))
            devices = devices.filtered(lambda d: latest.get(d.platform) and is_older(d.app_version, latest[d.platform]))
        return devices.user_id.filtered('active')

    def action_send(self):
        self.ensure_one()
        users = self._recipients()
        if not users:
            raise UserError(_('Nobody matches: no signed-in phone fits this audience.'))
        category = APP_UPDATE_CATEGORY if self.audience == 'outdated' else SYSTEM_CATEGORY
        self.env['bxi.notification'].sudo()._notify(users, self.title, self.body, category=category)
        return {
            'type': 'ir.actions.client', 'tag': 'display_notification',
            'params': {'type': 'success', 'message': _('Sent to %s people.', len(users)),
                       'next': {'type': 'ir.actions.act_window_close'}},
        }
