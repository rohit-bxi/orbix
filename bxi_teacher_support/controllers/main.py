# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""The app's Help & Support screen: help categories, FAQs, support tickets,
Live Chat (a ticket started from the chat button) and the desk's contact
details and hours."""
import base64

from odoo import http
from odoo.http import request

from odoo.addons.bxi_api.controllers.auth import (
    api_error, api_file_response, api_response, json_body, parse_int, require_auth,
)

from ..models.helpdesk_ticket import CHANNELS

ROLE_TAG_XMLIDS = {
    'student': 'bxi_teacher_support.tag_role_student',
    'parent': 'bxi_teacher_support.tag_role_parent',
    'teacher': 'bxi_teacher_support.tag_role_teacher',
}
AUDIENCE_KEYS = ('all', 'student', 'parent', 'teacher')
CHANNEL_KEYS = tuple(key for key, _label in CHANNELS)
MAX_LIMIT = 100
MAX_MESSAGE = 5000


def _resolve_role(env, user):
    """Resolve the logged-in user to a (role, partner) pair.

    Checks op.student / op.parent / op.faculty in turn since a single
    res.users can only be linked to one of them in practice.
    """
    student = env['op.student'].sudo().search([('user_id', '=', user.id)], limit=1)
    if student:
        return 'student', student.partner_id

    parent = env['op.parent'].sudo().search([('user_id', '=', user.id)], limit=1)
    if parent:
        return 'parent', parent.name

    faculty = env['op.faculty'].sudo().search([('user_id', '=', user.id)], limit=1)
    if faculty:
        return 'teacher', faculty.partner_id

    return None, user.partner_id


def _audience_domain(audience):
    return [('audience', 'in', ['all', audience])] if audience and audience != 'all' else []


def _caller_audience(audience):
    """(audience, error): ?audience= when sent, else the caller's role -
    a student sees student FAQs without asking. Staff without a role see
    everything."""
    if audience:
        if audience not in AUDIENCE_KEYS:
            return None, api_error('audience must be one of: %s.' % ', '.join(AUDIENCE_KEYS), status=400,
                                   code='invalid_audience')
        return audience, None
    return _resolve_role(request.env, request.env.user)[0], None


def _faq_dict(faq):
    return {
        'id': faq.id,
        'question': faq.question,
        'answer': faq.answer,
        'category': faq.category_id.name or faq.category or None,
        'category_id': faq.category_id.id or None,
        'audience': faq.audience,
        'featured': faq.featured,
        'video_url': faq.video_url or None,
        'files': [{
            'id': attachment.id, 'name': attachment.name, 'mimetype': attachment.mimetype,
            'url': '/api/v1/support/faqs/%s/files/%s' % (faq.id, attachment.id),
        } for attachment in faq.attachment_ids],
    }


def _own_ticket(ticket_id):
    _role, partner = _resolve_role(request.env, request.env.user)
    return request.env['helpdesk.ticket'].sudo().search([
        ('id', '=', ticket_id), ('partner_id', '=', partner.id),
    ], limit=1), partner


def _visible_messages(ticket, partner, after_id=0):
    """What the customer may read: public messages of the desk and their
    own; never the desk's internal notes."""
    return ticket.message_ids.filtered(
        lambda m: m.id > after_id and m.message_type in ('comment', 'email')
        and (not m.subtype_id.internal or m.author_id == partner)).sorted(lambda m: (m.date, m.id))


def _message_dict(message, partner):
    return {
        'id': message.id,
        'author': message.author_id.display_name,
        'is_mine': message.author_id == partner,
        'body': message.body,
        'date': message.date.isoformat() if message.date else None,
    }


def _ticket_summary(ticket):
    return {
        'id': ticket.id,
        'name': ticket.name,
        'stage': ticket.stage_id.display_name,
        'is_open': ticket._bxi_is_open(),
        'channel': ticket.bxi_channel,
        'tags': ticket.tag_ids.mapped('name'),
        'create_date': ticket.create_date.isoformat(),
    }


def _post_customer_message(ticket, partner, body):
    """A message of the customer: a public one, so the desk following the
    ticket hears of it (a note would stay silent)."""
    return ticket.message_post(body=body, author_id=partner.id, message_type='comment',
                               subtype_xmlid='mail.mt_comment')


def _clean_body(payload, key='body'):
    body = payload.get(key)
    if body is not None and not isinstance(body, str):
        return None, api_error('%s must be text.' % key, status=400, code='invalid_%s' % key)
    body = (body or '').strip()
    if len(body) > MAX_MESSAGE:
        return None, api_error('%s is too long (%s characters at most).' % (key, MAX_MESSAGE), status=400,
                               code='invalid_%s' % key)
    return body, None


def _new_ticket(role, partner, subject, description='', channel='app', tag_ids=()):
    team = request.env.ref('bxi_teacher_support.helpdesk_team_teacher_support', raise_if_not_found=False)
    vals = {
        'name': subject,
        'description': description,
        'partner_id': partner.id,
        'bxi_channel': channel,
        'bxi_user_id': request.env.uid,
    }
    if team:
        vals['team_id'] = team.id
    tag_ids = set(tag_ids)
    if role:
        role_tag = request.env.ref(ROLE_TAG_XMLIDS[role], raise_if_not_found=False)
        if role_tag:
            tag_ids.add(role_tag.id)
    if tag_ids:
        vals['tag_ids'] = [(6, 0, list(tag_ids))]
    return request.env['helpdesk.ticket'].sudo().create(vals)


class BxiTeacherSupportController(http.Controller):

    # -- help categories and FAQs ----------------------------------------------------

    @http.route('/api/v1/support/help-categories', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def list_help_categories(self, audience=None, **kwargs):
        """The cards at the top of the Help screen, for the caller's role.
        `action`: faqs (open GET /support/faqs?category_id=) or contact
        (scroll to Contact Support)."""
        audience, error = _caller_audience(audience)
        if error:
            return error
        env = request.env
        categories = env['bxi.help.category'].sudo().search(_audience_domain(audience))
        counts = {category.id: count for category, count in env['bxi.faq'].sudo()._read_group(
            [('category_id', 'in', categories.ids)] + _audience_domain(audience), ['category_id'], ['__count'])}
        return api_response({'categories': [{
            'id': category.id,
            'name': category.name,
            'subtitle': category.subtitle or None,
            'icon': category.icon or None,
            'color': category.color or None,
            'action': category.action,
            'faq_count': counts.get(category.id, 0),
        } for category in categories]})

    @http.route('/api/v1/support/faqs', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def list_faqs(self, category=None, category_id=None, audience=None, q=None, featured=None, limit=None,
                  offset=None, **kwargs):
        """?q= searches questions and answers (the Help screen's search box);
        ?category_id= one card's FAQs (?category= by name still works);
        ?featured=1 the Help screen's own list; ?audience= defaults to the
        caller's role. Paged with ?limit (default all, at most 100) and
        ?offset."""
        audience, error = _caller_audience(audience)
        if error:
            return error
        domain = [('active', '=', True)] + _audience_domain(audience)
        if category_id:
            category_id, error = parse_int(category_id, 'category_id')
            if error:
                return error
            domain.append(('category_id', '=', category_id))
        if category:
            domain += ['|', ('category', '=', category), ('category_id.name', '=ilike', category)]
        if featured in ('1', 'true', 'True'):
            domain.append(('featured', '=', True))
        if q and q.strip():
            domain += ['|', ('question', 'ilike', q.strip()), ('answer', 'ilike', q.strip())]
        page = {}
        for key, value in (('limit', limit), ('offset', offset)):
            if value not in (None, ''):
                page[key], error = parse_int(value, key)
                if error:
                    return error
                if page[key] < 0:
                    return api_error('%s cannot be negative.' % key, status=400, code='invalid_%s' % key)
        page['limit'] = min(page['limit'], MAX_LIMIT) if page.get('limit') else None
        Faq = request.env['bxi.faq'].sudo()
        faqs = Faq.search(domain, order='sequence, id', limit=page['limit'], offset=page.get('offset', 0))
        return api_response({'faqs': [_faq_dict(f) for f in faqs]},
                            meta={'total': Faq.search_count(domain), 'limit': page['limit'],
                                  'offset': page.get('offset', 0)})

    @http.route('/api/v1/support/faqs/<int:faq_id>/files/<int:file_id>', type='http', auth='public',
                methods=['GET'], csrf=False)
    @require_auth
    def faq_file(self, faq_id, file_id, **kwargs):
        """A guide attached to an FAQ the caller can see."""
        audience, _error = _caller_audience(None)
        faq = request.env['bxi.faq'].sudo().search(
            [('id', '=', faq_id), ('active', '=', True)] + _audience_domain(audience), limit=1)
        attachment = faq.attachment_ids.filtered(lambda a: a.id == file_id)
        if not attachment:
            return api_error('File not found.', status=404, code='not_found')
        return api_file_response(base64.b64decode(attachment.datas or b''), attachment.name,
                                 attachment.mimetype or 'application/octet-stream')

    @http.route('/api/v1/support/contact', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def support_contact(self, **kwargs):
        """The Help screen's Contact Support and Support Hours, from the
        school's settings: email, phone, whether live chat is offered
        (POST /support/chat), the weekly hours and whether the desk is open
        now (school time zone)."""
        company = request.env.company.sudo()
        hours, currently_open = company._bxi_support_hours()
        return api_response({
            'email': company.bxi_support_email or company.email or None,
            'phone': company.bxi_support_phone or company.phone or None,
            'live_chat': company.bxi_support_chat_enabled,
            'hours': hours,
            'currently_open': currently_open,
            'timezone': company.resource_calendar_id.tz or 'UTC',
        })

    # -- tickets ------------------------------------------------------------------

    @http.route('/api/v1/support/tickets', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def list_tickets(self, **kwargs):
        _role, partner = _resolve_role(request.env, request.env.user)
        tickets = request.env['helpdesk.ticket'].sudo().search([
            ('partner_id', '=', partner.id),
        ], order='create_date desc')
        return api_response({'tickets': [_ticket_summary(t) for t in tickets]})

    @http.route('/api/v1/support/tickets/<int:ticket_id>', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def get_ticket(self, ticket_id, **kwargs):
        ticket, partner = _own_ticket(ticket_id)
        if not ticket:
            return api_error('Ticket not found.', status=404, code='ticket_not_found')
        return api_response(dict(
            _ticket_summary(ticket),
            description=ticket.description,
            messages=[_message_dict(m, partner) for m in _visible_messages(ticket, partner)],
        ))

    @http.route('/api/v1/support/tickets/<int:ticket_id>/messages', type='http', auth='public', methods=['GET'],
                csrf=False)
    @require_auth
    def ticket_messages(self, ticket_id, after_id=None, **kwargs):
        """The conversation, oldest first; ?after_id= only what came after
        the last message the app has (to poll a chat)."""
        after, error = parse_int(after_id or 0, 'after_id')
        if error:
            return error
        ticket, partner = _own_ticket(ticket_id)
        if not ticket:
            return api_error('Ticket not found.', status=404, code='ticket_not_found')
        return api_response({
            'ticket': _ticket_summary(ticket),
            'messages': [_message_dict(m, partner) for m in _visible_messages(ticket, partner, after)],
        })

    @http.route('/api/v1/support/tickets', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def create_ticket(self, **kwargs):
        """{"subject", "description", "category_tag_id", "channel":
        app|email|chat}. Email Support sends channel "email"."""
        payload = json_body()
        subject = payload.get('subject')
        subject = subject.strip() if isinstance(subject, str) else ''
        if not subject:
            return api_error('subject is required.', status=400, code='missing_subject')
        description, error = _clean_body(payload, 'description')
        if error:
            return error
        channel = payload.get('channel') or 'app'
        if channel not in CHANNEL_KEYS:
            return api_error('channel must be one of: %s.' % ', '.join(CHANNEL_KEYS), status=400,
                             code='invalid_channel')

        tag_ids = []
        category_tag_id = payload.get('category_tag_id')
        if category_tag_id:
            category_tag_id, error = parse_int(category_tag_id, 'category_tag_id')
            if error:
                return error
            if not request.env['helpdesk.tag'].sudo().browse(category_tag_id).exists():
                return api_error('Unknown category_tag_id.', status=400, code='invalid_category_tag_id')
            tag_ids.append(category_tag_id)

        role, partner = _resolve_role(request.env, request.env.user)
        ticket = _new_ticket(role, partner, subject, description, channel, tag_ids)
        return api_response({
            'id': ticket.id, 'name': ticket.name, 'stage': ticket.stage_id.display_name, 'role': role,
            'channel': ticket.bxi_channel,
        })

    @http.route('/api/v1/support/tickets/<int:ticket_id>/reply', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def reply_ticket(self, ticket_id, **kwargs):
        body, error = _clean_body(json_body())
        if error:
            return error
        if not body:
            return api_error('body is required.', status=400, code='missing_body')
        ticket, partner = _own_ticket(ticket_id)
        if not ticket:
            return api_error('Ticket not found.', status=404, code='ticket_not_found')
        message = _post_customer_message(ticket, partner, body)
        return api_response(dict(_message_dict(message, partner), body=message.body))

    # -- live chat ----------------------------------------------------------------

    def _open_chat(self, partner):
        return request.env['helpdesk.ticket'].sudo().search([
            ('partner_id', '=', partner.id), ('bxi_channel', '=', 'chat'), ('stage_id.fold', '=', False),
        ], order='id desc', limit=1)

    @http.route('/api/v1/support/chat', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def get_chat(self, **kwargs):
        """The caller's open chat with its messages, or null."""
        _role, partner = _resolve_role(request.env, request.env.user)
        ticket = self._open_chat(partner)
        return api_response(self._chat_dict(ticket, partner))

    @http.route('/api/v1/support/chat', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def start_chat(self, **kwargs):
        """Start Chat: the caller's open chat, or a new one; {"body"} (if
        sent) is posted to it. Then poll GET
        /support/tickets/<id>/messages?after_id= and send with
        /support/tickets/<id>/reply; the desk's answers also come as push
        notifications (category support_reply)."""
        company = request.env.company.sudo()
        if not company.bxi_support_chat_enabled:
            return api_error('Live chat is not offered by the school.', status=403, code='live_chat_disabled')
        body, error = _clean_body(json_body())
        if error:
            return error
        role, partner = _resolve_role(request.env, request.env.user)
        ticket = self._open_chat(partner)
        created = not ticket
        if created:
            ticket = _new_ticket(role, partner, 'Live chat - %s' % partner.display_name, channel='chat')
        if body:
            _post_customer_message(ticket, partner, body)
        return api_response(self._chat_dict(ticket, partner), status=201 if created else 200)

    def _chat_dict(self, ticket, partner):
        hours, currently_open = request.env.company.sudo()._bxi_support_hours()
        return {
            'chat': dict(_ticket_summary(ticket), messages=[
                _message_dict(m, partner) for m in _visible_messages(ticket, partner)]) if ticket else None,
            'currently_open': currently_open,
        }
