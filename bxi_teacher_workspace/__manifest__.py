# -*- coding: utf-8 -*-

{
    'name': 'Teacher Workspace',
    'version': '19.0.1.3.0',
    'category': 'Education',
    'summary': 'AI assistant, assignment generator, auto notes, visual content and review tools for teachers',
    'description': """
        Teacher Workspace
        =================
        The records behind the teacher app's screens.

        - AI assistant: chats with files, projects (folders) and a library
          of what was saved from a chat as a lesson plan, an assignment or
          notes. It uses the AI connection set up for test questions.
        - Assignment Generator: an online test kept as a draft with the
          assignment's type, difficulty, due date, instructions and
          reference files; true/false and case-based questions; templates;
          publishing as an online test or as homework with a question paper.
        - Submission review: letter grade, comments, a saved draft review,
          late hand-ins and reminders to students who have not handed in.
        - Auto Notes: notes written by the AI in a chosen style, approved by
          the teacher, linked to the period they were taught in and hidden
          from students until wanted; a Word download.
        - Interactive Visual Content: diagrams, animations, charts and
          simulations with labels and interaction settings.
        - Curriculum subject cards: board code, syllabus year, exam
          duration, total marks and exam date per curriculum subject.
        - Teacher notifications: work handed in, lesson plan reviewed,
          marks still to enter and tests tomorrow.
    """,
    'author': 'BXI Technology Pvt. Ltd.',
    'maintainer': 'BXI Technology Pvt. Ltd.',
    'website': 'https://bxitech.com/',
    'depends': [
        'bxi_academic_planner',
        'bxi_assessment_hub',
        'bxi_lesson_plan',
        'bxi_student_learning',
        'bxi_notification_gateway',
        'openeducat_assignment',
        'openeducat_exam',
        'calendar',
    ],
    'data': [
        'security/ir.model.access.csv',
        'security/rules.xml',
        'data/ir_cron_data.xml',
        'report/reports.xml',
        'report/assignment_paper.xml',
        'report/instant_report.xml',
        'report/curriculum_report.xml',
        'report/teacher_timetable.xml',
        'views/curriculum_subject_views.xml',
        'views/visual_content_views.xml',
        'views/ai_views.xml',
        'views/assignment_views.xml',
        'views/menus.xml',
    ],
    'installable': True,
    'application': False,
    'license': 'OPL-1',
}
