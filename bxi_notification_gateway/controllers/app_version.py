# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
from odoo import http
from odoo.http import request

from odoo.addons.bxi_api.controllers.auth import api_error, api_response

from ..models.app_version import STORE_PLATFORMS, app_version_info, is_older


class BxiAppVersionController(http.Controller):

    @http.route('/api/v1/app/version', type='http', auth='public', methods=['GET'], csrf=False)
    def app_version(self, platform=None, version=None, **kwargs):
        """?platform=android|ios&version=2.0.1 - the app asks at start-up
        (no login needed): update_available drives the "Update Now" prompt,
        force_update a blocking one (below the minimum version)."""
        if platform not in STORE_PLATFORMS:
            return api_error('platform must be android or ios.', status=400, code='invalid_platform')
        info = app_version_info(request.env, platform)
        info.update({
            'platform': platform,
            'version': version or None,
            'update_available': bool(version and info['latest'] and is_older(version, info['latest'])),
            'force_update': bool(version and info['minimum'] and is_older(version, info['minimum'])),
        })
        return api_response(info)
