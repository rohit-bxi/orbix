# -*- coding: utf-8 -*-

{
    'name': 'Orbix Help & Support',
    'version': '19.0.1.3.0',
    'category': 'Education',
    'summary': 'Student/Parent/Teacher support tickets (via the generic helpdesk app) and a simple FAQ list, via the Orbix API',
    'description': """
        Orbix Help & Support
        ==============================
        Backend-only, consumed via the Orbix API layer (bxi_api). Two
        small pieces:

        - Configures one shared "Help & Support" helpdesk team plus the 6
          category tags the Figma design specifies (Account & Profile,
          Technical Errors, Timetable & Calendar, Assignments &
          Evaluation, Attendance & Reports, Login Issues) and 3 role tags
          (Student, Parent, Teacher), and exposes create-ticket /
          list-my-tickets / ticket-detail / reply endpoints over the
          existing helpdesk app - no new ticketing engine. The caller's
          role (student/parent/teacher) is auto-resolved from the
          logged-in user.
        - A small `bxi.faq` model (question, answer, category, audience,
          order) with a list endpoint filterable by audience and searchable.
        - The support desk's contact details and opening hours (company
          settings) for the app's Contact Support / Support Hours.
        - Help categories (the Help screen's cards), featured FAQs with
          video guides, and Live Chat on top of a helpdesk ticket: the
          desk's public replies are pushed to the app.
        - Contact Support's Quick Help topics (`bxi.support.topic`): tick
          boxes, issue types, tips and the extra fields each one asks for;
          tickets keep the topic, issue type, ticked issues, priority,
          related module, date, assessment and screenshots.
    """,
    'author': 'BXI Technology Pvt. Ltd.',
    'maintainer': 'BXI Technology Pvt. Ltd.',
    'website': 'https://bxitech.com/',
    'depends': [
        'base',
        'bxi_api',
        'bxi_notification_gateway',
        'helpdesk',
        'openeducat_core',
        'openeducat_parent',
    ],
    'data': [
        'security/ir.model.access.csv',
        'data/helpdesk_team_data.xml',
        'data/help_data.xml',
        'data/support_topic_data.xml',
        'views/faq_views.xml',
        'views/help_category_views.xml',
        'views/support_topic_views.xml',
        'views/helpdesk_ticket_views.xml',
        'views/res_company_views.xml',
    ],
    'installable': True,
    'application': False,
    'license': 'OPL-1',
}
