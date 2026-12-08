# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
from odoo import http
from odoo.exceptions import UserError
from odoo.http import request

from odoo.addons.bxi_api.controllers.auth import api_error, api_response, call_action, parse_int, require_auth

from .common import (
    date_str, get_own_student_ids, parse_amount, parse_order_lines, parse_pagination, safe_create, json_body,
)

STAFF_GROUP = 'bxi_school_canteen_management.group_canteen_staff'
MANAGER_GROUP = 'bxi_school_canteen_management.group_canteen_manager'


def _is_canteen_staff(user):
    return user.has_group(STAFF_GROUP) or user.has_group(MANAGER_GROUP)


def _can_access_patron(env, record):
    if _is_canteen_staff(env.user):
        return True
    if record.student_id and record.student_id.id in get_own_student_ids(env):
        return True
    if record.faculty_id and record.faculty_id.user_id.id == env.user.id:
        return True
    return False


def _order_dict(order):
    return {
        'id': order.id,
        'name': order.name,
        'order_datetime': order.order_datetime and order.order_datetime.isoformat(),
        'patron_type': order.patron_type,
        'patron_name': order.patron_name,
        'total_amount': order.total_amount,
        'wallet_balance': order.wallet_balance,
        'state': order.state,
        'lines': [{
            'id': l.id, 'product': l.product_id.display_name, 'quantity': l.quantity,
            'price_unit': l.price_unit, 'price_subtotal': l.price_subtotal,
        } for l in order.order_line_ids],
    }


def _wallet_dict(wallet):
    return {
        'id': wallet.id,
        'patron_type': wallet.patron_type,
        'patron_name': wallet.patron_name,
        'balance': wallet.balance,
        'is_low_balance': wallet.is_low_balance,
    }


class BxiApiSupportCanteenController(http.Controller):

    @http.route('/api/v1/canteen/orders', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def list_orders(self, **kwargs):
        user = request.env.user
        limit, offset, error = parse_pagination(kwargs)
        if error:
            return error
        if _is_canteen_staff(user):
            domain = []
        else:
            own_student_ids = get_own_student_ids(request.env)
            domain = ['|', ('student_id', 'in', own_student_ids), ('faculty_id.user_id', '=', user.id)]
        Order = request.env['bxi.canteen.order'].sudo()
        total = Order.search_count(domain)
        orders = Order.search(domain, limit=limit, offset=offset, order='order_datetime desc')
        return api_response(
            {'orders': [_order_dict(o) for o in orders]}, meta={'total': total, 'limit': limit, 'offset': offset})

    @http.route('/api/v1/canteen/orders/<int:order_id>', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def get_order(self, order_id, **kwargs):
        order = request.env['bxi.canteen.order'].sudo().browse(order_id)
        if not order.exists():
            return api_error('Order not found.', status=404, code='not_found')
        if not _can_access_patron(request.env, order):
            return api_error('Not authorized for this order.', status=403, code='forbidden')
        return api_response(_order_dict(order))

    @http.route('/api/v1/canteen/orders', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def create_order(self, **kwargs):
        payload = json_body() or {}
        lines = payload.get('lines') or []
        if not lines:
            return api_error('lines is required.', status=400, code='missing_lines')
        student_id = payload.get('student_id')
        faculty_id = payload.get('faculty_id')
        if not student_id and not faculty_id:
            return api_error('student_id or faculty_id is required.', status=400, code='missing_patron')

        if student_id:
            student_id, error = parse_int(student_id, 'student_id')
            if error:
                return error
        if faculty_id:
            faculty_id, error = parse_int(faculty_id, 'faculty_id')
            if error:
                return error
        user = request.env.user
        if student_id and not _is_canteen_staff(user) and student_id not in get_own_student_ids(request.env):
            return api_error('Not authorized for this student.', status=403, code='forbidden')
        if faculty_id and not _is_canteen_staff(user):
            faculty = request.env['op.faculty'].sudo().browse(faculty_id)
            if faculty.user_id.id != user.id:
                return api_error('Not authorized for this faculty member.', status=403, code='forbidden')

        order_lines, error = parse_order_lines(request.env, lines)
        if error:
            return error
        vals = {'order_line_ids': order_lines}
        if student_id:
            vals['student_id'] = student_id
        if faculty_id:
            vals['faculty_id'] = faculty_id
        order, error = safe_create(request.env['bxi.canteen.order'].sudo(), vals)
        if error:
            return error
        return api_response(_order_dict(order), status=201)

    @http.route('/api/v1/canteen/orders/<int:order_id>/confirm', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def confirm_order(self, order_id, **kwargs):
        return self._transition(order_id, 'action_confirm', require_owner=True)

    @http.route('/api/v1/canteen/orders/<int:order_id>/force-confirm', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def force_confirm_order(self, order_id, **kwargs):
        return self._transition(order_id, 'action_force_confirm')

    @http.route('/api/v1/canteen/orders/<int:order_id>/preparing', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def preparing_order(self, order_id, **kwargs):
        return self._transition(order_id, 'action_preparing')

    @http.route('/api/v1/canteen/orders/<int:order_id>/ready', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def ready_order(self, order_id, **kwargs):
        return self._transition(order_id, 'action_ready')

    @http.route('/api/v1/canteen/orders/<int:order_id>/served', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def served_order(self, order_id, **kwargs):
        return self._transition(order_id, 'action_served')

    @http.route('/api/v1/canteen/orders/<int:order_id>/cancel', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def cancel_order(self, order_id, **kwargs):
        order = request.env['bxi.canteen.order'].sudo().browse(order_id)
        if not order.exists():
            return api_error('Order not found.', status=404, code='not_found')
        if not _can_access_patron(request.env, order):
            return api_error('Not authorized for this order.', status=403, code='forbidden')
        payload = json_body() or {}
        _, error = call_action(order, 'action_cancel', write_vals={
            'cancel_reason': payload['cancel_reason']} if payload.get('cancel_reason') else None)
        if error:
            return error
        return api_response(_order_dict(order))

    def _transition(self, order_id, method_name, require_owner=False):
        order = request.env['bxi.canteen.order'].sudo().browse(order_id)
        if not order.exists():
            return api_error('Order not found.', status=404, code='not_found')
        if require_owner and not _can_access_patron(request.env, order):
            return api_error('Not authorized for this order.', status=403, code='forbidden')
        if not require_owner and not _is_canteen_staff(request.env.user):
            return api_error('Not authorized for this action.', status=403, code='forbidden')
        _, error = call_action(order, method_name)
        if error:
            return error
        return api_response(_order_dict(order))

    @http.route('/api/v1/canteen/wallets', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def list_wallets(self, **kwargs):
        user = request.env.user
        limit, offset, error = parse_pagination(kwargs)
        if error:
            return error
        if _is_canteen_staff(user):
            domain = []
        else:
            own_student_ids = get_own_student_ids(request.env)
            domain = ['|', ('student_id', 'in', own_student_ids), ('faculty_id.user_id', '=', user.id)]
        Wallet = request.env['bxi.canteen.wallet'].sudo()
        total = Wallet.search_count(domain)
        wallets = Wallet.search(domain, limit=limit, offset=offset)
        return api_response(
            {'wallets': [_wallet_dict(w) for w in wallets]}, meta={'total': total, 'limit': limit, 'offset': offset})

    @http.route('/api/v1/canteen/wallets/<int:wallet_id>', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def get_wallet(self, wallet_id, **kwargs):
        wallet = request.env['bxi.canteen.wallet'].sudo().browse(wallet_id)
        if not wallet.exists():
            return api_error('Wallet not found.', status=404, code='not_found')
        if not _can_access_patron(request.env, wallet):
            return api_error('Not authorized for this wallet.', status=403, code='forbidden')
        return api_response(_wallet_dict(wallet))

    @http.route('/api/v1/canteen/wallets/<int:wallet_id>/transactions', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def list_wallet_transactions(self, wallet_id, **kwargs):
        wallet = request.env['bxi.canteen.wallet'].sudo().browse(wallet_id)
        if not wallet.exists():
            return api_error('Wallet not found.', status=404, code='not_found')
        if not _can_access_patron(request.env, wallet):
            return api_error('Not authorized for this wallet.', status=403, code='forbidden')
        limit, offset, error = parse_pagination(kwargs)
        if error:
            return error
        Transaction = request.env['bxi.canteen.wallet.transaction'].sudo()
        domain = [('wallet_id', '=', wallet.id), ('state', '=', 'posted')]
        total = Transaction.search_count(domain)
        transactions = Transaction.search(domain, limit=limit, offset=offset, order='date desc, id desc')
        return api_response({
            'wallet': _wallet_dict(wallet),
            'transactions': [{
                'id': t.id,
                'name': t.name,
                'date': date_str(t.date),
                'transaction_type': t.transaction_type,
                'amount': t.amount,
                'payment_method': t.payment_method,
                'order_id': t.order_id.id or None,
                'note': t.note,
            } for t in transactions],
        }, meta={'total': total, 'limit': limit, 'offset': offset})

    @http.route('/api/v1/canteen/wallet/topup', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def topup_wallet(self, **kwargs):
        """Cashier top-up (cash/card taken at the counter). Families top up
        through /canteen/wallet/topup-order + /payments/verify instead, so
        the wallet is only ever credited for money actually received."""
        if not _is_canteen_staff(request.env.user):
            return api_error(
                'Only canteen staff can record a top-up. Use /canteen/wallet/topup-order to pay online.',
                status=403, code='forbidden')
        payload = json_body() or {}
        if payload.get('amount') is None:
            return api_error('amount is required.', status=400, code='missing_amount')
        student, faculty, error = self._resolve_patron(payload)
        if error:
            return error

        vals = {
            'patron_type': 'faculty' if faculty else 'student',
            'student_id': student.id if student else False,
            'faculty_id': faculty.id if faculty else False,
            'amount': payload['amount'],
            'payment_method': payload.get('payment_method', 'cash'),
            'post_to_accounting': payload.get('post_to_accounting', False),
        }
        if payload.get('journal_id'):
            vals['journal_id'] = payload['journal_id']
        wizard, error = safe_create(request.env['bxi.canteen.wallet.topup.wizard'].sudo(), vals)
        if error:
            return error
        _, error = call_action(wizard, 'action_topup')
        if error:
            return error
        patron_domain = [('student_id', '=', student.id)] if student else [('faculty_id', '=', faculty.id)]
        wallet = request.env['bxi.canteen.wallet'].sudo().search(patron_domain, limit=1)
        return api_response(_wallet_dict(wallet))

    @http.route('/api/v1/canteen/wallet/topup-order', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def create_topup_order(self, **kwargs):
        """Start an online top-up: returns a Razorpay order the app opens
        checkout for. The wallet is credited once /payments/verify (or the
        Razorpay webhook) confirms the payment."""
        payload = json_body() or {}
        amount, error = parse_amount(payload.get('amount'))
        if error:
            return error
        student, faculty, error = self._resolve_patron(payload)
        if error:
            return error
        if not request.env['bxi.razorpay.client'].sudo().is_configured():
            # No order is made: nothing for the family to pay with yet.
            return api_error('Online payment is not set up yet. Please pay at the school office.',
                             status=503, code='payment_not_configured')
        try:
            order = request.env['bxi.payment.order']._create_for_canteen_topup(
                amount, request.env.user, student=student, faculty=faculty)
        except UserError as exc:
            return api_error(str(exc), status=400, code='invalid_amount')
        if not order:
            return api_error('Could not create the payment order with the gateway.', status=502, code='gateway_error')
        return api_response({
            'payment_order_id': order.id,
            'razorpay_order_id': order.razorpay_order_id,
            'amount': order.amount,
            'currency': order.currency_id.name,
        }, status=201)

    @staticmethod
    def _resolve_patron(payload):
        """(student, faculty, error) for a top-up payload naming exactly one
        patron the caller may act for (any patron, for canteen staff)."""
        student_id = payload.get('student_id')
        faculty_id = payload.get('faculty_id')
        if not student_id and not faculty_id:
            return None, None, api_error('student_id or faculty_id is required.', status=400, code='missing_patron')
        user = request.env.user
        if student_id:
            student_id, error = parse_int(student_id, 'student_id')
            if error:
                return None, None, error
            student = request.env['op.student'].sudo().browse(student_id)
            if not student.exists():
                return None, None, api_error('Student not found.', status=404, code='not_found')
            if not _is_canteen_staff(user) and student.id not in get_own_student_ids(request.env):
                return None, None, api_error('Not authorized for this student.', status=403, code='forbidden')
            return student, None, None
        faculty_id, error = parse_int(faculty_id, 'faculty_id')
        if error:
            return None, None, error
        faculty = request.env['op.faculty'].sudo().browse(faculty_id)
        if not faculty.exists():
            return None, None, api_error('Teacher not found.', status=404, code='not_found')
        if not _is_canteen_staff(user) and faculty.user_id.id != user.id:
            return None, None, api_error('Not authorized for this faculty member.', status=403, code='forbidden')
        return None, faculty, None
