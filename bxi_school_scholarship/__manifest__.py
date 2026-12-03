# -*- coding: utf-8 -*-

{
    'name': 'School Scholarship Management',
    'version': '19.0.1.1.0',
    'category': 'Education',
    'summary': 'Assign, track and report scholarships awarded to students against their fee structure',
    'description': """
        School Scholarship Management
        ==============================
        - Scholarship Programs (Configuration master data): named scholarships
          per type (Merit, Need-Based, Sports, Academic Excellence, ...) with
          default coverage settings.
        - Student Scholarship: assign a scholarship to a student with
          coverage (percentage or fixed amount, optionally capped), a staff
          entered fee breakdown snapshot, a validity period, an approval
          workflow, a supporting-document checklist and uploads.
        - Fee breakdown is entered on the scholarship record itself; once
          approved it is pushed onto the matching bxi_fee_management fee
          lines as a waiver, so it reduces what actually gets billed.
        - Guarded removal wizard showing the financial impact before
          archiving a scholarship.
        - Printable scholarship report (PDF).
        - Smart button on the Student form; list/search filterable by
          Class, Section, Scholarship and Approval Status.
        - Scholarship Statistics & Analytics dashboard: KPIs, budget
          utilization, type/class distribution and monthly disbursement
          trend, all computed live from program budgets and approved
          awards.
        - Student app: programs with deadline, award, eligibility,
          application process and resources; families apply with an essay
          and documents, the office ticks interview steps and decides.
    """,
    'author': 'BXI Technology Pvt. Ltd.',
    'maintainer': 'BXI Technology Pvt. Ltd.',
    'website': 'https://bxitech.com/',
    'depends': [
        'base',
        'mail',
        'product',
        'openeducat_core',
        'openeducat_fees',
        'bxi_fee_management',
    ],
    'data': [
        'security/scholarship_groups.xml',
        'security/scholarship_security.xml',
        'security/ir.model.access.csv',
        'data/ir_sequence_data.xml',
        'views/scholarship_program_views.xml',
        'views/student_scholarship_views.xml',
        'views/op_student_views.xml',
        'wizard/scholarship_remove_wizard_views.xml',
        'report/scholarship_report.xml',
        'report/scholarship_report_template.xml',
        'report/scholarship_family_reports.xml',
        'views/scholarship_dashboard_actions.xml',
        'views/scholarship_menu.xml',
    ],
    'assets': {
        'web.assets_backend': [
            'bxi_school_scholarship/static/src/scholarship_dashboard/**/*',
        ],
    },
    'installable': True,
    'application': True,
    'license': 'OPL-1',
}
