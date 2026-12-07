# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""Academic Planner fields (bxi_academic_planner) on the routes that
already create and show lesson plans, online tests, exams, holidays,
events and parent-teacher meetings: the chapter links, how each calendar
item affects lessons, and its lock. Each *_vals helper returns
(vals, error) for the keys sent; each *_extra the keys a response adds."""
from odoo import Command, fields

from odoo.addons.bxi_api.controllers.auth import api_error

from .common import date_str, ref, resolve_record, resolve_records

HOLIDAY_IMPACT = {'paused': 'Lessons Paused', 'none': 'No Impact'}
HOLIDAY_ADJUSTMENT = {'auto': 'Auto-rescheduled', 'manual': 'Manual'}
EVENT_IMPACT = {'none': 'No Impact', 'adjusted': 'Adjusted Automatically', 'manual': 'Manual'}
TEACHING_DURING = {'blocked': 'Blocked', 'allowed': 'Allowed'}


def chapter_ref(chapter):
    if not chapter:
        return None
    return {'id': chapter.id, 'code': chapter.code or None, 'name': chapter.name, 'title': chapter.display_name}


def locked_error(record):
    return api_error('%s is locked: unlock it to change it.' % record.display_name, status=409, code='locked')


def _choice(payload, key, choices):
    value = payload[key]
    if value not in choices:
        return None, api_error('%s must be one of %s.' % (key, ', '.join(choices)), status=400,
                               code='invalid_%s' % key)
    return value, None


def _flag(payload, key):
    value = payload[key]
    if not isinstance(value, bool):
        return None, api_error('%s must be true or false.' % key, status=400, code='invalid_%s' % key)
    return value, None


def _chapters(env, payload, key, course_ids, subject_ids, what):
    """(chapters, error) for an id list that must belong to these classes
    and subjects."""
    chapters, error = resolve_records(env, 'bxi.syllabus.chapter', payload[key] or [], key)
    if error:
        return None, error
    outside = chapters.filtered(lambda c: c.class_id.id not in course_ids or c.subject_id.id not in subject_ids)
    if outside:
        return None, api_error('%s is not a chapter of %s.' % (outside[0].display_name, what), status=400,
                               code='chapter_mismatch')
    return chapters, None


# -- lesson plans --------------------------------------------------------------------

def lesson_plan_vals(env, payload, vals, plan=None):
    """"chapter_id" and "section_id" (or "batch_id"), null to clear,
    checked against the plan's class and subject as they will be."""
    out = {}
    course = env['op.course'].sudo().browse(vals['class_id']) if 'class_id' in vals else \
        (plan.class_id if plan else env['op.course'])
    subject = env['op.subject'].sudo().browse(vals['subject_id']) if 'subject_id' in vals else \
        (plan.subject_id if plan else env['op.subject'])
    section_key = 'section_id' if 'section_id' in payload else ('batch_id' if 'batch_id' in payload else None)
    if section_key:
        section, error = resolve_record(env, 'op.batch', payload[section_key], section_key)
        if error:
            return None, error
        if section and section.course_id != course:
            return None, api_error('%s is not a section of %s.' % (section.display_name, course.name), status=400,
                                   code='section_not_in_class')
        out['batch_id'] = section.id or False
    elif plan and 'class_id' in vals and plan.batch_id and plan.batch_id.course_id != course:
        out['batch_id'] = False
    if 'chapter_id' in payload:
        chapter, error = resolve_record(env, 'bxi.syllabus.chapter', payload['chapter_id'], 'chapter_id')
        if error:
            return None, error
        if chapter and (chapter.class_id != course or chapter.subject_id != subject):
            return None, api_error('%s is not a chapter of %s for %s.' % (chapter.display_name, subject.name,
                                                                         course.name),
                                   status=400, code='chapter_mismatch')
        out['chapter_id'] = chapter.id or False
    elif plan and plan.chapter_id and (course != plan.chapter_id.class_id or subject != plan.chapter_id.subject_id):
        out['chapter_id'] = False
    return out, None


def lesson_plan_extra(plan):
    return {
        'chapter': chapter_ref(plan.chapter_id),
        'chapter_id': plan.chapter_id.id or None,
        'section': ref(plan.batch_id),
        'section_id': plan.batch_id.id or None,
        'taught': plan.taught,
        'taught_on': date_str(plan.taught_on),
    }


# -- online tests (bxi.exam) ---------------------------------------------------------

def online_test_vals(env, payload, course_id, subject_id):
    if 'chapter_ids' not in payload:
        return {}, None
    chapters, error = _chapters(env, payload, 'chapter_ids', {course_id}, {subject_id}, "this test's class and subject")
    if error:
        return None, error
    return {'chapter_ids': [Command.set(chapters.ids)]}, None


def online_test_extra(exam):
    return {'chapter_ids': exam.chapter_ids.ids, 'chapters': [chapter_ref(c) for c in exam.chapter_ids]}


# -- exams (bxi.exam.schedule) -------------------------------------------------------

def exam_schedule_vals(env, payload, vals, schedule=None):
    out = {}
    if 'teaching_allowed' in payload:
        out['teaching_allowed'], error = _flag(payload, 'teaching_allowed')
        if error:
            return None, error
    key = next((k for k in ('chapter_ids', 'syllabus_chapter_ids') if k in payload), None)
    if key:
        batches = env['op.batch'].sudo().browse(vals['batch_ids'][0][2]) if 'batch_ids' in vals else \
            (schedule.batch_ids if schedule else env['op.batch'])
        subjects = env['op.subject'].sudo().browse(vals['subject_ids'][0][2]) if 'subject_ids' in vals else \
            (schedule.subject_ids if schedule else env['op.subject'])
        chapters, error = _chapters(env, payload, key, set(batches.course_id.ids), set(subjects.ids),
                                    "this exam's classes and subjects")
        if error:
            return None, error
        out['chapter_ids'] = [Command.set(chapters.ids)]
    return out, None


def exam_schedule_extra(schedule):
    return {
        'syllabus_covered': [chapter_ref(c) for c in schedule.chapter_ids],
        'chapter_ids': schedule.chapter_ids.ids,
        'teaching_allowed': schedule.teaching_allowed,
        'locked': schedule.bxi_locked,
    }


# -- holidays ------------------------------------------------------------------------

def holiday_vals(env, payload):
    out = {}
    key = next((k for k in ('class_ids', 'applicable_class_ids') if k in payload), None)
    if key:
        courses, error = resolve_records(env, 'op.course', payload[key] or [], key)
        if error:
            return None, error
        out['bxi_class_ids'] = [Command.set(courses.ids)]
    for key, field, choices in (('academic_impact', 'bxi_academic_impact', HOLIDAY_IMPACT),
                                ('lesson_adjustment', 'bxi_lesson_adjustment', HOLIDAY_ADJUSTMENT)):
        if key in payload:
            out[field], error = _choice(payload, key, choices)
            if error:
                return None, error
    return out, None


def holiday_extra(leave):
    return {
        'applicable_to': [ref(c) for c in leave.bxi_class_ids] or 'all',
        'applicable_to_label': ', '.join(leave.bxi_class_ids.mapped('name')) or 'All Classes',
        'class_ids': leave.bxi_class_ids.ids,
        'academic_impact': leave.bxi_academic_impact,
        'academic_impact_label': HOLIDAY_IMPACT.get(leave.bxi_academic_impact),
        'lesson_adjustment': leave.bxi_lesson_adjustment,
        'lesson_adjustment_label': HOLIDAY_ADJUSTMENT.get(leave.bxi_lesson_adjustment),
        'locked': leave.bxi_locked,
        'status': 'locked' if leave.bxi_locked else 'open',
    }


# -- events --------------------------------------------------------------------------

def event_vals(payload):
    if 'lesson_impact' not in payload:
        return {}, None
    value, error = _choice(payload, 'lesson_impact', EVENT_IMPACT)
    if error:
        return None, error
    return {'bxi_lesson_impact': value}, None


def event_extra(event):
    return {
        'lesson_impact': event.bxi_lesson_impact,
        'lesson_impact_label': EVENT_IMPACT.get(event.bxi_lesson_impact),
        'locked': event.bxi_locked,
    }


# -- parent-teacher meetings ---------------------------------------------------------

def ptm_vals(payload):
    if 'teaching_during' not in payload:
        return {}, None
    value, error = _choice(payload, 'teaching_during', TEACHING_DURING)
    if error:
        return None, error
    return {'bxi_teaching_during': value}, None


def ptm_status(meeting):
    if not meeting.active:
        return 'cancelled'
    if meeting.end_datetime and meeting.end_datetime < fields.Datetime.now():
        return 'completed'
    return 'confirmed'


def ptm_extra(meeting):
    return {
        'teaching_during': meeting.bxi_teaching_during,
        'teaching_during_label': TEACHING_DURING.get(meeting.bxi_teaching_during),
        'locked': meeting.bxi_locked,
        'status': ptm_status(meeting),
    }
