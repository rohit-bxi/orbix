# -*- coding: utf-8 -*-
"""GPA points for the grades the school already has; any other grade is
set by hand in Grade Configuration."""

POINTS = {'A+': 4.0, 'A': 3.7, 'B+': 3.3, 'B': 3.0, 'C+': 2.3, 'C': 2.0, 'D': 1.0}


def migrate(cr, version):
    for grade, points in POINTS.items():
        cr.execute(
            "UPDATE op_grade_configuration SET grade_point = %s"
            " WHERE upper(trim(result)) = %s AND coalesce(grade_point, 0) = 0", [points, grade])
