# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""A teacher demo gets its own copy of the demo class: its own section
with copies of the made-up students, periods, attendance, homework (with
submissions) and exams (with results), all taught by the demo teacher.
What the teacher does (marks attendance, reviews homework, enters marks)
then stays in that copy: no other demo sees it, and the shared sample
class stays as it was."""
import logging

from odoo import _, models
from odoo.exceptions import UserError
from odoo.fields import Command

_logger = logging.getLogger(__name__)

# Fields Odoo does not copy that make copied content show like its source.
KEEP_FIELDS = ('state', 'session_date', 'publish_date', 'published_date', 'bxi_approved', 'bxi_approved_on',
               'bxi_in_library', 'bxi_is_project', 'results_entered', 'marks', 'present')
DROP_FIELDS = ('message_follower_ids', 'activity_ids', 'website_message_ids', 'user_ids', 'attendance_sheet')


class BxiDemoRegistration(models.Model):
    _inherit = 'bxi.demo.registration'

    def _bxi_owner(self):
        return {'is_demo': True, 'demo_owner': self.id}

    def _bxi_clone_vals(self, record, maps, extra=None):
        """copy_data of `record` with its links to the sample class, teacher
        and students moved to this demo's copies (maps: {model: {old id: new
        record}} or {model: record} for "always this one")."""
        Model = record.browse()
        vals = record.copy_data()[0]
        for key in list(vals):
            field = Model._fields.get(key)
            if key in DROP_FIELDS:
                vals.pop(key)
                continue
            if not field or field.type not in ('many2one', 'many2many') or field.comodel_name not in maps:
                continue
            target = maps[field.comodel_name]
            if field.type == 'many2one':
                old = record[key]
                if not old:
                    continue
                new = target.get(old.id) if isinstance(target, dict) else target
                vals[key] = new.id if new else old.id
            else:
                old = record[key]
                if isinstance(target, dict):
                    vals[key] = [Command.set([target[o.id].id if o.id in target else o.id for o in old])]
                else:
                    vals[key] = [Command.set(target.ids)]
        for name in KEEP_FIELDS:
            field = Model._fields.get(name)
            if field and field.store and not field.copy and record[name] is not False:
                vals[name] = record[name].id if field.type == 'many2one' else record[name]
        if 'is_demo' in Model._fields:
            vals.update(self._bxi_owner())
        vals.update(extra or {})
        return vals

    def _bxi_copy_code(self, env, model, field, base):
        """A code for this demo's copy of a record whose `field` is unique
        and short (exam and register codes hold 16 characters): `base`
        shortened so the registration number always fits at the end, and
        a letter added if a code like it is already taken. Odoo cuts a
        value that is too long, so "<long code>-00003" used to lose its
        number and clash with the copy of another demo."""
        Model = env[model].with_context(active_test=False)
        size = Model._fields[field].size or 64
        for attempt in range(27):
            suffix = '-%d%s' % (self.id, chr(96 + attempt) if attempt else '')
            code = '%s%s' % ((base or 'D')[:max(1, size - len(suffix))], suffix)
            if not Model.search_count([(field, '=', code)]):
                return code
        raise UserError(_('No free code for the copy of %s.') % base)

    def _bxi_copy_class(self, template, faculty):
        """Copy the sample teacher's demo section(s) for `faculty`. Returns
        the new sections."""
        self.ensure_one()
        env = self.env(context=dict(self.env.context, tracking_disable=True, mail_create_nolog=True,
                                    mail_notrack=True, mail_auto_subscribe_no_notify=True), su=True)
        Batch = env['op.batch']
        sources = Batch.search([('class_teacher_id', '=', template.id), ('is_demo', '=', True),
                                ('demo_owner', '=', 0)])
        if 'bxi.timetable.line' in env:
            sources |= env['bxi.timetable.line'].search([('teacher_id', '=', template.id)]).timetable_id.batch_id \
                .filtered(lambda b: b.is_demo and not b.demo_owner)
        new_batches = Batch
        for index, src_batch in enumerate(sources, start=1):
            new_batches |= self._bxi_copy_section(env, src_batch, template, faculty, index)
        return new_batches

    def _bxi_copy_section(self, env, src_batch, template, faculty, index):
        owner = self._bxi_owner()
        batch = env['op.batch'].create(self._bxi_clone_vals(src_batch, {}, dict(
            code=self._bxi_copy_code(env, 'op.batch', 'code', 'DEMO-S%s' % index),
            class_teacher_id=faculty.id)))
        maps = {'op.batch': batch, 'op.faculty': faculty}

        # The made-up students: copies, in the new section. Only the shared
        # made-up ones: the student demos of other visitors sit in the
        # same sample section and are never copied.
        smap = {}
        Enrollment = env['op.student.course']
        made_up = Enrollment.search([('batch_id', '=', src_batch.id), ('state', '=', 'running')], order='id') \
            .filtered(lambda e: e.student_id.is_demo and not e.student_id.demo_owner)
        for number, enrollment in enumerate(made_up, start=1):
            src = enrollment.student_id
            student = env['op.student'].create(dict({
                'first_name': src.first_name, 'last_name': src.last_name, 'gender': src.gender or 'o',
                'birth_date': src.birth_date, 'gr_no': 'DEMO-%05d-%02d' % (self.id, number)}, **owner))
            smap[src.id] = student
            Enrollment.create(self._bxi_clone_vals(enrollment, {'op.batch': batch, 'op.student': {src.id: student}}))
            self._bxi_try('student attendance', lambda s=src, n=student: self._bxi_copy_attendance(s, n))
            if 'employee_id' in student._fields and student.employee_id:
                student.employee_id.write(owner)
        maps['op.student'] = smap

        # Timetable and periods.
        line_map = {}
        Timetable = env['bxi.timetable'] if 'bxi.timetable' in env else None
        if Timetable is not None:
            for src_tt in Timetable.search([('batch_id', '=', src_batch.id)], limit=1):
                timetable = Timetable.create({'course_id': batch.course_id.id, 'batch_id': batch.id, **owner})
                for line in src_tt.line_ids:
                    line_map[line.id] = env['bxi.timetable.line'].create(self._bxi_clone_vals(line, maps, dict(
                        timetable_id=timetable.id)))
        Session = env['op.session']
        session_vals = []
        for src in Session.search([('batch_id', '=', src_batch.id)]):
            extra = {}
            if 'timetable_line_id' in Session._fields and src.timetable_line_id:
                if src.timetable_line_id.id not in line_map:
                    continue
                extra['timetable_line_id'] = line_map[src.timetable_line_id.id].id
            session_vals.append(self._bxi_clone_vals(src, maps, extra))
        Session.create(session_vals)

        # Attendance registers.
        for register in env['op.attendance.register'].search([('batch_id', '=', src_batch.id)]):
            new_register = register.create(self._bxi_clone_vals(register, maps, dict(
                code=self._bxi_copy_code(env, 'op.attendance.register', 'code', register.code))))
            for sheet in env['op.attendance.sheet'].search([('register_id', '=', register.id)]):
                new_sheet = sheet.create(self._bxi_clone_vals(sheet, maps, dict(register_id=new_register.id)))
                lines = env['op.attendance.line'].search([('attendance_id', '=', sheet.id)])
                lines.create([self._bxi_clone_vals(line, maps, dict(attendance_id=new_sheet.id))
                              for line in lines if line.student_id.id in smap])

        # Homework, with the students' submissions.
        Sub = env['op.assignment.sub.line']
        for src in env['op.assignment'].search([('batch_id', '=', src_batch.id)]):
            homework = src.create(self._bxi_clone_vals(src, maps))
            subs = Sub.search([('assignment_id', '=', src.id)])
            Sub.create([self._bxi_clone_vals(sub, maps, dict(assignment_id=homework.id))
                        for sub in subs if sub.student_id.id in smap])

        # Exams, with marks and published results.
        for src in env['op.exam.session'].search([('batch_id', '=', src_batch.id)]):
            session = src.create(self._bxi_clone_vals(src, maps, dict(
                exam_code=self._bxi_copy_code(env, 'op.exam.session', 'exam_code', src.exam_code), exam_ids=False)))
            for exam in src.exam_ids:
                new_exam = exam.create(self._bxi_clone_vals(exam, maps, dict(
                    session_id=session.id, exam_code=self._bxi_copy_code(env, 'op.exam', 'exam_code', exam.exam_code),
                    attendees_line=False)))
                attendees = env['op.exam.attendees'].search([('exam_id', '=', exam.id)])
                attendees.create([self._bxi_clone_vals(a, maps, dict(exam_id=new_exam.id))
                                  for a in attendees if a.student_id.id in smap])
            for template_result in env['op.result.template'].search([('exam_session_id', '=', src.id)]):
                registers = env['op.marksheet.register'].search([('result_template_id', '=', template_result.id)])
                new_template = template_result.create(dict(template_result.copy_data()[0],
                                                           exam_session_id=session.id))
                if registers:
                    new_template.generate_result()
                    env['op.marksheet.register'].search([('result_template_id', '=', new_template.id)]).write(
                        {'state': registers[0].state})
        _logger.info('Demo %s: copied section %s (%s students) for the teacher.', self.reference,
                     src_batch.name, len(smap))
        return batch
