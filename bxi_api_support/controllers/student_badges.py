# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""Achievement badges (bxi_student_learning's bxi.badge): the badges a
student has earned and how close they are to the rest - the "View Badge"
behind the Notifications screen's "Achievement Unlocked" card."""
from odoo import http
from odoo.http import request

from odoo.addons.bxi_api.controllers.auth import api_error, api_response, require_auth

from .common import date_str, get_app_student, ref


def _badge_fields(badge):
    return {
        'badge_id': badge.id,
        'name': badge.name,
        'description': badge.description or None,
        'icon': badge.icon or None,
        'color': badge.color or None,
        'rule': badge.rule,
    }


def _progress(row):
    target = row['target'] or 0
    percent = min(100, round(100.0 * row['current'] / target)) if target else 0
    return {'current': row['current'], 'target': target, 'percent': percent}


def _award_dict(award):
    data = dict(_badge_fields(award.badge_id), id=award.id, title=award.name, earned=True,
                subject=ref(award.subject_id), awarded_on=date_str(award.awarded_on),
                value=award.value, student_id=award.student_id.id)
    return data


def _locked_dict(badge, row):
    title = '%s: %s' % (badge.name, row['subject'].name) if row['subject'] and (
        badge.per_subject or badge.subject_id) else badge.name
    return dict(_badge_fields(badge), id=None, title=title, earned=False, subject=ref(row['subject']),
                awarded_on=None, value=None, progress=_progress(row))


class BxiApiSupportStudentBadgesController(http.Controller):

    @http.route('/api/v1/student/badges', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def badges(self, student_id=None, **kwargs):
        """Earned badges (newest first) and the ones still to earn, each
        with progress (closest first). Opening it also awards anything the
        student has just earned, so a new badge shows without waiting for
        the nightly job."""
        student, error = get_app_student(request.env, student_id)
        if error:
            return error
        Badge = request.env['bxi.badge'].sudo()
        Badge._bxi_award(student)
        awards = request.env['bxi.badge.award'].sudo().search([('student_id', '=', student.id),
                                                                ('badge_id.active', '=', True)])
        locked = []
        for badge in Badge.search([]):
            mine = awards.filtered(lambda award, b=badge: award.badge_id == b)
            if mine and not badge.per_subject:
                continue  # earned once and for all
            rows = [row for row in badge._bxi_progress(student)
                    if not row['earned'] and row['subject'] not in mine.subject_id]
            if rows:
                # The subject closest to earning it.
                best = max(rows, key=lambda row: row['current'] / row['target'] if row['target'] else 0)
                locked.append(_locked_dict(badge, best))
        locked.sort(key=lambda item: (-item['progress']['percent'], item['name']))
        return api_response({
            'student_id': student.id,
            'earned': [_award_dict(award) for award in awards],
            'locked': locked,
            'counts': {'earned': len(awards), 'badges': len(Badge.search([]))},
        })

    @http.route('/api/v1/student/badges/<int:award_id>', type='http', auth='public', methods=['GET'],
                csrf=False)
    @require_auth
    def badge(self, award_id, **kwargs):
        """One earned badge - the "View Badge" button: the notification's
        res_id is this award's id."""
        award = request.env['bxi.badge.award'].sudo().browse(award_id).exists()
        if not award:
            return api_error('Badge not found.', status=404, code='not_found')
        _student, error = get_app_student(request.env, award.student_id.id)
        if error:
            # Someone else's badge looks like no badge at all.
            return api_error('Badge not found.', status=404, code='not_found')
        return api_response(_award_dict(award))
