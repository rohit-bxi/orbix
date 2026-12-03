# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""Opens the files and pictures behind the signed links of the screens."""
from odoo import http
from odoo.http import request

from odoo.addons.bxi_api.controllers.auth import api_error
from odoo.addons.bxi_api_support.controllers.file_links import open_link, send_stream

from .common import FILE_SCOPE, IMAGE_SCOPE


def _lessons(student, channel):
    """The published lessons of `channel`, or None when the student may not
    see it."""
    if channel not in request.env['slide.channel']._bxi_for_student(student, channel.bxi_kind):
        return None
    return channel._bxi_lessons()


class BxiStudentLearningFilesController(http.Controller):

    @http.route('/api/v1/student/learning/files/<int:material_id>', type='http', auth='public', methods=['GET'],
                csrf=False)
    def open_file(self, material_id, token=None, download=None, **kwargs):
        """A file (no login header): 403 invalid_link or link_expired, 404
        once the student may not see the course."""
        gone = api_error('File not found.', status=404, code='not_found')
        material = request.env['bxi.learning.material'].sudo().browse(material_id).exists()
        student, error = open_link(FILE_SCOPE, token, material.channel_id.id, material_id, gone)
        if error:
            return error
        lessons = _lessons(student, material.channel_id)
        if lessons is None or (material.slide_id and material.slide_id not in lessons) or not material.file:
            return gone
        stream = request.env['ir.binary'].sudo()._get_stream_from(material, 'file', filename=material._file_title())
        return send_stream(stream, download)

    @http.route('/api/v1/student/learning/images/<int:lesson_id>', type='http', auth='public', methods=['GET'],
                csrf=False)
    def open_image(self, lesson_id, token=None, **kwargs):
        """A lesson's picture (no login header)."""
        gone = api_error('Image not found.', status=404, code='not_found')
        lesson = request.env['slide.slide'].sudo().browse(lesson_id).exists()
        student, error = open_link(IMAGE_SCOPE, token, lesson.channel_id.id, lesson_id, gone)
        if error:
            return error
        if lesson not in (_lessons(student, lesson.channel_id) or lesson.browse()) or not lesson.image_1920:
            return gone
        return send_stream(request.env['ir.binary'].sudo()._get_image_stream_from(lesson, 'image_1920', width=1024),
                           None)
