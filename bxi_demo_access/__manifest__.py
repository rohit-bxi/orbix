# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
{
    'name': 'Orbix Demo Access',
    'version': '19.0.2.1.0',
    'category': 'Education',
    'summary': 'Self-registration for a time-limited demo login (student, teacher or parent)',
    'description': """
        Orbix Demo Access
        =================
        Demo logins inside the school's own database, kept apart from the school:
        a demo login sees only the made-up demo class (and its own copies), can call
        only the screens of the demo, and the school never sees demo records.

        - Anyone registers as a student, teacher or parent (email verified by a code)
        - The office approves or rejects each registration in the backend or the API
        - Approval creates the person from the demo database's sample student or
          teacher (their own copy of attendance, homework and results) and emails a
          one-time password
        - The login works for 15 days (setting) from approval; it is then refused
          everywhere (app API, web login) and switched off by a daily job; the copied
          sample data is deleted 30 days later
        - Reminder 3 days before the end; the office can extend or end a demo early
    """,
    'author': 'BXI Technology Pvt. Ltd.',
    'maintainer': 'BXI Technology Pvt. Ltd.',
    'website': 'https://bxitech.com/',
    'license': 'OPL-1',
    'depends': [
        'base',
        'mail',
        'bxi_api',
        'bxi_api_support',
        'bxi_people_management',
        'bxi_academic_management',
        'openeducat_core',
        'openeducat_parent',
        'openeducat_attendance',
        'openeducat_exam',
        'openeducat_assignment',
        'openeducat_timetable',
        'hr',
        'event',
        'bxi_notification_gateway',
        'bxi_school_notice',
        'bxi_school_announcement',
        'bxi_school_event_management',
        'bxi_class_timetable_inhencement',
        'bxi_lesson_plan',
        'bxi_student_learning',
        'bxi_parent_teacher_messaging',
        'bxi_teacher_workspace',
        'bxi_teacher_support',
        'bxi_assessment_hub',
        'bxi_academic_planner',
    ],
    'data': [
        'security/ir.model.access.csv',
        'security/demo_rules.xml',
        'data/mail_templates.xml',
        'data/ir_cron_data.xml',
        'data/helpdesk_data.xml',
        'views/demo_registration_views.xml',
        'views/res_config_settings_views.xml',
    ],
    'installable': True,
    'application': False,
}
