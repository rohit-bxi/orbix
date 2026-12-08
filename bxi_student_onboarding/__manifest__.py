# -*- coding: utf-8 -*-

{
    'name': 'Student Onboarding',
    'version': '19.0.1.7.0',
    'category': 'Education',
    'summary': 'Guided 3-step backend wizard for onboarding new students',
    'description': """
        Student Onboarding
        ===================
        - Guided 3-step intake: Basic Information, Academic Details, Upload Documents
        - Face capture reuses the existing webcam "CLICK IMAGE" widget
        - Website admission form: applications arrive here marked "Website" and,
          unless something needs the office, are admitted at once (setting)
        - On completion, creates the Student record, links/creates the father,
          mother, other person and guardian, and carries over the uploaded documents
          and the Aadhaar number
    """,
    'author': 'BXI Technology Pvt. Ltd.',
    'maintainer': 'BXI Technology Pvt. Ltd.',
    'website': 'https://bxitech.com/',
    'depends': [
        'base',
        'mail',
        'openeducat_core',
        'openeducat_parent',
        'sttl_face_attendance',
        'bxi_identity_verification',
    ],
    'data': [
        'security/ir.model.access.csv',
        'security/student_onboarding_security.xml',
        'data/ir_sequence_data.xml',
        'views/student_onboarding_views.xml',
        'views/student_view.xml',
        'views/course_view.xml',
        'views/res_config_settings_views.xml',
        'views/student_dashboard_actions.xml',
        'menu/student_onboarding_menu.xml',
    ],
    'assets': {
        'web.assets_backend': [
            'bxi_student_onboarding/static/src/student_dashboard/**/*',
        ],
    },
    'installable': True,
    'application': False,
    'license': 'OPL-1',
}
