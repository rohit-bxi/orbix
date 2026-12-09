# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""Orientation days on the student's and the teacher's Smart Calendar."""
from datetime import datetime, time

import pytz

from odoo.http import request

from odoo.addons.bxi_api_support.controllers.calendar import BxiApiSupportCalendarController, _item, _local
from odoo.addons.bxi_api_support.controllers.teacher_calendar import BxiApiSupportTeacherCalendarController

from .orientation import session_bounds
from .teacher_orientation import _programs


def orientation_day_items(program, tz, start, end):
    """One item per day of the program within start..end (naive UTC), from
    the first session's start to the last one's end (all day when it has
    no sessions yet)."""
    items = []
    first, last = _local(tz, start).date(), _local(tz, end).date()
    for number, day in enumerate(program.bxi_orientation_day_ids, 1):
        if not first <= day.date <= last:
            continue
        title = 'Orientation Day %s: %s' % (number, day.name)
        sessions = day.session_ids
        if sessions:
            begin = min(session_bounds(s, tz)[0] for s in sessions)
            finish = max(session_bounds(s, tz)[1] for s in sessions)
            items.append(_item(tz, 'orientation', day.id, title, begin, finish, program_id=program.id,
                               venue=program.bxi_venue or None, sessions=len(sessions)))
        else:
            begin = tz.localize(datetime.combine(day.date, time.min)).astimezone(pytz.utc).replace(tzinfo=None)
            items.append(_item(tz, 'orientation', day.id, title, begin, begin, all_day=True,
                               program_id=program.id, venue=program.bxi_venue or None, sessions=0))
    return items


class BxiStudentLecturesCalendarController(BxiApiSupportCalendarController):

    def _bxi_more_items(self, student, enrollment, tz, start, end):
        """The days of the student's orientation program."""
        items = super()._bxi_more_items(student, enrollment, tz, start, end)
        program = request.env['slide.channel']._bxi_for_student(student, 'orientation')[:1]
        return items + orientation_day_items(program, tz, start, end)


class BxiStudentLecturesTeacherCalendarController(BxiApiSupportTeacherCalendarController):

    def _bxi_teacher_more_items(self, teacher, sections, tz, start, end):
        """The days of the orientation programs of the teacher's classes."""
        items = super()._bxi_teacher_more_items(teacher, sections, tz, start, end)
        for program in _programs(request.env, sections):
            items += orientation_day_items(program, tz, start, end)
        return items
