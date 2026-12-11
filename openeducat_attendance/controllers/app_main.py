###############################################################################
#
#    OpenEduCat Inc
#    Copyright (C) 2009-TODAY OpenEduCat Inc(<https://www.openeducat.org>).
#
#    This program is free software: you can redistribute it and/or modify
#    it under the terms of the GNU Lesser General Public License as
#    published by the Free Software Foundation, either version 3 of the
#    License, or (at your option) any later version.
#
#    This program is distributed in the hope that it will be useful,
#    but WITHOUT ANY WARRANTY; without even the implied warranty of
#    MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
#    GNU Lesser General Public License for more details.
#
#    You should have received a copy of the GNU Lesser General Public License
#    along with this program.  If not, see <http://www.gnu.org/licenses/>.
#
###############################################################################

from odoo import fields, http
from odoo.http import request


class OpAttendanceController(http.Controller):

    @http.route(['/openeducat-attendance/take-attendance'], type='jsonrpc',
                auth='user', methods=['POST'])
    def create_attendance_lines(self, **post):
        """Mark every enrolled student without a line on the sheet as
        present. Runs as the logged-in user, so attendance access rights
        and record rules decide which sheets they may fill in."""
        try:
            sheet_id = int(post.get('attendance_sheet_id') or 0)
        except (TypeError, ValueError):
            return False
        if not sheet_id:
            return True
        env = request.env
        sheet = env['op.attendance.sheet'].browse(sheet_id).exists()
        if not sheet:
            return False
        sheet.check_access('write')
        attend_lines = env['op.attendance.line']
        all_student_search = env['op.student'].search(
            [('course_detail_ids.course_id', '=',
              sheet.register_id.course_id.id),
             ('course_detail_ids.batch_id', '=',
              sheet.register_id.batch_id.id)])
        attendance_lines = attend_lines.search(
            [('attendance_id', '=', sheet.id)])
        remaining_students = set(all_student_search.ids).difference(
            attendance_lines.student_id.ids)
        for student in remaining_students:
            attend_lines.create({
                'attendance_id': sheet.id,
                'student_id': student,
                'attendance_date': fields.Date.today(),
                'present': True
            })
        return True
