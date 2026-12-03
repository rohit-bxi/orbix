# -*- coding: utf-8 -*-

{
    'name': 'Academic Management',
    'version': '19.0.4.3.0',
    'category': 'Education',
    'summary': 'Curriculum boards, class assignment, smart books and subject-teacher mapping',
    'description': """
        Academic Management
        ====================
        - Curriculum: define curriculum boards (e.g. CBSE, ICSE, State Board), assign Classes to
          them, map Projects, and take a curriculum through a draft/approved/rejected review with
          an optional lock that freezes its Board and Assigned Classes
        - Smart Book: curriculum-linked books, built on the existing Library media model
        - Subject Mapping: map Subject + Class + Curriculum to a Teacher
        - Exams: one exam across several classes, kept in step with a draft exam session per class
        - Event: schedule Parent-Teacher Meetings for one or more Classes
        - Meeting requests from parents, and the teachers' report card remarks
    """,
    'author': 'BXI Technology Pvt. Ltd.',
    'maintainer': 'BXI Technology Pvt. Ltd.',
    'website': 'https://bxitech.com/',
    'depends': [
        'base',
        'mail',
        'hr_holidays',
        'openeducat_core',
        'openeducat_library',
        'openeducat_exam',
    ],
    'data': [
        'security/academic_management_groups.xml',
        'security/ir.model.access.csv',
        'security/academic_management_security.xml',
        'data/mail_template_data.xml',
        'data/exam_schedule_data.xml',
        'views/board_views.xml',
        'views/curriculum_views.xml',
        'views/media_curriculum_views.xml',
        'views/subject_mapping_views.xml',
        'views/ptm_meeting_views.xml',
        'views/report_card_views.xml',
        'views/holiday_views.xml',
        'views/exam_schedule_views.xml',
        'views/academic_management_menu.xml',
    ],
    'installable': True,
    'application': False,
    'license': 'OPL-1',
}
