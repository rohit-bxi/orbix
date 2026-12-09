# -*- coding: utf-8 -*-

{
    'name': 'Orbix Orientation & Classroom Lectures',
    'version': '19.0.1.3.0',
    'category': 'Education',
    'summary': 'The student app\'s Orientation Program and Classroom Lectures screens',
    'description': """
        Orbix Orientation & Classroom Lectures
        ======================================
        Staff prepare orientation programs and lecture courses as eLearning
        courses; here they are linked to the school's own classes, sections,
        subjects and teachers, so a student sees them without joining.

        - Videos (links), live classes with a start and end time, learning
          objectives and course materials.
        - Progress, time spent and completion per student.
        - A student's private lecture notes, questions to the teacher and
          share links.
        - The in-person orientation: days and sessions, what to bring,
          contacts, the schedule as a PDF and a calendar file, and the
          days on the Smart Calendar.
    """,
    'author': 'BXI Technology Pvt. Ltd.',
    'maintainer': 'BXI Technology Pvt. Ltd.',
    'website': 'https://bxitech.com/',
    'depends': [
        'bxi_api',
        'bxi_api_support',
        'bxi_elearning_api',
        'bxi_student_learning',
        'bxi_academic_management',
    ],
    'data': [
        'security/ir.model.access.csv',
        'security/student_lectures_security.xml',
        'views/slide_views.xml',
        'views/progress_views.xml',
        'views/menus.xml',
        'report/orientation_schedule.xml',
    ],
    'installable': True,
    'application': False,
    'license': 'OPL-1',
}
