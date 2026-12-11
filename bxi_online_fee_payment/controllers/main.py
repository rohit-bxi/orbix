# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).

from odoo import fields, http
from odoo.exceptions import UserError
from odoo.http import request

from odoo.addons.bxi_api.controllers.auth import api_error, api_response, json_body, parse_int, require_auth


def _user_can_access_student(env, student):
    """A caller may act on a student's fees if they are staff (any regular
    backend user - the fee models' own ir.rule/ACL still applies on top of
    this) or a parent linked to that student.
    """
    user = env.user
    if user.has_group('base.group_user'):
        return True
    return bool(env['op.parent'].sudo().search_count([
        ('user_id', '=', user.id), ('student_ids', 'in', student.id),
    ]))


class BxiOnlineFeePaymentController(http.Controller):

    @http.route('/api/v1/payments/summary', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def summary(self, student_id=None, **kwargs):
        if not student_id:
            return api_error('student_id is required.', status=400, code='missing_student_id')
        student_id, error = parse_int(student_id, 'student_id')
        if error:
            return error
        student = request.env['op.student'].sudo().browse(student_id)
        if not student.exists():
            return api_error('Student not found.', status=404, code='not_found')
        if not _user_can_access_student(request.env, student):
            return api_error('Not authorized for this student.', status=403, code='forbidden')

        return api_response(student.get_fee_payment_summary())

    @http.route('/api/v1/payments/orders', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def list_orders(self, student_id=None, **kwargs):
        """Online payment attempts: for one student (family or staff), or -
        without student_id - every order the caller started."""
        Order = request.env['bxi.payment.order'].sudo()
        if student_id:
            student_id, error = parse_int(student_id, 'student_id')
            if error:
                return error
            student = request.env['op.student'].sudo().browse(student_id)
            if not student.exists():
                return api_error('Student not found.', status=404, code='not_found')
            if not _user_can_access_student(request.env, student):
                return api_error('Not authorized for this student.', status=403, code='forbidden')
            domain = [('student_id', '=', student.id)]
        else:
            domain = [('user_id', '=', request.env.user.id)]
        orders = Order.search(domain, limit=100)
        return api_response({'orders': [{
            'id': order.id,
            'purpose': order.purpose,
            'student_id': order.student_id.id or None,
            'fees_detail_id': order.fees_detail_id.id or None,
            'fees_detail_ids': order.fees_detail_ids.ids or ([order.fees_detail_id.id] if order.fees_detail_id else []),
            'amount': order.amount,
            'currency': order.currency_id.name,
            'status': order.status,
            'razorpay_order_id': order.razorpay_order_id,
            'razorpay_payment_id': order.razorpay_payment_id or None,
            'created_at': fields.Datetime.to_string(order.create_date),
        } for order in orders]})

    @http.route('/api/v1/payments/create-order', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def create_order(self, **kwargs):
        """{"fees_detail_id", "amount"}: one fee line, all or part of it. Or
        {"fees_detail_ids": [...]}: "Proceed to Fee Payment" with several
        months ticked - one payment for everything still pending on them."""
        payload = json_body()
        if payload.get('fees_detail_ids') is not None:
            return self._create_order_for_lines(payload)
        fees_detail_id = payload.get('fees_detail_id')
        amount = payload.get('amount')
        if not fees_detail_id or not amount:
            return api_error('fees_detail_id and amount are required.', status=400, code='missing_fields')

        fees_detail_id, error = parse_int(fees_detail_id, 'fees_detail_id')
        if error:
            return error
        detail = request.env['op.student.fees.details'].sudo().browse(fees_detail_id)
        if not detail.exists():
            return api_error('Fee line not found.', status=404, code='not_found')
        if not _user_can_access_student(request.env, detail.student_id):
            return api_error('Not authorized for this student.', status=403, code='forbidden')

        if not request.env['bxi.razorpay.client'].sudo().is_configured():
            # No order is made: nothing for the family to pay with yet.
            return api_error('Online payment is not set up yet. Please pay at the school office.',
                             status=503, code='payment_not_configured')
        try:
            order = request.env['bxi.payment.order']._create_for_fee_line(detail, float(amount), request.env.user)
        except UserError as exc:
            return api_error(str(exc), status=400, code='invalid_amount')

        if not order:
            return api_error('Could not create the payment order with the gateway.', status=502, code='gateway_error')

        return api_response({
            'payment_order_id': order.id,
            'razorpay_order_id': order.razorpay_order_id,
            'amount': order.amount,
            'currency': order.currency_id.name,
        })

    def _create_order_for_lines(self, payload):
        ids = payload.get('fees_detail_ids')
        if not isinstance(ids, list) or not ids:
            return api_error('fees_detail_ids must be a non-empty list.', status=400, code='invalid_fees_detail_ids')
        if len(ids) > 24:
            return api_error('Pay at most 24 fee lines at once.', status=400, code='invalid_fees_detail_ids')
        if any(isinstance(i, bool) or not isinstance(i, int) for i in ids):
            return api_error('fees_detail_ids must be numbers.', status=400, code='invalid_fees_detail_ids')
        details = request.env['op.student.fees.details'].sudo().browse(sorted(set(ids))).exists()
        if len(details) != len(set(ids)):
            return api_error('Fee line not found.', status=404, code='not_found')
        for student in details.student_id:
            if not _user_can_access_student(request.env, student):
                return api_error('Not authorized for this student.', status=403, code='forbidden')
        if not request.env['bxi.razorpay.client'].sudo().is_configured():
            return api_error('Online payment is not set up yet. Please pay at the school office.',
                             status=503, code='payment_not_configured')
        try:
            order = request.env['bxi.payment.order']._create_for_fee_lines(details, request.env.user)
        except UserError as exc:
            return api_error(str(exc), status=400, code='invalid_fee_lines')
        if not order:
            return api_error('Could not create the payment order with the gateway.', status=502, code='gateway_error')
        return api_response({
            'payment_order_id': order.id,
            'razorpay_order_id': order.razorpay_order_id,
            'amount': order.amount,
            'currency': order.currency_id.name,
            'fees_detail_ids': order.fees_detail_ids.ids,
        })

    @http.route('/api/v1/payments/verify', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def verify(self, **kwargs):
        payload = json_body()
        payment_order_id = payload.get('payment_order_id')
        razorpay_payment_id = payload.get('razorpay_payment_id')
        razorpay_signature = payload.get('razorpay_signature')
        if not payment_order_id or not razorpay_payment_id or not razorpay_signature:
            return api_error(
                'payment_order_id, razorpay_payment_id and razorpay_signature are required.',
                status=400, code='missing_fields')

        payment_order_id, error = parse_int(payment_order_id, 'payment_order_id')
        if error:
            return error
        order = request.env['bxi.payment.order'].sudo().browse(payment_order_id)
        if not order.exists() or order.user_id.id != request.env.user.id:
            return api_error('Payment order not found.', status=404, code='not_found')

        ok = order._mark_paid_from_client(razorpay_payment_id, razorpay_signature)
        if not ok:
            return api_error('Payment signature could not be verified.', status=400, code='invalid_signature')
        return api_response({'status': order.status})

    @http.route('/api/v1/payments/webhook', type='http', auth='public', methods=['POST'], csrf=False)
    def webhook(self, **kwargs):
        raw_body = request.httprequest.get_data()
        signature = request.httprequest.headers.get('X-Razorpay-Signature', '')
        client = request.env['bxi.razorpay.client'].sudo()
        if not client.verify_webhook_signature(raw_body, signature):
            return api_error('Invalid webhook signature.', status=400, code='invalid_signature')

        payload = json_body()
        payment_entity = payload.get('payload', {}).get('payment', {}).get('entity', {})
        razorpay_order_id = payment_entity.get('order_id')
        razorpay_payment_id = payment_entity.get('id')
        if not razorpay_order_id or not razorpay_payment_id:
            return api_error('Malformed webhook payload.', status=400, code='malformed_payload')

        order = request.env['bxi.payment.order'].sudo().search([('razorpay_order_id', '=', razorpay_order_id)], limit=1)
        if not order:
            # Not one of our orders (or a webhook for a different feature) -
            # acknowledge with 200 anyway so Razorpay doesn't keep retrying.
            return api_response({'ignored': True})

        order._mark_paid_from_webhook(razorpay_payment_id)
        return api_response({'status': order.status})
