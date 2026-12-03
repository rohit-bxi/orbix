# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""App notifications for the document and meeting-request screens."""
from odoo import _, api, fields, models

from .push_triggers import _notify


class BxiStudentDocument(models.Model):
    _inherit = 'bxi.student.document'

    def _review(self, state, note_required=False):
        res = super()._review(state, note_required=note_required)
        titles = {'verified': _('Document verified'), 'needs_review': _('A better copy is needed'),
                  'rejected': _('Document not accepted')}
        for document in self:
            body = document.name if state == 'verified' else '%s: %s' % (document.name, document.review_note or '')
            _notify(self.env, document.student_id._bxi_family_users(), titles[state], body[:200], 'document', document)
        return res


class BxiPtmRequest(models.Model):
    _inherit = 'bxi.ptm.request'

    @api.model_create_multi
    def create(self, vals_list):
        requests = super().create(vals_list)
        for request in requests:
            _notify(self.env, request.teacher_id.sudo().user_id, _('Meeting request'),
                    _('A parent of %s asks for a meeting.', request.student_id.name), 'meeting', request)
        return requests

    def _notify_parent(self, title):
        for request in self:
            body = request.student_id.name
            if request.state == 'confirmed':
                when = fields.Datetime.context_timestamp(
                    request.with_context(tz=request._bxi_tz()), request.meeting_datetime)
                body = '%s: %s%s' % (body, when.strftime('%d %b %Y, %H:%M'),
                                     ', %s' % request.venue if request.venue else '')
            elif request.reply:
                body = '%s: %s' % (body, request.reply)
            users = request.requested_by | request.parent_id.sudo().user_id
            _notify(self.env, users, title, body[:200], 'meeting', request)

    def _bxi_tz(self):
        """The school's time zone, else UTC."""
        return (self.company_id or self.env.company).sudo().resource_calendar_id.tz or 'UTC'

    def action_confirm(self):
        res = super().action_confirm()
        self._notify_parent(_('Meeting confirmed'))
        return res

    def action_decline(self):
        res = super().action_decline()
        self._notify_parent(_('Meeting request declined'))
        return res
