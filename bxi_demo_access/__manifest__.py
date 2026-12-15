# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
{
    'name': 'Orbix Demo Access',
    'version': '19.0.1.0.0',
    'category': 'Education',
    'summary': 'Self-registration for a time-limited demo login (student, teacher or parent)',
    'description': """
        Orbix Demo Access
        =================
        For the demo database only - never install it on a school's live database.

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
    ],
    'data': [
        'security/ir.model.access.csv',
        'data/mail_templates.xml',
        'data/ir_cron_data.xml',
        'views/demo_registration_views.xml',
        'views/res_config_settings_views.xml',
    ],
    'installable': True,
    'application': False,
}
