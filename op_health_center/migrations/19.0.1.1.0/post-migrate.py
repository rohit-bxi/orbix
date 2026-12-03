# -*- coding: utf-8 -*-
"""Children were given a BMI label by the adult limits: take it off. The
nurse can choose one from the growth chart."""


def migrate(cr, version):
    cr.execute("""
        UPDATE op_health_checkup c SET bmi_category = NULL
          FROM op_student s
         WHERE s.id = c.student_id AND c.bmi_category IS NOT NULL
           AND (s.birth_date IS NULL OR s.birth_date + interval '18 years' > c.checkup_date)""")
