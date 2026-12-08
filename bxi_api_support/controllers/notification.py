# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
from datetime import timedelta

from odoo import fields, http
from odoo.http import request

from odoo.addons.bxi_api.controllers.auth import api_error, api_response, require_auth

from .assignment import DONE_SUBMISSION_STATES, _student_tasks
from .common import date_str, get_app_student, get_own_faculty, parse_pagination, json_body

PLATFORMS = ('android', 'ios', 'web')

# The Notifications screen's tabs, by the category each notification is
# created with (bxi_api_support/models/push_triggers.py and the student
# app's notes, doubts and community). Anything else is "system".
TABS = {
    'assignments': ('homework', 'project', 'homework_reminder', 'study_reminder', 'doubt', 'note', 'lecture',
                    'submission', 'lesson_plan', 'visual_content'),
    'exams': ('exam', 'result', 'marks_due', 'test_tomorrow'),
    'announcements': ('announcement', 'event', 'ptm', 'community', 'holiday'),
    'achievements': ('certificate', 'achievement'),
}
TAB_NAMES = tuple(TABS) + ('system',)
URGENT = ('absence', 'fee_due', 'security', 'marks_due')
# Urgent only while the homework it is about is still to hand in.
URGENT_WHILE_OPEN = ('homework_reminder',)
TAB_LABELS = {'assignments': 'Assignment', 'exams': 'Exam', 'announcements': 'Announcement',
              'achievements': 'Achievement', 'system': 'System'}

# The card's button: category -> (button label, app screen). The app opens
# `screen` with the notification's res_model / res_id.
ACTIONS = {
    'homework': ('View Assignment', 'assignment'),
    'project': ('View Project', 'project'),
    'homework_reminder': ('View Assignment', 'assignment'),
    'study_reminder': ('View Tasks', 'tasks'),
    'doubt': ('View Doubt', 'doubt'),
    'note': ('View Note', 'note'),
    'lecture': ('Watch Lecture', 'lecture'),
    'exam': ('View Details', 'exam_schedule'),
    'result': ('View Results', 'results'),
    'announcement': ('Read More', 'announcement'),
    'holiday': ('Read More', 'calendar'),
    'event': ('View Event', 'event'),
    'ptm': ('View Details', 'ptm'),
    'community': ('View Post', 'community_post'),
    'certificate': ('View Certificate', 'certificate'),
    'achievement': ('View Badge', 'badge'),
    'app_update': ('Update Now', 'app_update'),
    'system': ('Read More', 'notification'),
    'absence': ('View Attendance', 'attendance'),
    'fee_due': ('Pay Now', 'fees'),
    'message': ('Open Chat', 'messages'),
    'scholarship_reminder': ('Apply Now', 'scholarship'),
    'document': ('View Document', 'documents'),
    'meeting': ('View Details', 'meeting'),
    'security': ('Review', 'security'),
    'face_login': ('Review', 'security'),
    # Teachers.
    'submission': ('Review', 'submission_review'),
    'lesson_plan': ('View Lesson Plan', 'lesson_plan'),
    'marks_due': ('Enter Marks', 'exam_marks'),
    'test_tomorrow': ('View Details', 'exam_management'),
    'visual_content': ('View Content', 'visual_content'),
}


def _tab(category):
    return next((tab for tab, categories in TABS.items() if category in categories), 'system')


def _tab_domain(tab):
    if tab == 'system':
        return ['|', ('category', '=', False), ('category', 'not in', [c for cs in TABS.values() for c in cs])]
    return [('category', 'in', list(TABS[tab]))]


def _open_homework_ids(env, user, assignment_ids):
    """The homework among assignment_ids that the user's own student (or,
    for a parent, every linked child it was set for) has not handed in and
    that is not yet past due."""
    if not assignment_ids:
        return set()
    students = user._bxi_school_context()['students']
    assignments = env['op.assignment'].sudo().browse(list(assignment_ids)).exists().filtered(
        lambda a: a.state == 'publish' and (not a.submission_date or a.submission_date >= fields.Datetime.now()))
    done = {(s.assignment_id.id, s.student_id.id) for s in env['op.assignment.sub.line'].sudo().search([
        ('assignment_id', 'in', assignments.ids), ('state', 'in', DONE_SUBMISSION_STATES)])}
    return {a.id for a in assignments
            if any((a.id, s.id) not in done for s in a.allocation_ids & students)}


def _urgent_ids(env, notifications):
    """Ids of the notifications that show the Urgent badge."""
    urgent = {n.id for n in notifications if n.category in URGENT}
    open_ids = _open_homework_ids(env, env.user, {
        n.res_id for n in notifications if n.category in URGENT_WHILE_OPEN and n.res_model == 'op.assignment'})
    urgent |= {n.id for n in notifications if n.category in URGENT_WHILE_OPEN and n.res_id in open_ids}
    return urgent


def _notification_dict(notification, urgent_ids=None):
    if urgent_ids is None:
        urgent_ids = _urgent_ids(notification.env, notification)
    tab = _tab(notification.category)
    urgent = notification.id in urgent_ids
    label, screen = ACTIONS.get(notification.category, ('View Details', None))
    return {
        'id': notification.id,
        'title': notification.title,
        'body': notification.body or None,
        'category': notification.category or None,
        'res_model': notification.res_model or None,
        'res_id': notification.res_id or None,
        'created_at': date_str(notification.create_date),
        'read_at': date_str(notification.read_at),
        'is_read': bool(notification.read_at),
        'tab': tab,
        'urgent': urgent,
        # The card's badge ("Urgent" outranks the tab's own label).
        'label': 'Urgent' if urgent else TAB_LABELS[tab],
        'action': {
            'label': label,
            'screen': screen or notification.category or None,
            'res_model': notification.res_model or None,
            'res_id': notification.res_id or None,
        },
    }


def _teacher_quick_actions(env):
    """The teacher's Quick Actions: hand-ins to review, reviewed today,
    papers to mark and classes today (0 for anyone else)."""
    teacher = get_own_faculty(env)
    if not teacher:
        return {'submissions_to_review': 0, 'reviewed_today': 0, 'marks_to_enter': 0, 'classes_today': 0}
    today = fields.Date.context_today(env.user)
    start, end = env['bxi.academic.planner'].sudo()._utc_bounds(today, today)
    Line = env['op.assignment.sub.line'].sudo()
    return {
        'submissions_to_review': Line.search_count([('assignment_id.faculty_id', '=', teacher.id),
                                                    ('state', '=', 'submit')]),
        'reviewed_today': Line.search_count([('assignment_id.faculty_id', '=', teacher.id), ('state', '=', 'accept'),
                                             ('bxi_reviewed_on', '>=', start), ('bxi_reviewed_on', '<=', end)]),
        'marks_to_enter': env['op.exam'].sudo().search_count([('responsible_id', 'in', teacher.ids),
                                                              ('state', '=', 'held')]),
        'classes_today': env['op.session'].sudo().search_count([('faculty_id', '=', teacher.id),
                                                                ('session_date', '=', today),
                                                                ('state', '!=', 'cancel')]),
    }


def _teacher_task_counts(env, teacher):
    """A teacher's Assignments and Completed quick actions: their published
    homework due in the next two days, and their homework that closed in
    the last 30 days (past due, or marked finished) with every hand-in
    reviewed."""
    now = fields.Datetime.now()
    Assignment = env['op.assignment'].sudo()
    due_soon = Assignment.search_count([
        ('faculty_id', '=', teacher.id), ('state', '=', 'publish'),
        ('submission_date', '>=', now), ('submission_date', '<=', now + timedelta(days=2))])
    closed = Assignment.search([
        ('faculty_id', '=', teacher.id), ('state', 'in', ('publish', 'finish')),
        ('submission_date', '>=', now - timedelta(days=30)),
        '|', ('state', '=', 'finish'), ('submission_date', '<', now)])
    waiting = set(env['op.assignment.sub.line'].sudo().search(
        [('assignment_id', 'in', closed.ids), ('state', '=', 'submit')]).assignment_id.ids)
    return {'assignments_due_soon': due_soon, 'completed_tasks': len([a for a in closed if a.id not in waiting])}


class BxiApiSupportNotificationController(http.Controller):

    @http.route('/api/v1/devices/register', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def register_device(self, **kwargs):
        """Call after every login (and whenever FCM rotates the token)."""
        payload = json_body() or {}
        fcm_token = (payload.get('fcm_token') or '').strip()
        platform = payload.get('platform') or 'android'
        if not fcm_token:
            return api_error('fcm_token is required.', status=400, code='missing_fcm_token')
        if platform not in PLATFORMS:
            return api_error('platform must be one of %s.' % ', '.join(PLATFORMS), status=400, code='invalid_platform')
        device = request.env['bxi.api.device']._register_device(
            request.env.user, fcm_token, platform=platform,
            device_name=payload.get('device_name'), app_version=payload.get('app_version'))
        return api_response({'device_id': device.id, 'registered': True})

    @http.route('/api/v1/devices/unregister', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def unregister_device(self, **kwargs):
        """Call on logout so the phone stops receiving this user's pushes."""
        payload = json_body() or {}
        fcm_token = (payload.get('fcm_token') or '').strip()
        if not fcm_token:
            return api_error('fcm_token is required.', status=400, code='missing_fcm_token')
        devices = request.env['bxi.api.device'].sudo().search([
            ('fcm_token', '=', fcm_token), ('user_id', '=', request.env.user.id),
        ])
        devices.write({'active': False})
        return api_response({'unregistered': bool(devices)})

    @http.route('/api/v1/notifications', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def list_notifications(self, unread=None, category=None, tab=None, **kwargs):
        """?tab=assignments|exams|announcements|achievements|system (the
        screen's tabs), ?category=, ?unread=1."""
        limit, offset, error = parse_pagination(kwargs)
        if error:
            return error
        domain = [('user_id', '=', request.env.user.id)]
        if unread in ('1', 'true', 'True'):
            domain.append(('read_at', '=', False))
        if category:
            domain.append(('category', '=', category))
        if tab:
            if tab not in TAB_NAMES:
                return api_error('tab must be one of %s.' % ', '.join(TAB_NAMES), status=400, code='invalid_tab')
            domain += _tab_domain(tab)
        Notification = request.env['bxi.notification'].sudo()
        total = Notification.search_count(domain)
        notifications = Notification.search(domain, limit=limit, offset=offset)
        urgent_ids = _urgent_ids(request.env, notifications)
        return api_response(
            {'notifications': [_notification_dict(n, urgent_ids) for n in notifications]},
            meta={'total': total, 'limit': limit, 'offset': offset,
                  'unread': Notification.search_count([('user_id', '=', request.env.user.id), ('read_at', '=', False)])})

    @http.route('/api/v1/notifications/counts', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def counts(self, student_id=None, **kwargs):
        """The Notifications screen's tab counts and Quick Actions: urgent
        (unread absence / fee / security, and unread "due soon" reminders
        for homework still to hand in), achievements (unread), and - for
        a student (or a one-child parent) - homework due within two days
        and homework completed; for a teacher, their homework due within two
        days and their homework closed in the last 30 days with every
        hand-in reviewed."""
        Notification = request.env['bxi.notification'].sudo()
        mine = [('user_id', '=', request.env.user.id)]
        tabs = {tab: Notification.search_count(mine + _tab_domain(tab)) for tab in TAB_NAMES}
        unread = mine + [('read_at', '=', False)]
        quick = {
            'urgent': len(_urgent_ids(request.env, Notification.search(
                unread + [('category', 'in', list(URGENT + URGENT_WHILE_OPEN))]))),
            'achievements': Notification.search_count(unread + _tab_domain('achievements')),
            'assignments_due_soon': 0,
            'completed_tasks': 0,
        }
        student, error = get_app_student(request.env, student_id)
        if student_id and error:
            return error
        if student:
            soon = fields.Datetime.now() + timedelta(days=2)
            tasks = _student_tasks(student)
            quick['assignments_due_soon'] = len([
                1 for a, _sub, status in tasks
                if status in ('due_today', 'upcoming') and a.submission_date and a.submission_date <= soon])
            quick['completed_tasks'] = len([1 for _a, _sub, status in tasks if status == 'completed'])
        elif get_own_faculty(request.env):
            quick.update(_teacher_task_counts(request.env, get_own_faculty(request.env)))
        quick.update(_teacher_quick_actions(request.env))
        return api_response({'all': Notification.search_count(mine), 'unread': Notification.search_count(unread),
                             'tabs': tabs, 'quick_actions': quick})

    @http.route('/api/v1/notifications/unread-count', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def unread_count(self, **kwargs):
        count = request.env['bxi.notification'].sudo().search_count([
            ('user_id', '=', request.env.user.id), ('read_at', '=', False),
        ])
        return api_response({'unread': count})

    @http.route('/api/v1/notifications/<int:notification_id>/read', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def mark_read(self, notification_id, **kwargs):
        notification = request.env['bxi.notification'].sudo().browse(notification_id)
        if not notification.exists() or notification.user_id != request.env.user:
            return api_error('Notification not found.', status=404, code='not_found')
        if not notification.read_at:
            notification.read_at = fields.Datetime.now()
        return api_response(_notification_dict(notification))

    @http.route('/api/v1/notifications/read-all', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def mark_all_read(self, **kwargs):
        unread = request.env['bxi.notification'].sudo().search([
            ('user_id', '=', request.env.user.id), ('read_at', '=', False),
        ])
        unread.write({'read_at': fields.Datetime.now()})
        return api_response({'marked_read': len(unread)})
