# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""A demo login stops working when its demo ends: refused at sign-in
(app and web) and on every app call of a session already open."""
from odoo import _, api, fields, models
from odoo.exceptions import AccessDenied
from odoo.http import request

from odoo.addons.bxi_api_support.models.people_service import is_manager

from . import demo_routes
from .demo_scope import HIDE_KEY, SCOPE_KEY

EXPIRED_CODE = 'demo_expired'
NOT_AVAILABLE_CODE = 'demo_not_available'


class ResUsers(models.Model):
    _inherit = 'res.users'

    bxi_demo_registration_id = fields.Many2one('bxi.demo.registration', string='Demo Registration', copy=False,
                                               readonly=True)
    bxi_access_expires_at = fields.Datetime(
        string='Demo Access Ends', copy=False, readonly=True,
        help='After this moment the login is refused everywhere. Set for demo logins only.')
    # Read by the record rules that keep demo and school records apart in
    # the backend: a demo login sees demo records only, the school's staff
    # school records only, and the demo office (managers) both.
    bxi_see_real = fields.Boolean(compute='_compute_bxi_see', compute_sudo=True)
    bxi_see_demo = fields.Boolean(compute='_compute_bxi_see', compute_sudo=True)

    @api.depends('bxi_demo_registration_id')
    @api.depends_context('uid')
    def _compute_bxi_see(self):
        for user in self:
            demo = bool(user.bxi_demo_registration_id)
            user.bxi_see_real = not demo
            user.bxi_see_demo = demo or is_manager(user)

    def _bxi_is_demo(self):
        return bool(self.sudo().bxi_demo_registration_id)

    def _bxi_route_refusal(self, path, method):
        refusal = super()._bxi_route_refusal(path, method)
        if refusal or not self._bxi_is_demo():
            return refusal
        if demo_routes.allowed(self.sudo().bxi_demo_registration_id.role, path, method):
            return None
        return NOT_AVAILABLE_CODE, _('This part of Orbix is not available in the demo.')

    def _bxi_api_context(self):
        context = dict(super()._bxi_api_context())
        if self._bxi_is_demo():
            context[SCOPE_KEY] = self.sudo().bxi_demo_registration_id.id
        else:
            context[HIDE_KEY] = True
        return context

    def _bxi_demo_ended(self):
        self.ensure_one()
        ends = self.sudo().bxi_access_expires_at
        return bool(ends and ends <= fields.Datetime.now())

    def _bxi_demo_message(self):
        ends = self.sudo().bxi_access_expires_at
        return _('Your Orbix demo ended on %s. Contact us to extend it.') % fields.Date.to_string(ends.date())

    def _bxi_access_refusal(self):
        refusal = super()._bxi_access_refusal()
        if refusal or not self._bxi_demo_ended():
            return refusal
        return EXPIRED_CODE, self._bxi_demo_message()

    @api.model
    def _bxi_login_refusal(self, login, password):
        refusal = super()._bxi_login_refusal(login, password)
        if refusal or not login or not password:
            return refusal
        user = self.sudo().with_context(active_test=False).search(
            [('login', '=ilike', login.strip()), ('bxi_access_expires_at', '!=', False)], limit=1)
        if not user or not user._bxi_demo_ended():
            return None
        # Only someone who knows the password learns that the demo ended.
        try:
            user.with_user(user).with_context(bxi_demo_skip_expiry=True)._check_credentials(
                {'type': 'password', 'login': user.login, 'password': password}, {'interactive': True})
        except AccessDenied:
            return None
        return EXPIRED_CODE, user._bxi_demo_message()

    def _check_credentials(self, credential, env):
        auth_info = super()._check_credentials(credential, env)
        user = self.env.user
        if not self.env.context.get('bxi_demo_skip_expiry') and user._bxi_demo_ended():
            raise AccessDenied(user._bxi_demo_message())
        if user._bxi_is_demo() and request and not request.httprequest.path.startswith('/api/'):
            # A demo login is for the app only: no website, portal or
            # backend session (they are not limited to the demo's data).
            raise AccessDenied(_('Demo logins work in the Orbix app only.'))
        return auth_info

    def _get_bxi_api_profile(self):
        profile = super()._get_bxi_api_profile()
        user = self.sudo()
        if user.bxi_access_expires_at:
            seconds = (user.bxi_access_expires_at - fields.Datetime.now()).total_seconds()
            profile['demo'] = {
                'expires_at': fields.Datetime.to_string(user.bxi_access_expires_at),
                'days_left': max(0, int(-(-seconds // 86400))),
                'reference': user.bxi_demo_registration_id.reference or None,
            }
        else:
            profile['demo'] = None
        return profile
