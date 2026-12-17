# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""A request for a demo login, and everything that happens to it: the
office approves it (a person copied from the sample student or teacher,
a login with a one-time password), the login ends after the demo days,
and the copied data is deleted some days later."""
import logging
from datetime import timedelta

from odoo import _, api, fields, models
from odoo.exceptions import UserError
from odoo.fields import Command

from odoo.addons.bxi_api_support.models.people_service import PeopleError, is_manager

from .demo_scope import HIDE_KEY, PEOPLE_MODELS, SCOPE_KEY, SCOPED_MODELS

_logger = logging.getLogger(__name__)

ROLES = [('student', 'Student'), ('teacher', 'Teacher'), ('parent', 'Parent')]
STATES = [('pending', 'Pending'), ('approved', 'Approved'), ('rejected', 'Rejected'),
          ('expired', 'Expired'), ('revoked', 'Ended Early')]
PARAM = 'bxi_demo_access.%s'
DEFAULT_DAYS = 15
DEFAULT_PURGE_DAYS = 30
DEFAULT_MAX_ACTIVE = 50
DEFAULT_MAX_PER_DAY = 20
MAX_DAYS = 90
REMIND_DAYS_BEFORE = 3
# Registrations that still hold an email address: a new one for the same
# address is refused while one of these exists.
OPEN_STATES = ('pending', 'approved')


def get_param(env, key, default=None):
    return env['ir.config_parameter'].sudo().get_param(PARAM % key, default)


def int_param(env, key, default):
    try:
        value = int(get_param(env, key) or default)
    except (TypeError, ValueError):
        return default
    return value if value > 0 else default


def _unlink_submissions(records):
    """Unlink; homework submissions go back to draft first (only drafts may be deleted)."""
    if records._name == 'op.assignment.sub.line' and 'state' in records._fields:
        records.write({'state': 'draft'})
    return records.unlink()


def plain(records):
    """`records` outside any demo scope: the office flows and the hourly
    job look at demo and school records alike."""
    return records.with_context(**{SCOPE_KEY: False, HIDE_KEY: False})


def _split_name(name):
    parts = (name or '').split()
    return (parts[0] if parts else 'Demo'), (' '.join(parts[1:]) or 'User')


class BxiDemoRegistration(models.Model):
    _name = 'bxi.demo.registration'
    _description = 'Demo Registration'
    _inherit = ['mail.thread']
    _order = 'create_date desc, id desc'
    _rec_name = 'reference'

    reference = fields.Char(readonly=True, copy=False, index=True)
    role = fields.Selection(ROLES, required=True, tracking=True)
    name = fields.Char(string='Full Name', required=True)
    email = fields.Char(required=True, index=True)
    phone = fields.Char()
    organisation = fields.Char(string='School / Organisation')
    city = fields.Char()
    designation = fields.Char(help='Teachers: the subject or role they teach.')
    child_name = fields.Char(string="Child's Name", help='Parents: the name to give the demo child.')
    child_class = fields.Char(string="Child's Class", help='Parents: as told, for information only.')
    message = fields.Text(string='Why they want the demo')
    state = fields.Selection(STATES, default='pending', required=True, tracking=True, index=True)
    email_verified_at = fields.Datetime(readonly=True)
    terms_accepted_at = fields.Datetime(readonly=True)
    ip_address = fields.Char(readonly=True)

    user_id = fields.Many2one('res.users', string='Login', readonly=True, copy=False)
    login = fields.Char(related='user_id.login', string='Username')
    student_id = fields.Many2one('op.student', readonly=True, copy=False, help='Student demo: the student.')
    faculty_id = fields.Many2one('op.faculty', string='Teacher', readonly=True, copy=False)
    parent_id = fields.Many2one('op.parent', string='Parent', readonly=True, copy=False)
    child_id = fields.Many2one('op.student', string='Demo Child', readonly=True, copy=False)

    approved_by = fields.Many2one('res.users', readonly=True, copy=False)
    approved_at = fields.Datetime(readonly=True, copy=False)
    expires_at = fields.Datetime(string='Demo Ends', readonly=True, copy=False, tracking=True, index=True)
    days_left = fields.Integer(compute='_compute_days_left')
    rejection_reason = fields.Text()
    reminder_sent = fields.Boolean(readonly=True, copy=False)
    data_purged = fields.Boolean(string='Demo Data Deleted', readonly=True, copy=False)
    ai_calls_day = fields.Date(readonly=True, copy=False)
    ai_calls_count = fields.Integer(string='AI Requests Today', readonly=True, copy=False)

    @api.depends('expires_at', 'state')
    def _compute_days_left(self):
        now = fields.Datetime.now()
        for reg in self:
            if reg.state == 'approved' and reg.expires_at and reg.expires_at > now:
                # Part of a day counts as a day: "1 day left" until the end.
                reg.days_left = -((now - reg.expires_at).total_seconds() // 86400)
            else:
                reg.days_left = 0

    @api.model_create_multi
    def create(self, vals_list):
        records = super().create(vals_list)
        for reg in records:
            reg.reference = 'DEMO-%05d' % reg.id
        return records

    # -- settings ---------------------------------------------------------------------

    @api.model
    def _bxi_days(self):
        return min(int_param(self.env, 'days', DEFAULT_DAYS), MAX_DAYS)

    @api.model
    def _bxi_templates(self):
        """The sample student and teacher every demo person is copied from."""
        Student, Faculty = plain(self.env['op.student'].sudo()), plain(self.env['op.faculty'].sudo())
        student = Student.browse(int_param(self.env, 'template_student_id', 0)).exists()
        faculty = Faculty.browse(int_param(self.env, 'template_teacher_id', 0)).exists()
        # Only made-up sample people of the demo class: a school's real
        # student or teacher is never copied into a demo.
        student = student.filtered(lambda s: s.is_demo and not s.demo_owner)
        faculty = faculty.filtered(lambda f: f.is_demo and not f.demo_owner)
        return student, faculty

    @api.model
    def _bxi_capacity_error(self):
        """Why no more demos can start now, or None."""
        Reg = self.sudo()
        active = Reg.search_count([('state', '=', 'approved')])
        if active >= int_param(self.env, 'max_active', DEFAULT_MAX_ACTIVE):
            return _('The demo is full (%s running demos). End or wait for one to finish first.') % active
        return None

    @api.model
    def _bxi_daily_limit_reached(self):
        since = fields.Datetime.now() - timedelta(days=1)
        return self.sudo().search_count([('create_date', '>=', since)]) >= int_param(
            self.env, 'max_per_day', DEFAULT_MAX_PER_DAY)

    @api.model
    def _bxi_open_for_email(self, email):
        return self.sudo().search([('email', '=ilike', (email or '').strip()), ('state', 'in', OPEN_STATES)],
                                  limit=1)

    # -- approve ------------------------------------------------------------------------

    def _bxi_check_office(self):
        if not is_manager(self.env.user):
            raise UserError(_('Only the school office can review demo registrations.'))

    def action_approve(self, days=None, username=None):
        """Create the demo person and login and email the one-time
        password. `days` overrides the setting for this registration."""
        self._bxi_check_office()
        for reg in self:
            if reg.state != 'pending':
                raise UserError(_('Only a pending registration can be approved.'))
            full = self._bxi_capacity_error()
            if full:
                raise UserError(full)
            plain(reg.sudo())._bxi_approve(days or self._bxi_days(), username)
        return True

    def _bxi_approve(self, days, username=None):
        self.ensure_one()
        student_tpl, faculty_tpl = self._bxi_templates()
        if self.role in ('student', 'parent') and not student_tpl:
            raise UserError(_('Set the sample student in Settings > Demo Access first: a made-up student of '
                              'the demo class (marked Demo Record).'))
        if self.role == 'teacher' and not faculty_tpl:
            raise UserError(_('Set the sample teacher in Settings > Demo Access first: a made-up teacher of '
                              'the demo class (marked Demo Record).'))
        if self.role in ('student', 'teacher'):
            # A student's or teacher's email must be the only one of its kind.
            holder = self.env['res.partner'].sudo().with_context(active_test=False).search(
                [('email', '=ilike', self.email)], limit=1)
            if holder:
                raise UserError(_('Another contact in this database already uses %(email)s (%(name)s). '
                                  'Change or clear that email first.', email=self.email, name=holder.display_name))
        login = (username or self.email or '').strip().lower()
        service = self.env['bxi.people.service'].sudo()
        if service._login_taken(login):
            raise UserError(_('The username %s is already taken.') % login)
        expires = fields.Datetime.now() + timedelta(days=days)
        with self.env.cr.savepoint():
            if self.role == 'student':
                record = self.student_id = self._bxi_copy_student(student_tpl, self.name, email=self.email)
            elif self.role == 'teacher':
                record = self.faculty_id = self._bxi_copy_teacher(faculty_tpl)
            else:
                self.child_id = self._bxi_copy_student(student_tpl, self.child_name or '%s Junior' % _split_name(
                    self.name)[0], suffix='C')
                record = self.parent_id = self._bxi_create_parent(self.child_id)
            try:
                user = service._create_login(record, login)
            except PeopleError as exc:
                raise UserError(exc.to_text()) from None
            self._bxi_mark_demo()
            password = user._bxi_set_temporary_password()
            user.write({
                'bxi_demo_registration_id': self.id, 'bxi_access_expires_at': expires,
                # The one-time password works for the whole demo, not 72 hours.
                'bxi_temp_password_expires_at': expires,
                'email': self.email,
            })
            self.write({'state': 'approved', 'user_id': user.id, 'approved_by': self.env.uid,
                        'approved_at': fields.Datetime.now(), 'expires_at': expires,
                        'reminder_sent': False, 'rejection_reason': False})
        self._bxi_send('mail_template_demo_approved', password=password)
        self.message_post(body=_('Approved for %s days; demo ends %s.') % (days, fields.Datetime.to_string(expires)))

    def _bxi_people(self):
        """The demo people of this registration and their HR employees."""
        students = self.student_id | self.child_id
        people = [students, self.faculty_id, self.parent_id]
        if 'employee_id' in students._fields:
            people.append(students.employee_id)
        if self.faculty_id and 'emp_id' in self.faculty_id._fields:
            people.append(self.faculty_id.emp_id)
        return [p for p in people if p]

    def _bxi_mark_demo(self):
        """Mark this registration's people (and employees) as its own demo
        records: only its login sees them, and the school never does."""
        for records in self._bxi_people():
            records.sudo().write({'is_demo': True, 'demo_owner': self.id})

    def _bxi_copy_student(self, template, name, email=None, suffix=''):
        """A new student in the sample student's section, with their own
        copy of the sample's attendance, homework and published results."""
        env = self.env
        first, last = _split_name(name)
        student = env['op.student'].sudo().create({
            'first_name': first, 'last_name': last, 'gender': template.gender or 'o',
            'birth_date': template.birth_date, 'gr_no': 'DEMO-%05d%s' % (self.id, suffix),
            'email': email or False, 'phone': self.phone or False,
            'is_demo': True, 'demo_owner': self.id,
        })
        for enrollment in template.course_detail_ids.filtered(lambda e: e.state == 'running'):
            self._bxi_try('enrollment', lambda e=enrollment: env['op.student.course'].sudo().create({
                'student_id': student.id, 'course_id': e.course_id.id, 'batch_id': e.batch_id.id,
                'academic_years_id': e.academic_years_id.id, 'academic_term_id': e.academic_term_id.id,
                'subject_ids': [Command.set(e.subject_ids.ids)], 'state': 'running',
                'roll_number': 'D%s%s' % (self.id, suffix),
            }))
        self._bxi_try('attendance', lambda: self._bxi_copy_rows('op.attendance.line', template, student))
        self._bxi_try('app attendance', lambda: self._bxi_copy_attendance(template, student))
        self._bxi_try('exam attendance', lambda: self._bxi_copy_rows('op.exam.attendees', template, student))
        self._bxi_try('homework', lambda: env['op.assignment'].sudo().search(
            [('allocation_ids', 'in', template.id)]).write({'allocation_ids': [Command.link(student.id)]}))
        self._bxi_try('results', lambda: self._bxi_copy_results(template, student))
        return student

    def _bxi_try(self, what, func):
        """Copy one kind of sample data; a failure leaves it out of this
        demo (logged) instead of refusing the whole approval."""
        try:
            with self.env.cr.savepoint():
                func()
        except Exception:  # noqa: BLE001 - see docstring
            _logger.warning('Demo %s: could not copy the sample %s.', self.reference, what, exc_info=True)

    def _bxi_copy_rows(self, model, template, person, field='student_id'):
        Model = self.env[model].sudo()
        rows = Model.search([(field, '=', template.id)])
        if rows:
            Model.create([dict(vals, **{field: person.id}) for vals in rows.copy_data()])

    def _bxi_copy_attendance(self, template, student):
        """The attendance the app, portal and teacher screens show: the
        sample's marked hr.attendance rows (bxi_student_attendance), moved
        onto the new student's own attendance employee."""
        if 'employee_id' not in template._fields or not template.employee_id:
            return
        if not student.employee_id:
            student._ensure_attendance_employee()
        Attendance = self.env['hr.attendance'].sudo()
        rows = Attendance.search([('employee_id', '=', template.employee_id.id), ('status', '!=', False)],
                                 order='check_in, id')
        if rows:
            Attendance.create([dict(vals, employee_id=student.employee_id.id) for vals in rows.copy_data()])

    def _bxi_copy_results(self, template, student):
        """Published results: each marksheet line of the sample, with its
        result lines, for the new student in the same marksheet."""
        MarkLine = self.env['op.marksheet.line'].sudo()
        Result = self.env['op.result.line'].sudo()
        for line in MarkLine.search([('student_id', '=', template.id)]):
            copy = MarkLine.create({'student_id': student.id, 'marksheet_reg_id': line.marksheet_reg_id.id})
            results = Result.search([('marksheet_line_id', '=', line.id)])
            if results:
                Result.create([dict(vals, student_id=student.id, marksheet_line_id=copy.id)
                               for vals in results.copy_data()])

    def _bxi_copy_teacher(self, template):
        first, last = _split_name(self.name)
        vals = {
            'first_name': first, 'last_name': last, 'gender': template.gender or 'male',
            'birth_date': template.birth_date or '1990-01-01',
            'email': self.email, 'phone': self.phone or False,
            'faculty_subject_ids': [Command.set(template.faculty_subject_ids.ids)],
            'is_demo': True, 'demo_owner': self.id,
        }
        for field in ('can_create_lesson_plans', 'can_assign_homework', 'can_evaluate_assignments',
                      'can_enter_exam_marks', 'can_access_reports'):
            if field in template._fields:
                vals[field] = template[field]
        env = self.env
        # The timetable stays the sample's; its sections (and those the
        # sample is class teacher of) become this teacher's assigned ones,
        # so My Classes, attendance and homework show the same classes.
        sections = template.assigned_batch_ids if 'assigned_batch_ids' in template._fields else env['op.batch']
        sections |= env['op.batch'].sudo().search([('class_teacher_id', '=', template.id)])
        if 'bxi.timetable.line' in env:
            sections |= env['bxi.timetable.line'].sudo().search([('teacher_id', '=', template.id)]).timetable_id.batch_id
        if 'assigned_batch_ids' in template._fields:
            vals['assigned_batch_ids'] = [Command.set(sections.ids)]
            vals['assigned_course_ids'] = [Command.set((template.assigned_course_ids | sections.course_id).ids)]
        # Subject Mapping is not copied: a class's subject has one teacher.
        faculty = env['op.faculty'].sudo().create({k: v for k, v in vals.items() if k in template._fields})
        # Its own copy of the demo class, so what it does stays its own.
        # Without one the teacher would teach the shared sample class, where
        # every student demo sits: other visitors' students, and records it
        # may not change. So a failed copy refuses the approval instead
        # (the office sees why; nothing of the demo is kept).
        try:
            with env.cr.savepoint():
                own = self._bxi_copy_class(template, faculty)
        except Exception as exc:  # noqa: BLE001 - reported to the office as the reason
            _logger.warning('Demo %s: could not copy the demo class for the teacher.', self.reference, exc_info=True)
            raise UserError(_("Could not make the teacher's own copy of the demo class, so the demo was not "
                              'approved: %s') % (exc.args[0] if exc.args else exc)) from None
        if own and 'assigned_batch_ids' in faculty._fields:
            faculty.write({'assigned_batch_ids': [Command.set(own.ids)],
                           'assigned_course_ids': [Command.set(own.course_id.ids)]})
        return faculty

    def _bxi_create_parent(self, child):
        partner = self.env['res.partner'].sudo().create({
            'name': self.name, 'email': self.email, 'phone': self.phone or False})
        Relationship = self.env['op.parent.relationship'].sudo()
        relationship = Relationship.search([('name', 'in', ('Parent', 'Guardian'))], limit=1) \
            or Relationship.search([], limit=1) or Relationship.create({'name': 'Parent'})
        return self.env['op.parent'].sudo().create({
            'name': partner.id, 'relationship_id': relationship.id, 'mobile': self.phone or False,
            'student_ids': [Command.set(child.ids)], 'is_demo': True, 'demo_owner': self.id,
        })

    # -- reject, extend, end ----------------------------------------------------------

    def action_reject(self, reason=None):
        self._bxi_check_office()
        for reg in self:
            if reg.state != 'pending':
                raise UserError(_('Only a pending registration can be rejected.'))
            reg.sudo().write({'state': 'rejected', 'rejection_reason': reason or reg.rejection_reason or False})
            reg.sudo()._bxi_send('mail_template_demo_rejected')
        return True

    def action_extend(self, days=None):
        """More days from now (or from the current end, if later); an
        expired demo is opened again while its data is still there."""
        self._bxi_check_office()
        days = days or self._bxi_days()
        for reg in self:
            if reg.state not in ('approved', 'expired') or not reg.user_id:
                raise UserError(_('Only an approved or expired demo can be extended.'))
            if reg.data_purged:
                raise UserError(_("This demo's data was already deleted; ask the person to register again."))
            now = fields.Datetime.now()
            expires = max(now, reg.expires_at or now) + timedelta(days=days)
            reg.sudo().write({'state': 'approved', 'expires_at': expires, 'reminder_sent': False})
            reg.user_id.sudo().invalidate_recordset(['bxi_see_real', 'bxi_see_demo'])
            reg.user_id.sudo().write({'active': True, 'bxi_access_expires_at': expires})
            reg.message_post(body=_('Extended by %s days; demo now ends %s.') % (
                days, fields.Datetime.to_string(expires)))
            reg.sudo()._bxi_send('mail_template_demo_extended')
        return True

    def action_revoke(self):
        self._bxi_check_office()
        for reg in self:
            if reg.state != 'approved':
                raise UserError(_('Only an approved demo can be ended.'))
            reg.sudo()._bxi_end('revoked')
        return True

    @api.model
    def action_end_all(self):
        """Emergency stop: close registration and end every running demo."""
        self._bxi_check_office()
        self.env['ir.config_parameter'].sudo().set_param(PARAM % 'open', '')
        running = self.sudo().search([('state', '=', 'approved')])
        running._bxi_end('revoked')
        for reg in running:
            reg.message_post(body=_('Ended by "End all demos now".'))
        return len(running)

    def action_open_reject(self):
        """Backend button: Reject needs the reason written on the form."""
        if not self.rejection_reason:
            raise UserError(_('Write the rejection reason first; it is emailed to the person.'))
        return self.action_reject()

    def _bxi_end(self, state):
        """Switch the login off (every app session ends) and close the
        registration as `state` (expired or revoked)."""
        now = fields.Datetime.now()
        for reg in self:
            user = reg.user_id.sudo()
            if user:
                user.write({'bxi_access_expires_at': min(now, user.bxi_access_expires_at or now), 'active': False})
                self.env['bxi.api.token'].sudo()._revoke_all_for_user(user)
            reg.write({'state': state, 'expires_at': min(now, reg.expires_at or now)})
            reg._bxi_send('mail_template_demo_ended')

    # -- daily job ----------------------------------------------------------------------

    @api.model
    def _cron_demo_access(self):
        """Remind 3 days before the end, end expired demos, and delete the
        copied data of demos that ended more than the purge days ago."""
        now = fields.Datetime.now()
        Reg = self.sudo()
        for reg in Reg.search([('state', '=', 'approved'), ('reminder_sent', '=', False),
                               ('expires_at', '<=', now + timedelta(days=REMIND_DAYS_BEFORE)),
                               ('expires_at', '>', now)]):
            reg._bxi_send('mail_template_demo_reminder')
            reg.reminder_sent = True
        Reg.search([('state', '=', 'approved'), ('expires_at', '<=', now)])._bxi_end('expired')
        cutoff = now - timedelta(days=int_param(self.env, 'purge_days', DEFAULT_PURGE_DAYS))
        for reg in Reg.search([('state', 'in', ('expired', 'revoked')), ('data_purged', '=', False),
                               ('expires_at', '<=', cutoff)], limit=200):
            reg._bxi_purge()

    def _bxi_purge(self):
        """Delete the copied people and their data; the login stays
        switched off (its messages keep it from being deleted cleanly)."""
        self.ensure_one()
        self = plain(self.sudo())  # noqa: PLW0642 - demo and school records alike
        env = self.env
        # First what the demo made (homework, notes, messages...), then the people.
        self._bxi_purge_content()
        own = [('is_demo', '=', True), ('demo_owner', '=', self.id)]
        students = self.student_id | self.child_id | env['op.student'].with_context(active_test=False).search(own)
        if 'employee_id' in students._fields and students.employee_id:
            self._bxi_try('delete hr.attendance', lambda: env['hr.attendance'].sudo().search(
                [('employee_id', 'in', students.employee_id.ids)]).unlink())
        for model in ('op.assignment.sub.line', 'op.attendance.line', 'op.exam.attendees', 'op.result.line',
                      'op.marksheet.line', 'op.student.course'):
            self._bxi_try('delete %s' % model, lambda m=model: _unlink_submissions(env[m].sudo().search(
                [('student_id', 'in', students.ids)])))
        self._bxi_try('homework', lambda: env['op.assignment'].sudo().search(
            [('allocation_ids', 'in', students.ids)]).write(
            {'allocation_ids': [Command.unlink(s.id) for s in students]}))
        if self.faculty_id and 'bxi.subject.mapping' in env:
            self._bxi_try('delete subject mapping', lambda: env['bxi.subject.mapping'].sudo().search(
                [('teacher_id', '=', self.faculty_id.id)]).unlink())
        employee = self.faculty_id.emp_id if self.faculty_id and 'emp_id' in self.faculty_id._fields else None
        # Twice: a person a copied section still points at goes on the
        # second round, once the section is gone.
        for _round in range(2):
            for record in (self.parent_id, students, self.faculty_id, employee):
                record = record.exists() if record else record
                if record:
                    self._bxi_try('delete %s' % record._name, lambda r=record: r.sudo().with_context(
                        active_test=False).unlink())
            self._bxi_purge_content()
            self._bxi_try('delete own employees', lambda: env['hr.employee'].with_context(
                active_test=False).search(own).unlink())
        # The switched-off login stays (its messages refer to it) but lets go
        # of the email and username, so the person can register again.
        user = self.user_id.sudo().with_context(active_test=False)
        if user:
            self._bxi_try('free login', lambda: (
                user.write({'login': 'demo-ended-%s-%s' % (self.id, user.id), 'active': False}),
                user.partner_id.write({'email': False})))
        self.data_purged = True

    def _bxi_purge_content(self):
        """Delete what belongs to this demo, other than its people: what it
        made, and its copy of the demo class. Help tickets stay: they are the
        office's leads."""
        env = self.env
        own = [('is_demo', '=', True), ('demo_owner', '=', self.id)]
        sessions = env['op.exam.session'].with_context(active_test=False).search(own)
        if sessions:
            self._bxi_try('delete own results', lambda: (
                env['op.marksheet.register'].search([('exam_session_id', 'in', sessions.ids)]).unlink(),
                env['op.result.template'].search([('exam_session_id', 'in', sessions.ids)]).unlink()))
        homework = env['op.assignment'].with_context(active_test=False).search(own)
        if homework:
            self._bxi_try('delete own submissions', lambda: _unlink_submissions(env['op.assignment.sub.line'].search(
                [('assignment_id', 'in', homework.ids)])))
        if 'grading.assignment' in env and homework:
            # Homework is the child of a grading record (which holds the teacher).
            self._bxi_try('delete own grading', lambda: homework.grading_assignment_id.unlink())
        for model in reversed(SCOPED_MODELS):
            if model in env and model not in PEOPLE_MODELS and model != 'helpdesk.ticket':
                self._bxi_try('delete own %s' % model, lambda m=model: env[m].with_context(
                    active_test=False).search(own).unlink())

    # -- email --------------------------------------------------------------------------

    def _bxi_send(self, xmlid, **context):
        """Send one of the demo emails now; the mail is not kept (it may
        hold a one-time password)."""
        self.ensure_one()
        template = self.env.ref('bxi_demo_access.%s' % xmlid, raise_if_not_found=False)
        if not template or not self.email:
            return False
        sender = self.env['bxi.demo.email.code']._bxi_sender()
        mail_id = template.sudo().with_context(**context).send_mail(self.id, email_values={
            'email_to': self.email, 'recipient_ids': [Command.clear()], 'email_from': sender,
            'auto_delete': True})
        mail = self.env['mail.mail'].sudo().browse(mail_id)
        try:
            mail.send(raise_exception=False)
        except Exception:  # noqa: BLE001 - a mail problem must not undo the approval
            _logger.exception('Demo %s: sending %s failed.', self.reference, xmlid)
        sent = not mail.exists() or mail.state == 'sent'
        if mail.exists():
            mail.unlink()
        return sent

    def _bxi_notify_office(self):
        """A new registration: tell the addresses in the setting."""
        emails = [e.strip() for e in (get_param(self.env, 'notify_emails') or '').split(',') if '@' in e]
        template = self.env.ref('bxi_demo_access.mail_template_demo_new', raise_if_not_found=False)
        if not emails or not template:
            return
        sender = self.env['bxi.demo.email.code']._bxi_sender()
        for reg in self:
            template.sudo().send_mail(reg.id, email_values={
                'email_to': ','.join(emails), 'recipient_ids': [Command.clear()], 'email_from': sender})

    def _bxi_api_dict(self, detail=False):
        self.ensure_one()
        data = {
            'id': self.id, 'reference': self.reference, 'role': self.role, 'name': self.name,
            'email': self.email, 'phone': self.phone or None, 'organisation': self.organisation or None,
            'city': self.city or None, 'state': self.state,
            'state_label': dict(STATES)[self.state],
            'created_at': fields.Datetime.to_string(self.create_date),
            'expires_at': fields.Datetime.to_string(self.expires_at) if self.expires_at else None,
            'days_left': self.days_left if self.state == 'approved' else None,
            'login': self.user_id.login or None,
        }
        if detail:
            data.update({
                'designation': self.designation or None, 'child_name': self.child_name or None,
                'child_class': self.child_class or None, 'message': self.message or None,
                'email_verified': bool(self.email_verified_at),
                'approved_by': {'id': self.approved_by.id, 'name': self.approved_by.name}
                if self.approved_by else None,
                'approved_at': fields.Datetime.to_string(self.approved_at) if self.approved_at else None,
                'rejection_reason': self.rejection_reason or None,
                'data_deleted': self.data_purged,
                'student_id': self.student_id.id or None, 'teacher_id': self.faculty_id.id or None,
                'parent_id': self.parent_id.id or None, 'child_id': self.child_id.id or None,
            })
        return data

