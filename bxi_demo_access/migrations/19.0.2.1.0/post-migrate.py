# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""2.1: a person's rows in a class carry the demo mark too. Rows that
already exist take it from their student (or, for app attendance, from
the student's attendance employee)."""

BY_STUDENT = ('op_student_course', 'op_attendance_line', 'op_exam_attendees', 'op_marksheet_line',
              'op_result_line', 'op_assignment_sub_line')


def migrate(cr, version):
    for table in BY_STUDENT:
        cr.execute(f"""
            UPDATE {table} row SET is_demo = TRUE, demo_owner = s.demo_owner
              FROM op_student s
             WHERE s.id = row.student_id AND s.is_demo AND row.is_demo IS NOT TRUE""")
    cr.execute("""
        UPDATE hr_attendance row SET is_demo = TRUE, demo_owner = e.demo_owner
          FROM hr_employee e
         WHERE e.id = row.employee_id AND e.is_demo AND row.is_demo IS NOT TRUE""")
