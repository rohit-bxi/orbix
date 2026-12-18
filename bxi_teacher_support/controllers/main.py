# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""The app's Help & Support screen: help categories, FAQs, support tickets,
Live Chat (a ticket started from the chat button) and the desk's contact
details and hours."""
import base64
import json

from odoo import fields, http
from odoo.http import request

from odoo.addons.bxi_api.controllers.auth import (
    api_error, api_file_response, api_response, json_body, parse_int, parse_request, require_auth,
)

from ..models.helpdesk_ticket import CHANNELS, RELATED_MODULES

ROLE_TAG_XMLIDS = {
    'student': 'bxi_teacher_support.tag_role_student',
    'parent': 'bxi_teacher_support.tag_role_parent',
    'teacher': 'bxi_teacher_support.tag_role_teacher',
}
AUDIENCE_KEYS = ('all', 'student', 'parent', 'teacher')
CHANNEL_KEYS = tuple(key for key, _label in CHANNELS)
MAX_LIMIT = 100
MAX_MESSAGE = 5000
# The app's Low / Normal / High / Urgent, on the helpdesk's 0-3 stars.
PRIORITIES = (('low', 'Low', '0'), ('normal', 'Normal', '1'), ('high', 'High', '2'), ('urgent', 'Urgent', '3'))
DEFAULT_PRIORITY = 'normal'
OTHER_ISSUE = 'Other'
MAX_SCREENSHOTS = 5
MAX_SCREENSHOT_BYTES = 5 * 1024 * 1024
SCREENSHOT_TYPES = ('image/png', 'image/jpeg', 'image/webp', 'image/gif', 'image/heic', 'image/heif')
MAX_ASSESSMENTS = 50
# Ticket assessment keys: "assignment:19", "exam:4".
ASSESSMENT_KINDS = {'assignment': 'op.assignment', 'exam': 'op.exam'}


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


def _priority_key(ticket):
    return next((key for key, _label, stars in PRIORITIES if stars == ticket.priority), DEFAULT_PRIORITY)


def _ticket_number(ticket):
    """#0847: the helpdesk's ticket number, else the id."""
    return '#%s' % (ticket.ticket_ref or str(ticket.id).zfill(4))


def _ticket_summary(ticket):
    is_open = ticket._bxi_is_open()
    category = ticket.tag_ids.filtered(lambda t: t.id not in _role_tag_ids())[:1]
    return {
        'id': ticket.id,
        'number': _ticket_number(ticket),
        'name': ticket.name,
        'stage': ticket.stage_id.display_name,
        'is_open': is_open,
        'status': 'open' if is_open else 'resolved',
        'issue_type': ticket.bxi_issue_type or ticket.bxi_topic_id.name or category.name or None,
        'topic': {'key': ticket.bxi_topic_id.key, 'name': ticket.bxi_topic_id.name} if ticket.bxi_topic_id else None,
        'priority': _priority_key(ticket),
        'channel': ticket.bxi_channel,
        'tags': ticket.tag_ids.mapped('name'),
        'create_date': ticket.create_date.isoformat(),
    }


def _role_tag_ids():
    return [tag.id for tag in (request.env.ref(xmlid, raise_if_not_found=False) for xmlid in ROLE_TAG_XMLIDS.values())
            if tag]


def _screenshots(ticket):
    return request.env['ir.attachment'].sudo().search([
        ('res_model', '=', 'helpdesk.ticket'), ('res_id', '=', ticket.id), ('mimetype', '=like', 'image/%')],
        order='id')


def _ticket_detail(ticket, partner):
    assessment = ticket.bxi_assessment
    return dict(
        _ticket_summary(ticket),
        description=ticket.description,
        sub_issues=[line for line in (ticket.bxi_sub_issues or '').splitlines() if line],
        related_module=ticket.bxi_related_module or None,
        related_module_label=dict(RELATED_MODULES).get(ticket.bxi_related_module) if ticket.bxi_related_module else None,
        date=fields.Date.to_string(ticket.bxi_issue_date) if ticket.bxi_issue_date else None,
        assessment=_assessment_dict(assessment) if assessment and assessment.exists() else None,
        screenshots=[{
            'id': attachment.id, 'name': attachment.name, 'mimetype': attachment.mimetype,
            'url': '/api/v1/support/tickets/%s/files/%s' % (ticket.id, attachment.id),
        } for attachment in _screenshots(ticket)],
        messages=[_message_dict(m, partner) for m in _visible_messages(ticket, partner)],
    )


# -- topics and the ticket form's choices ------------------------------------------


def _topic_summary(topic):
    return {'id': topic.id, 'key': topic.key, 'name': topic.name, 'icon': topic.icon or None}


def _topic_dict(topic, others):
    return dict(
        _topic_summary(topic),
        sub_issues=topic.sub_issue_list(),
        issue_types=topic.issue_type_list(),
        tips_title=topic.tips_title or None,
        tips=topic.tip_list(),
        describe_title=topic.describe_title or None,
        describe_placeholder=topic.describe_placeholder or None,
        submit_label=topic.submit_label or None,
        fields={'issue_type': bool(topic.issue_type_list()), 'priority': topic.ask_priority,
                'date': topic.ask_date, 'assessment': topic.ask_assessment},
        other_topics=[_topic_summary(other) for other in others if other != topic],
    )


def _topics(audience, q=None):
    domain = _audience_domain(audience)
    if q and q.strip():
        q = q.strip()
        domain += ['|', '|', '|', ('name', 'ilike', q), ('sub_issues', 'ilike', q), ('issue_types', 'ilike', q),
                   ('tips', 'ilike', q)]
    return request.env['bxi.support.topic'].sudo().search(domain)


def _issue_types(topics):
    """The main form's Issue Type list: every topic's types, then Other."""
    seen, result = set(), []
    for topic in topics:
        for value in topic.issue_type_list() or [topic.name]:
            if value.lower() not in seen:
                seen.add(value.lower())
                result.append({'value': value, 'topic_key': topic.key})
    result.append({'value': OTHER_ISSUE, 'topic_key': None})
    return result


def _assessment_dict(record):
    kind = 'exam' if record._name == 'op.exam' else 'assignment'
    when = record.start_time if kind == 'exam' else record.submission_date
    return {
        'key': '%s:%s' % (kind, record.id), 'type': kind, 'id': record.id, 'name': record.name,
        'subject': record.subject_id.name or None, 'section': record.batch_id.name or None,
        'date': fields.Date.to_string(when.date()) if when else None,
    }


def _assessment_domains(env, role, user):
    """{model: domain} of the homework and exams the caller is part of."""
    env = env(su=True)
    domains = {}
    if role == 'teacher':
        faculty = env['op.faculty'].search([('user_id', '=', user.id)], limit=1)
        if not faculty:
            return domains
        # Exams of the sections the teacher has periods in or set homework for.
        batches = set()
        for model in ('op.session', 'op.assignment'):
            if model in env:
                batches |= {batch.id for (batch,) in env[model]._read_group(
                    [('faculty_id', '=', faculty.id)], ['batch_id']) if batch}
        if 'op.assignment' in env:
            domains['op.assignment'] = [('faculty_id', '=', faculty.id)]
        if 'op.exam' in env:
            domains['op.exam'] = [('batch_id', 'in', list(batches))]
    elif role in ('student', 'parent'):
        if role == 'student':
            students = env['op.student'].search([('user_id', '=', user.id)])
        else:
            students = env['op.parent'].search([('user_id', '=', user.id)]).student_ids
        if 'op.assignment' in env:
            domains['op.assignment'] = [('allocation_ids', 'in', students.ids)]
        if 'op.exam' in env:
            domains['op.exam'] = [('batch_id', 'in', students.course_detail_ids.batch_id.ids)]
    return domains


def _assessments(env, role, user):
    result = []
    for model, domain in _assessment_domains(env, role, user).items():
        order = 'start_time desc, id desc' if model == 'op.exam' else 'submission_date desc, id desc'
        result += [_assessment_dict(r) for r in env[model].sudo().search(domain, order=order, limit=MAX_ASSESSMENTS)]
    return result


def _resolve_assessment(env, role, user, key):
    """(record, error) for an "assignment:19" / "exam:4" key the caller is
    part of."""
    kind, _sep, record_id = str(key).partition(':')
    model = ASSESSMENT_KINDS.get(kind)
    if not model or not record_id.isdigit() or model not in env:
        return None, api_error('assessment must be a key from /support/ticket-options, e.g. "assignment:19".',
                               status=400, code='invalid_assessment')
    domain = _assessment_domains(env, role, user).get(model)
    record = env[model].sudo().search(domain + [('id', '=', int(record_id))], limit=1) if domain else None
    if not record:
        return None, api_error('That homework or exam is not one of yours.', status=400, code='invalid_assessment')
    return record, None


def _text_list(value, key):
    """(list, error): a JSON list, or (from a form) a JSON-array string or
    one line per item."""
    if value in (None, ''):
        return [], None
    if isinstance(value, str):
        try:
            value = json.loads(value) if value.strip().startswith('[') else value.splitlines()
        except ValueError:
            value = None
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        return None, api_error('%s must be a list of texts.' % key, status=400, code='invalid_%s' % key)
    return [item.strip() for item in value if item.strip()], None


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


def _new_ticket(role, partner, subject, description='', channel='app', tag_ids=(), extra=None):
    team = request.env.ref('bxi_teacher_support.helpdesk_team_teacher_support', raise_if_not_found=False)
    vals = dict(extra or {}, **{
        'name': subject,
        'description': description,
        'partner_id': partner.id,
        'bxi_channel': channel,
        'bxi_user_id': request.env.uid,
    })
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

    @http.route([
        '/api/v1/support/help-categories',
        '/api/v1/student/support/help-categories',
    ], type='http', auth='public', methods=['GET'], csrf=False)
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

    @http.route([
        '/api/v1/support/faqs',
        '/api/v1/student/support/faqs',
    ], type='http', auth='public', methods=['GET'], csrf=False)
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

    @http.route([
        '/api/v1/support/faqs/<int:faq_id>/files/<int:file_id>',
        '/api/v1/student/support/faqs/<int:faq_id>/files/<int:file_id>',
    ], type='http', auth='public', methods=['GET'], csrf=False)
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

    @http.route([
        '/api/v1/support/contact',
        '/api/v1/student/support/contact',
    ], type='http', auth='public', methods=['GET'], csrf=False)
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

    # -- Contact Support topics -------------------------------------------------------

    @http.route([
        '/api/v1/support/topics',
        '/api/v1/student/support/topics',
    ], type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def list_topics(self, q=None, audience=None, **kwargs):
        """Contact Support's Quick Help buttons, for the caller's role; ?q=
        is the "Search Help Topics" box (names, tick boxes, issue types and
        tips)."""
        audience, error = _caller_audience(audience)
        if error:
            return error
        return api_response({'topics': [_topic_summary(topic) for topic in _topics(audience, q)]})

    @http.route([
        '/api/v1/support/topics/<string:key>',
        '/api/v1/student/support/topics/<string:key>',
    ], type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def get_topic(self, key, **kwargs):
        """One topic's screen: tick boxes (sub_issues), the Issue Type list,
        the tips with their heading, which extra fields to show (`fields`),
        the button label and the "Other issues" buttons. Send the ticket
        with POST /support/tickets {"topic": key, ...}."""
        audience, _error = _caller_audience(None)
        topics = _topics(audience)
        topic = topics.filtered(lambda t: t.key == key)[:1]
        if not topic:
            return api_error('Topic not found.', status=404, code='not_found')
        data = _topic_dict(topic, topics)
        if topic.ask_priority:
            data['priorities'] = [{'key': k, 'label': label} for k, label, _stars in PRIORITIES]
            data['default_priority'] = DEFAULT_PRIORITY
        if topic.ask_assessment:
            role, _partner = _resolve_role(request.env, request.env.user)
            data['assessments'] = _assessments(request.env, role, request.env.user)
        return api_response(data)

    @http.route([
        '/api/v1/support/ticket-options',
        '/api/v1/student/support/ticket-options',
    ], type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def ticket_options(self, **kwargs):
        """The "Raise a support ticket" form's dropdowns: issue types (every
        topic's, then Other), priorities, related modules, the caller's
        homework and exams (for "assessment") and the screenshot limits."""
        audience, _error = _caller_audience(None)
        role, _partner = _resolve_role(request.env, request.env.user)
        return api_response({
            'issue_types': _issue_types(_topics(audience)),
            'priorities': [{'key': key, 'label': label} for key, label, _stars in PRIORITIES],
            'default_priority': DEFAULT_PRIORITY,
            'related_modules': [{'key': key, 'label': label} for key, label in RELATED_MODULES],
            'assessments': _assessments(request.env, role, request.env.user),
            'screenshots': {'max_files': MAX_SCREENSHOTS, 'max_file_mb': MAX_SCREENSHOT_BYTES // (1024 * 1024),
                            'types': list(SCREENSHOT_TYPES)},
        })

    # -- tickets ------------------------------------------------------------------

    @http.route([
        '/api/v1/support/tickets',
        '/api/v1/student/support/tickets',
    ], type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def list_tickets(self, status=None, limit=None, **kwargs):
        """The caller's tickets, newest first: number (#0847), issue type and
        status open|resolved (Ticket Status). ?status=open|resolved filters;
        ?limit= the first few (View All Tickets drops it)."""
        if status not in (None, '', 'open', 'resolved'):
            return api_error('status must be open or resolved.', status=400, code='invalid_status')
        page_limit = None
        if limit not in (None, ''):
            page_limit, error = parse_int(limit, 'limit')
            if error:
                return error
            if page_limit < 1:
                return api_error('limit must be 1 or more.', status=400, code='invalid_limit')
            page_limit = min(page_limit, MAX_LIMIT)
        _role, partner = _resolve_role(request.env, request.env.user)
        domain = [('partner_id', '=', partner.id)]
        if status:
            domain.append(('stage_id.fold', '=', status == 'resolved'))
        Ticket = request.env['helpdesk.ticket'].sudo()
        tickets = Ticket.search(domain, order='create_date desc, id desc', limit=page_limit)
        return api_response({'tickets': [_ticket_summary(t) for t in tickets]},
                            meta={'total': Ticket.search_count(domain)})

    @http.route([
        '/api/v1/support/tickets/<int:ticket_id>',
        '/api/v1/student/support/tickets/<int:ticket_id>',
    ], type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def get_ticket(self, ticket_id, **kwargs):
        ticket, partner = _own_ticket(ticket_id)
        if not ticket:
            return api_error('Ticket not found.', status=404, code='ticket_not_found')
        return api_response(_ticket_detail(ticket, partner))

    @http.route([
        '/api/v1/support/tickets/<int:ticket_id>/files/<int:file_id>',
        '/api/v1/student/support/tickets/<int:ticket_id>/files/<int:file_id>',
    ], type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def ticket_file(self, ticket_id, file_id, **kwargs):
        """A screenshot sent with one of the caller's tickets."""
        ticket, _partner = _own_ticket(ticket_id)
        attachment = _screenshots(ticket).filtered(lambda a: a.id == file_id) if ticket else None
        if not attachment:
            return api_error('File not found.', status=404, code='not_found')
        return api_file_response(base64.b64decode(attachment.datas or b''), attachment.name,
                                 attachment.mimetype or 'application/octet-stream')

    @http.route([
        '/api/v1/support/tickets/<int:ticket_id>/messages',
        '/api/v1/student/support/tickets/<int:ticket_id>/messages',
    ], type='http', auth='public', methods=['GET'], csrf=False)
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

    @http.route([
        '/api/v1/support/tickets',
        '/api/v1/student/support/tickets',
    ], type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def create_ticket(self, **kwargs):
        """JSON or multipart. {"subject", "description", "category_tag_id",
        "channel": app|email|chat} - Email Support sends channel "email".
        Contact Support adds: "topic" (a key from /support/topics),
        "issue_type", "sub_issues" (the ticked boxes), "priority"
        (low|normal|high|urgent), "related_module", "date" (YYYY-MM-DD),
        "assessment" ("assignment:19" from /support/ticket-options) and up
        to 5 screenshots (multipart files, or JSON "attachments" [{name,
        data (base64), mimetype}]), 5 MB each. "subject" may be left out
        when a topic, issue type or ticked box says what it is about."""
        payload, files, error = parse_request(max_bytes=MAX_SCREENSHOT_BYTES)
        if error:
            return error
        role, partner = _resolve_role(request.env, request.env.user)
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

        extra, error = self._ticket_details(payload, role, tag_ids)
        if error:
            return error
        if len(files) > MAX_SCREENSHOTS:
            return api_error('Send %s screenshots at most.' % MAX_SCREENSHOTS, status=400, code='too_many_files')
        for file in files:
            if file['mimetype'] not in SCREENSHOT_TYPES:
                return api_error('Screenshots must be images (PNG, JPEG, WebP, GIF or HEIC).', status=400,
                                 code='invalid_file_type')

        subject = payload.get('subject')
        subject = subject.strip()[:200] if isinstance(subject, str) else ''
        if not subject:
            about = [extra.get('bxi_issue_type')] if extra.get('bxi_issue_type') else \
                (extra.get('bxi_sub_issues') or '').splitlines()
            topic = request.env['bxi.support.topic'].sudo().browse(extra.get('bxi_topic_id'))
            subject = ': '.join(part for part in (topic.name if topic else '', ', '.join(about)) if part)[:200]
        if not subject:
            return api_error('subject is required.', status=400, code='missing_subject')

        ticket = _new_ticket(role, partner, subject, description, channel, tag_ids, extra)
        if files:
            request.env['ir.attachment'].sudo().create([{
                'name': file['name'], 'raw': file['content'], 'mimetype': file['mimetype'],
                'res_model': 'helpdesk.ticket', 'res_id': ticket.id,
            } for file in files])
        return api_response(dict(_ticket_detail(ticket, partner), role=role))

    def _ticket_details(self, payload, role, tag_ids):
        """(vals, error): the Contact Support fields of a new ticket; adds
        the topic's tag to `tag_ids`."""
        env = request.env
        vals = {}
        topic = env['bxi.support.topic']
        key = payload.get('topic')
        if key not in (None, ''):
            audience = role or 'all'
            topic = _topics(audience).filtered(lambda t: t.key == key)[:1]
            if not topic:
                return None, api_error('Unknown topic.', status=400, code='invalid_topic')
            vals['bxi_topic_id'] = topic.id
            if topic.tag_id:
                tag_ids.append(topic.tag_id.id)

        issue_type = payload.get('issue_type')
        if issue_type not in (None, ''):
            if not isinstance(issue_type, str):
                return None, api_error('issue_type must be text.', status=400, code='invalid_issue_type')
            allowed = topic.issue_type_list() if topic else \
                [item['value'] for item in _issue_types(_topics(role or 'all'))]
            allowed = allowed + [OTHER_ISSUE]
            match = next((value for value in allowed if value.lower() == issue_type.strip().lower()), None)
            if not match:
                return None, api_error('issue_type must be one of: %s.' % ', '.join(allowed), status=400,
                                       code='invalid_issue_type')
            vals['bxi_issue_type'] = match

        sub_issues, error = _text_list(payload.get('sub_issues'), 'sub_issues')
        if error:
            return None, error
        if sub_issues:
            if not topic:
                return None, api_error('sub_issues need a topic.', status=400, code='invalid_sub_issues')
            choices = {value.lower(): value for value in topic.sub_issue_list()}
            unknown = [item for item in sub_issues if item.lower() not in choices]
            if unknown:
                return None, api_error('Unknown sub_issues: %s.' % ', '.join(unknown), status=400,
                                       code='invalid_sub_issues')
            vals['bxi_sub_issues'] = '\n'.join(dict.fromkeys(choices[item.lower()] for item in sub_issues))

        priority = payload.get('priority')
        if priority not in (None, ''):
            stars = next((stars for k, _label, stars in PRIORITIES if k == priority), None)
            if stars is None:
                return None, api_error('priority must be one of: %s.' % ', '.join(k for k, _l, _s in PRIORITIES),
                                       status=400, code='invalid_priority')
            vals['priority'] = stars
        else:
            vals['priority'] = dict((k, stars) for k, _label, stars in PRIORITIES)[DEFAULT_PRIORITY]

        module = payload.get('related_module')
        if module not in (None, ''):
            if module not in dict(RELATED_MODULES):
                return None, api_error('related_module must be one of: %s.' % ', '.join(dict(RELATED_MODULES)),
                                       status=400, code='invalid_related_module')
            vals['bxi_related_module'] = module

        date = payload.get('date')
        if date not in (None, ''):
            try:
                vals['bxi_issue_date'] = fields.Date.to_date(date) if isinstance(date, str) else None
            except ValueError:
                vals['bxi_issue_date'] = None
            if not vals['bxi_issue_date']:
                return None, api_error('date must be YYYY-MM-DD.', status=400, code='invalid_date')
            if vals['bxi_issue_date'] > fields.Date.context_today(env.user):
                return None, api_error('date cannot be in the future.', status=400, code='invalid_date')

        assessment = payload.get('assessment')
        if assessment not in (None, ''):
            record, error = _resolve_assessment(env, role, env.user, assessment)
            if error:
                return None, error
            vals['bxi_assessment'] = '%s,%s' % (record._name, record.id)

        if not (payload.get('subject') or vals.get('bxi_topic_id') or vals.get('bxi_issue_type')
                or vals.get('bxi_sub_issues')):
            return None, api_error('subject is required.', status=400, code='missing_subject')
        return vals, None

    @http.route([
        '/api/v1/support/tickets/<int:ticket_id>/reply',
        '/api/v1/student/support/tickets/<int:ticket_id>/reply',
    ], type='http', auth='public', methods=['POST'], csrf=False)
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

    @http.route([
        '/api/v1/support/chat',
        '/api/v1/student/support/chat',
    ], type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def get_chat(self, **kwargs):
        """The caller's open chat with its messages, or null."""
        _role, partner = _resolve_role(request.env, request.env.user)
        ticket = self._open_chat(partner)
        return api_response(self._chat_dict(ticket, partner))

    @http.route([
        '/api/v1/support/chat',
        '/api/v1/student/support/chat',
    ], type='http', auth='public', methods=['POST'], csrf=False)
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
