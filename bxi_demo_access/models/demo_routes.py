# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""The app API routes a demo login may call, per role. Anything not listed
is refused (403 demo_not_available), so a route added later stays closed
to demo logins until it is checked and listed here.

Each entry is (methods, path pattern); the pattern must match the whole
path (no trailing slash). The data itself is kept apart below the routes
(demo_scope.py): these lists keep demo logins to the screens of the demo
and away from anything that acts on the school (payments, admissions,
office tools, messages to real people)."""
import re

ID = r'\d+'
GET, POST, ANY = ('GET',), ('POST',), ('GET', 'POST')

COMMON = [
    (GET, r'/auth/me'), (POST, r'/auth/logout'), (POST, r'/auth/password/change'),
    (GET, r'/auth/sessions'), (POST, r'/auth/sessions/%s/revoke' % ID),
    (POST, r'/auth/step-up'), (POST, r'/auth/step-up/otp-request'),
    (GET, r'/me/profile'), (POST, r'/me/profile/update'), (ANY, r'/me/avatar'), (ANY, r'/me/preferences'),
    (GET, r'/notifications'), (GET, r'/notifications/(counts|unread-count)'),
    (POST, r'/notifications/%s/read' % ID), (POST, r'/notifications/read-all'),
    (POST, r'/devices/(register|unregister)'),
    (GET, r'/calendar'), (GET, r'/calendar/holidays'),
    (GET, r'/notices'), (GET, r'/notices/%s' % ID),
    (GET, r'/announcements'), (GET, r'/announcements/%s' % ID),
    (GET, r'/events'), (GET, r'/events/%s' % ID),
    (GET, r'/school/info'), (GET, r'/school/info/image'), (GET, r'/school/team/%s/image' % ID),
    # Help: the FAQ, and tickets/chat (they go to the office's Demo Leads team).
    (GET, r'/support/(faqs|help-categories|topics|contact|ticket-options)'),
    (GET, r'/support/topics/[\w-]+'), (GET, r'/support/faqs/%s/files/%s' % (ID, ID)),
    (ANY, r'/support/tickets'), (GET, r'/support/tickets/%s' % ID),
    (GET, r'/support/tickets/%s/(messages|files/%s)' % (ID, ID)), (POST, r'/support/tickets/%s/reply' % ID),
    (ANY, r'/support/chat'),
    # Messages with the class's teacher and the student's own questions.
    (ANY, r'/messages/threads'), (ANY, r'/messages/threads/%s/messages' % ID),
    (POST, r'/messages/threads/%s/read' % ID),
    # Homework, results and records of the demo's own student(s).
    (GET, r'/assignments'), (GET, r'/assignments/%s' % ID), (GET, r'/assignments/%s/my-submission' % ID),
    (GET, r'/exams/(schedule|hall-ticket)'), (GET, r'/exams/report-card/%s' % ID),
    (GET, r'/attendance/students/%s/summary' % ID),
    (GET, r'/students/%s/(profile|photo|activities)' % ID),
    (GET, r'/notes'), (GET, r'/notes/%s' % ID), (GET, r'/notes/%s/(pdf|comments|download)' % ID),
    (GET, r'/notes/%s/attachments/%s' % (ID, ID)),
    (GET, r'/visual-content/%s/file' % ID),
    (GET, r'/library/(catalog|digital|reading-list|my-loans|history)'), (GET, r'/library/catalog/%s' % ID),
    (GET, r'/library/catalog/%s/file' % ID),
    (GET, r'/academic/ptm-meetings/my'),
    (GET, r'/leaves/types'),
]

STUDENT = [
    (GET, r'/student/.+'),
    # The student app's attendance, timetable and results screens share the parent routes.
    (GET, r'/parent/.+'),
    (POST, r'/student/notes/%s/read' % ID),
    (POST, r'/student/projects/%s/(draft|submit)' % ID),
    (POST, r'/student/projects/%s/files/%s/delete' % (ID, ID)),
    (POST, r'/student/lectures/%s/(progress|complete|my-notes|questions)' % ID),
    (POST, r'/student/orientation/modules/%s/(progress|complete)' % ID),
    (POST, r'/student/career-assessment/(answers|submit)'),
    (POST, r'/student/usage'), (POST, r'/student/usage/consent'),
    (POST, r'/student/documents'), (POST, r'/student/documents/%s/(replace|delete)' % ID),
    (POST, r'/assignments/%s/submit' % ID),
    (GET, r'/assessments/(sessions|submissions)'), (GET, r'/assessments/(sessions|submissions)/%s' % ID),
    (POST, r'/assessments/submissions/%s/(answers|mark-submitted)' % ID),
    (POST, r'/notes/%s/bookmark' % ID),
    (ANY, r'/doubts'), (GET, r'/doubts/%s' % ID),
    (POST, r'/library/reading-list/%s' % ID),
]

PARENT = [
    (GET, r'/parent/.+'),
    (GET, r'/me/children'),
]

TEACHER = [
    (GET, r'/teacher/.+'),
    (POST, r'/teacher/attendance/mark'),
    (POST, r'/teacher/submissions/%s/review' % ID),
    (POST, r'/teacher/notes/generate'), (POST, r'/teacher/notes/%s/(save|discard)' % ID),
    (POST, r'/teacher/ai/(conversations|projects)'),
    (POST, r'/teacher/ai/conversations/%s/(messages|rename|archive|delete|pin|unpin|move)' % ID),
    (POST, r'/teacher/ai/projects/%s/(rename|delete|archive)' % ID),
    (POST, r'/teacher/ai/messages/%s/save' % ID), (POST, r'/teacher/ai/library/%s/delete' % ID),
    (POST, r'/teacher/assignment-generator'),
    (POST, r'/teacher/assignment-generator/%s/(publish|refine|regenerate|reorder|save-template|update)' % ID),
    (POST, r'/teacher/assignment-templates'), (POST, r'/teacher/assignment-templates/%s/[\w-]+' % ID),
    (POST, r'/teacher/visual-content'), (POST, r'/teacher/visual-content/%s/[\w-]+' % ID),
    (POST, r'/teacher/lectures/courses'), (POST, r'/teacher/lectures/courses/%s/(lectures|materials|update)' % ID),
    (POST, r'/teacher/lectures/%s/(delete|publish|update)' % ID),
    (POST, r'/teacher/lectures/materials/%s/delete' % ID),
    (GET, r'/teachers/me'), (GET, r'/teachers/%s' % ID), (GET, r'/teachers/%s/photo' % ID),
    (POST, r'/assignments'), (POST, r'/assignments/%s/(update|delete|remind|[\w-]+)' % ID),
    (GET, r'/assignments/%s/submissions' % ID), (POST, r'/assignments/submissions/%s/[\w-]+' % ID),
    (GET, r'/attendance/sessions/%s/roster' % ID), (POST, r'/attendance/mark'),
    (POST, r'/attendance/sessions/%s/bulk-mark' % ID),
    (POST, r'/attendance/checkin'), (POST, r'/attendance/checkout/%s' % ID),
    (GET, r'/exams/sessions'), (GET, r'/exams/sessions/%s' % ID), (GET, r'/exams/%s/attendees' % ID),
    (POST, r'/exams/%s/marks' % ID), (GET, r'/exams/marksheets'), (GET, r'/exams/marksheets/%s' % ID),
    (GET, r'/lesson-plans'), (GET, r'/lesson-plans/%s' % ID), (POST, r'/lesson-plans'),
    (POST, r'/lesson-plans/%s/(update|delete|mark-taught|resubmit)' % ID),
    (POST, r'/notes'), (POST, r'/notes/%s/(update|delete|publish|regenerate)' % ID),
    (GET, r'/assessments/(exams|sessions|submissions)'), (GET, r'/assessments/(exams|sessions|submissions)/%s' % ID),
    (GET, r'/assessments/exams/%s/questions' % ID),
    (POST, r'/assessments/exams'), (POST, r'/assessments/exams/ai-generate'),
    (POST, r'/assessments/exams/%s/(update|publish|reset-to-draft|questions|import-questions)' % ID),
    (POST, r'/assessments/questions/%s/(update|delete|duplicate)' % ID),
    (POST, r'/assessments/sessions'), (POST, r'/assessments/sessions/%s/(update|cancel|autograde-all)' % ID),
    (POST, r'/assessments/submissions/%s/(auto-grade|re-evaluate)' % ID),
    (GET, r'/academic/(chapters|curricula|curriculum-subjects|smart-books|subject-mappings|exams|ptm-meetings)'),
    (GET, r'/academic/(chapters|curricula|curriculum-subjects|smart-books|subject-mappings|exams|ptm-meetings)/%s'
     % ID),
    (GET, r'/planner/[\w-]+'), (POST, r'/planner/chapters/%s/progress' % ID), (POST, r'/planner/reschedule'),
    (GET, r'/doubts'), (GET, r'/doubts/%s' % ID), (POST, r'/doubts/%s/answer' % ID),
    (GET, r'/leaves/my'),
    (POST, r'/notices'), (POST, r'/notices/%s/(update|toggle-pin|archive|restore)' % ID),
    (POST, r'/announcements'), (POST, r'/announcements/%s/(update|publish|archive|reset-to-draft)' % ID),
]

_COMPILED = {}


def _compile(entries):
    return [(set(methods), re.compile(r'/api/v1%s' % pattern)) for methods, pattern in entries]


def allowed(role, path, method):
    """Whether a demo login of `role` (student, parent, teacher) may call
    `method` `path`."""
    if role not in _COMPILED:
        extra = {'student': STUDENT, 'parent': PARENT, 'teacher': TEACHER}.get(role, [])
        _COMPILED[role] = _compile(COMMON + extra)
    method = 'GET' if method == 'HEAD' else method
    return any(method in methods and pattern.fullmatch(path) for methods, pattern in _COMPILED[role])
