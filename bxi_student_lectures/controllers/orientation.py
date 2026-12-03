# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""The Orientation Program screen."""
from odoo import http
from odoo.http import request

from odoo.addons.bxi_api.controllers.auth import api_response, require_auth
from odoo.addons.bxi_api_support.controllers.common import get_app_student

from .common import (
    change_progress, course_materials, find_lesson, header, lesson_row, material_row, open_lesson, progress_of,
    text_of, totals,
)

BASE = '/api/v1/student/orientation'


class BxiStudentOrientationController(http.Controller):

    @http.route(BASE, type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def orientation(self, student_id=None, **kwargs):
        """The program meant for the student - the one of their class, else
        the school's - with its modules, quick links and resources.
        `program` is null when there is none."""
        student, error = get_app_student(request.env, student_id)
        if error:
            return error
        program = request.env['slide.channel']._bxi_for_student(student, 'orientation')[:1]
        lessons = program._bxi_lessons()
        progress = progress_of(student, lessons)
        resources = course_materials(program)
        campus_map = resources.filtered(lambda m: m.kind == 'map')[:1]
        return api_response({
            'student': header(student),
            'program': {'id': program.id, 'title': program.name, 'subtitle': text_of(program.description_short)}
            if program else None,
            'progress': totals(lessons, progress),
            'modules': [lesson_row(s, number, progress.get(s.id)) for number, s in enumerate(lessons, 1)],
            'quick_links': [
                {'key': 'schedule', 'label': 'Orientation Schedule', 'url': '/api/v1/events'},
                {'key': 'campus_map', 'label': 'Campus Map',
                 'url': material_row(campus_map, student)['view_url'] if campus_map else None},
                {'key': 'faqs', 'label': 'FAQs', 'url': '/api/v1/support/faqs'},
                {'key': 'contact', 'label': 'Contact Support', 'url': '/api/v1/support/contact'},
            ],
            'resources': [material_row(m, student) for m in resources],
        })

    @http.route(BASE + '/modules/<int:module_id>', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def module(self, module_id, student_id=None, **kwargs):
        """One module: video, views, description, what you'll learn."""
        student, lesson, error = find_lesson('orientation', module_id, student_id)
        return error or open_lesson(student, lesson)

    @http.route(BASE + '/modules/<int:module_id>/progress', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def progress(self, module_id, **kwargs):
        """{"position_seconds", "watched_seconds" (played since the last
        report)}, every half minute or so and when the video is closed."""
        return change_progress('orientation', module_id, complete=False)

    @http.route(BASE + '/modules/<int:module_id>/complete', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def complete(self, module_id, **kwargs):
        """"Mark as Complete" (the student's own login)."""
        return change_progress('orientation', module_id, complete=True)
