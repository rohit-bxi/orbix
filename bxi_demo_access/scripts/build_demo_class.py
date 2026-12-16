# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""Build the made-up demo class that demo logins are copied from, inside
the school's own database. Run with the Odoo shell:

    SOURCE_COURSE=1 DEMO_UNDO=/root/demo_class_undo.json \
        odoo-bin shell -c odoo.conf -d orbix_db --no-http < build_demo_class.py

What it makes (all marked Demo Record, shared by every demo):
- a class and section ("Demo Class" / "Demo A") with the subjects of the
  source class (SOURCE_COURSE, a class id);
- a made-up sample teacher and twelve made-up students (one of them the
  sample student), with no email, phone or login;
- the class's timetable, periods for the coming weeks, attendance,
  homework (with submissions and marks), exams with published results,
  study notes, notices, announcements and an event.

Content (subject names, homework titles, note text, timetable times) is
taken from the source class; people are never copied. The ids it made
go to DEMO_UNDO (JSON); `undo` there deletes them again (see
undo_demo_class.py). The demo settings get the sample student and
teacher; registration stays closed."""
import json
import os
import random
from datetime import date, datetime, time, timedelta

from odoo.fields import Command

SCOPE = {'bxi_demo_scope': False, 'bxi_hide_demo': False, 'tracking_disable': True,
         'mail_create_nolog': True, 'mail_notrack': True, 'mail_auto_subscribe_no_notify': True,
         'no_reset_password': True}
env = env(context=dict(env.context, **SCOPE), su=True)  # noqa: F821 - the shell's env
random.seed(20261216)
TODAY = date.today()
SOURCE_COURSE = int(os.environ.get('SOURCE_COURSE', '1'))
UNDO_PATH = os.environ.get('DEMO_UNDO', '/tmp/demo_class_undo.json')
DEMO = {'is_demo': True, 'demo_owner': 0}
made = {}


def keep(records):
    for record in records:
        made.setdefault(record._name, []).append(record.id)
    return records


def demo(records):
    if 'is_demo' in records._fields:
        records.write(DEMO)
    return records


if env['op.course'].search([('code', '=', 'DEMOCLASS')]):
    raise SystemExit('The demo class (code DEMOCLASS) already exists: run undo_demo_class.py first.')

src_course = env['op.course'].browse(SOURCE_COURSE).exists()
if not src_course:
    raise SystemExit('SOURCE_COURSE %s does not exist.' % SOURCE_COURSE)
src_batch = env['op.batch'].search([('course_id', '=', src_course.id)], limit=1)
src_enrol = env['op.student.course'].search([('course_id', '=', src_course.id), ('state', '=', 'running')],
                                            order='id', limit=1)
print('Source class: %s / %s' % (src_course.name, src_batch.name))

# -- class, section ---------------------------------------------------------------------

course_vals = src_course.copy_data()[0]
course_vals.update(name='Demo Class', code='DEMOCLASS', **DEMO)
course_vals.pop('parent_id', None)
course = keep(env['op.course'].create(course_vals))
batch_vals = src_batch.copy_data()[0]
batch_vals.update(name='Demo A', code='DEMO-A', course_id=course.id, **DEMO)
batch_vals.pop('class_teacher_id', None)
batch = keep(env['op.batch'].create(batch_vals))
subjects = src_enrol.subject_ids or course.subject_ids

# -- people -----------------------------------------------------------------------------

teacher = keep(env['op.faculty'].create({
    'first_name': 'Neha', 'last_name': 'Kapoor', 'gender': 'female', 'birth_date': date(1988, 7, 14),
    'faculty_subject_ids': [Command.set(subjects.ids)], **DEMO,
}))
for field in ('can_create_lesson_plans', 'can_assign_homework', 'can_evaluate_assignments',
              'can_enter_exam_marks', 'can_access_reports'):
    if field in teacher._fields:
        teacher[field] = True
if 'assigned_batch_ids' in teacher._fields:
    teacher.write({'assigned_batch_ids': [Command.set(batch.ids)], 'assigned_course_ids': [Command.set(course.ids)]})
batch.class_teacher_id = teacher
if hasattr(teacher, 'create_employee') and not teacher.emp_id:
    teacher.create_employee()
if teacher.emp_id:
    keep(demo(teacher.emp_id))
    teacher.emp_id.work_email = False

NAMES = [('Aarav', 'Joshi', 'm'), ('Diya', 'Kulkarni', 'f'), ('Vihaan', 'Patil', 'm'), ('Ananya', 'Deshmukh', 'f'),
         ('Arjun', 'Shinde', 'm'), ('Ishita', 'Gokhale', 'f'), ('Kabir', 'Naik', 'm'), ('Meera', 'Bhosale', 'f'),
         ('Reyansh', 'Pawar', 'm'), ('Saanvi', 'Kale', 'f'), ('Atharv', 'Jadhav', 'm'), ('Tara', 'Apte', 'f')]
students = env['op.student']
for index, (first, last, gender) in enumerate(NAMES, start=1):
    student = keep(env['op.student'].create({
        'first_name': first, 'last_name': last, 'gender': gender,
        'birth_date': date(TODAY.year - 16, 1 + index % 12, 1 + (index * 3) % 27),
        'gr_no': 'DEMO-%03d' % index, **DEMO,
    }))
    keep(env['op.student.course'].create({
        'student_id': student.id, 'course_id': course.id, 'batch_id': batch.id,
        'academic_years_id': src_enrol.academic_years_id.id, 'academic_term_id': src_enrol.academic_term_id.id,
        'subject_ids': [Command.set(subjects.ids)], 'state': 'running', 'roll_number': str(index),
    }))
    if hasattr(student, '_ensure_attendance_employee'):
        student._ensure_attendance_employee()
        if student.employee_id:
            keep(demo(student.employee_id))
    students |= student
sample = students[0]
print('Sample student %s (%s), sample teacher %s (%s)' % (sample.name, sample.id, teacher.name, teacher.id))


def remap(vals, Model):
    """Point copied content at the demo class, teacher and students."""
    targets = {'op.course': course, 'op.batch': batch, 'op.faculty': teacher, 'op.student': students}
    for key in list(vals):
        field = Model._fields.get(key)
        if key in ('user_ids', 'message_follower_ids', 'activity_ids', 'attendance_sheet', 'website_message_ids'):
            vals.pop(key)
            continue
        if not field or field.type not in ('many2one', 'many2many') or field.comodel_name not in targets:
            continue
        target = targets[field.comodel_name]
        if field.type == 'many2one':
            if vals[key]:
                vals[key] = target[:1].id
        else:
            vals[key] = [Command.set(target.ids)]
    if 'is_demo' in Model._fields:
        vals.update(DEMO)
    return vals


# Fields Odoo does not copy that make copied content show (published,
# dated) like its source.
KEEP_FIELDS = ('state', 'session_date', 'publish_date', 'published_date', 'bxi_approved', 'bxi_approved_on',
               'bxi_in_library', 'bxi_is_project', 'results_entered')


def kept(record):
    return {f: record[f] for f in KEEP_FIELDS if f in record._fields and record._fields[f].store
            and not record._fields[f].copy and record[f] is not False}


def clone(records, extra=None):
    Model = records.browse()
    out = Model
    for record in records:
        vals = remap(record.copy_data()[0], Model)
        vals.update(kept(record))
        vals.update(extra or {})
        out |= keep(Model.create(vals))
    return out

# -- timetable and periods ----------------------------------------------------------------

src_tt = env['bxi.timetable'].search([('batch_id', '=', src_batch.id)], limit=1)
line_map = {}
if src_tt:
    tt = keep(env['bxi.timetable'].create({'course_id': course.id, 'batch_id': batch.id, **DEMO}))
    for line in src_tt.line_ids:
        vals = line.copy_data()[0]
        vals.update(timetable_id=tt.id, teacher_id=teacher.id)
        line_map[line.id] = keep(env['bxi.timetable.line'].create(vals)).id
window = (datetime.combine(TODAY - timedelta(days=35), time.min), datetime.combine(TODAY + timedelta(days=35), time.max))
src_sessions = env['op.session'].search([('batch_id', '=', src_batch.id), ('start_datetime', '>=', window[0]),
                                         ('start_datetime', '<=', window[1])])
for src in src_sessions:
    vals = remap(src.copy_data()[0], env['op.session'])
    vals.update(kept(src))
    if 'timetable_line_id' in vals:
        if vals['timetable_line_id'] not in line_map:
            continue
        vals['timetable_line_id'] = line_map[vals['timetable_line_id']]
    keep(env['op.session'].create(vals))
print('Timetable: %s periods, %s sessions' % (len(made.get('bxi.timetable.line', [])), len(src_sessions)))

# -- attendance (app attendance per student, and the attendance registers) -----------------

Attendance = env['hr.attendance']
days = [TODAY - timedelta(days=d) for d in range(1, 43) if (TODAY - timedelta(days=d)).weekday() < 5]
for student in students:
    if not student.employee_id:
        continue
    rate = 0.97 if student == sample else random.uniform(0.82, 0.98)
    rows = []
    for day in days:
        roll = random.random()
        status = 'present' if roll < rate else ('late' if roll < rate + 0.02 else 'absent')
        moment = datetime.combine(day, time(3, 0))
        vals = {'employee_id': student.employee_id.id, 'check_in': moment, 'check_out': moment + timedelta(hours=6),
                'status': status}
        for key, value in (('student_id', student.id), ('class_id', course.id), ('section_id', batch.id)):
            if key in Attendance._fields:
                vals[key] = value
        rows.append(vals)
    keep(Attendance.create(rows))
register = keep(env['op.attendance.register'].create({
    'name': 'Demo A Attendance', 'code': 'DEMO-A-ATT', 'course_id': course.id, 'batch_id': batch.id, **DEMO}))
for day in days[:20]:
    sheet = keep(env['op.attendance.sheet'].create({
        'register_id': register.id, 'attendance_date': day, 'faculty_id': teacher.id, **DEMO}))
    keep(env['op.attendance.line'].create([{
        'attendance_id': sheet.id, 'student_id': s.id, 'present': random.random() < 0.93} for s in students]))
print('Attendance: %s days' % len(days))

# -- homework -------------------------------------------------------------------------------

now = datetime.now()
src_homework = env['op.assignment'].search([('batch_id', '=', src_batch.id), ('submission_date', '<', now)],
                                           order='submission_date desc', limit=18) | \
    env['op.assignment'].search([('batch_id', '=', src_batch.id), ('submission_date', '>=', now)],
                                order='submission_date', limit=12)
homework = clone(src_homework)
keep(homework.grading_assignment_id)
Sub = env['op.assignment.sub.line']
for assignment in homework.filtered(lambda a: a.submission_date and a.submission_date.date() < TODAY):
    for student in students:
        if random.random() < 0.8:
            vals = {'assignment_id': assignment.id, 'student_id': student.id,
                    'description': 'Completed and submitted in the app.'}
            if 'state' in Sub._fields:
                vals['state'] = 'accept'
            if 'marks' in Sub._fields:
                vals['marks'] = random.randint(6, 10)
            try:
                with env.cr.savepoint():
                    keep(Sub.create(vals))
            except Exception as exc:  # noqa: BLE001 - one bad submission is skipped
                print('  submission skipped: %s' % exc)
print('Homework: %s' % len(homework))

# -- exams and results ----------------------------------------------------------------------

ExamSession = env['op.exam.session']
src_sessions = ExamSession.search([('course_id', '=', src_course.id), ('state', '=', 'done')],
                                  order='start_date desc', limit=3) | \
    ExamSession.search([('course_id', '=', src_course.id), ('state', '=', 'schedule')], order='start_date', limit=2)
for src in src_sessions:
    vals = remap(src.copy_data()[0], env['op.exam.session'])
    vals.update(name='%s (Demo)' % src.name, exam_code='D-%s' % src.exam_code)
    vals.pop('exam_ids', None)
    session = keep(env['op.exam.session'].create(vals))
    for exam in src.exam_ids:
        evals = remap(exam.copy_data()[0], env['op.exam'])
        evals.update(session_id=session.id, exam_code='D-%s' % exam.exam_code)
        evals.pop('attendees_line', None)
        new_exam = keep(env['op.exam'].create(evals))
        total = new_exam.total_marks or 100
        held = src.state == 'done'
        keep(env['op.exam.attendees'].create([{
            'exam_id': new_exam.id, 'student_id': s.id, 'course_id': course.id, 'batch_id': batch.id,
            'marks': round(total * random.uniform(0.55, 0.95)) if held else 0} for s in students]))
        if exam.state:
            new_exam.state = exam.state
    if src.state:
        session.state = src.state
    for template in env['op.result.template'].search([('exam_session_id', '=', src.id)], limit=1):
        tvals = template.copy_data()[0]
        tvals.update(exam_session_id=session.id, name='%s (Demo)' % template.name)
        new_template = keep(env['op.result.template'].create(tvals))
        src_register = env['op.marksheet.register'].search([('exam_session_id', '=', src.id)], limit=1)
        if not src_register:
            continue
        new_template.generate_result()
        for register in env['op.marksheet.register'].search([('result_template_id', '=', new_template.id)]):
            keep(register)
            keep(register.marksheet_line)
            keep(register.marksheet_line.result_line)
            register.state = src_register.state
print('Exam sessions: %s' % len(made.get('op.exam.session', [])))

# -- notes, notices, announcements ------------------------------------------------------

notes = clone(env['bxi.study.note'].search([('course_id', '=', src_course.id)], limit=15))
Attachment = env['ir.attachment']
for src, note in zip(env['bxi.study.note'].search([('course_id', '=', src_course.id)], limit=15), notes):
    for attachment in Attachment.search([('res_model', '=', 'bxi.study.note'), ('res_id', '=', src.id)]):
        keep(attachment.copy({'res_id': note.id}))
for title, body in (
        ('Welcome to the Orbix demo', 'This class, its teacher and its students are made up for the demo.'),
        ('Unit test schedule', 'Unit tests for all subjects start next week. Check the Exams screen.'),
        ('Science exhibition', 'Bring your project models to the lab on Friday.')):
    keep(env['bxi.notice'].create({'title': title, 'body': '<p>%s</p>' % body,
                                   'course_ids': [Command.set(course.ids)],
                                   'batch_ids': [Command.set(batch.ids)], **DEMO}))
src_announcement = env['bxi.announcement'].search([('state', '!=', False)], order='id desc', limit=1)
for title, body in (('Parent-teacher meeting', 'The term PTM is on Saturday, 10 am to 1 pm.'),
                    ('Sports week', 'Sports week starts on Monday. Wear the house T-shirt.')):
    announcement = keep(env['bxi.announcement'].create({
        'title': title, 'body': '<p>%s</p>' % body, 'course_ids': [Command.set(course.ids)],
        'batch_ids': [Command.set(batch.ids)], **DEMO}))
    for method in ('action_publish', 'action_published'):
        if hasattr(announcement, method):
            getattr(announcement, method)()
            break
    else:
        if src_announcement:
            announcement.write(kept(src_announcement))
# Two coming school events, for the calendar and events screens.
for src in env['event.event'].search([('date_begin', '>=', datetime.now()), ('is_demo', '!=', True)],
                                     order='date_begin', limit=2):
    Event = env['event.event']
    vals = src.copy_data()[0]
    for key in list(vals):
        field = Event._fields.get(key)
        # No people of the school on a demo event (coordinators, organiser...).
        if key in ('event_ticket_ids', 'registration_ids', 'question_ids', 'event_mail_ids', 'website_menu') or (
                field and field.comodel_name in ('res.users', 'res.partner', 'op.faculty', 'op.student',
                                                 'op.parent', 'hr.employee')):
            vals.pop(key)
    vals.update(name='%s (Demo)' % src.name, **DEMO)
    if 'target_audience' in Event._fields:
        vals['target_audience'] = 'specific_class'
    for key in ('course_ids', 'batch_ids'):
        if key in Event._fields:
            vals[key] = [Command.set((course if 'course' in key else batch).ids)]
    try:
        with env.cr.savepoint():
            event = keep(env['event.event'].create(vals))
            event.write(kept(src))
    except Exception as exc:  # noqa: BLE001 - events are a nice-to-have
        print('  event skipped: %s' % exc)
print('Notes: %s, notices: %s, announcements: %s' % (
    len(notes), len(made.get('bxi.notice', [])), len(made.get('bxi.announcement', []))))

# -- settings, undo ---------------------------------------------------------------------------

Param = env['ir.config_parameter']
Param.set_param('bxi_demo_access.template_student_id', sample.id)
Param.set_param('bxi_demo_access.template_teacher_id', teacher.id)
env.cr.commit()
with open(UNDO_PATH, 'w') as handle:
    json.dump(made, handle, indent=1)
print('Done. Ids written to %s' % UNDO_PATH)
for model, ids in made.items():
    print('  %-28s %s' % (model, len(ids)))
