# -*- coding: utf-8 -*-

{
    'name': 'Academic Planner',
    'version': '19.0.1.0.0',
    'category': 'Education',
    'summary': 'Syllabus chapters, progress per section, and the school calendar\'s effect on lessons',
    'description': """
        Academic Planner
        ================
        The teacher app's Academic Planner and Academic Calendar Integration
        screens.

        - Syllabus chapters for each class and subject in an academic year,
          with planned dates and periods, optionally linked to a curriculum.
        - Progress per section: a teacher marks each chapter in progress or
          done; a chapter past its end date and not done is delayed.
        - Lesson plans linked to a chapter and a section, and marked taught.
        - Online tests and exams linked to the chapters they cover; an exam
          says whether teaching continues during it.
        - Holidays, events and parent-teacher meetings say how they affect
          lessons, and can be locked.
        - Auto Adjust: when a holiday, an exam, an event or a PTM takes
          school days from a section, its remaining chapters move later by
          the days lost. Lesson plans keep their dates and show a conflict.
    """,
    'author': 'BXI Technology Pvt. Ltd.',
    'maintainer': 'BXI Technology Pvt. Ltd.',
    'website': 'https://bxitech.com/',
    'depends': [
        'bxi_academic_management',
        'bxi_lesson_plan',
        'bxi_assessment_hub',
        'bxi_class_timetable_inhencement',
        'bxi_school_event_management',
    ],
    'data': [
        'security/ir.model.access.csv',
        'views/chapter_views.xml',
        'views/calendar_views.xml',
        'views/lesson_plan_views.xml',
        'views/res_config_settings_views.xml',
        'views/menus.xml',
    ],
    'installable': True,
    'application': False,
    'license': 'OPL-1',
}
