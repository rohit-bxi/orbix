# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""Teacher notifications: a lesson plan was approved or sent back, and -
each morning - marks still to enter and tests tomorrow."""
from datetime import datetime, time, timedelta

import pytz

from odoo import _, api, fields, models


class BxiLessonPlan(models.Model):
    _inherit = 'bxi.lesson.plan'

    def write(self, vals):
        reviewed = self.browse()
        if vals.get('state') in ('approved', 'rejected'):
            reviewed = self.filtered(lambda plan: plan.state != vals['state'])
        res = super().write(vals)
        if reviewed and not self.env.context.get('bxi_no_notify'):
            Notification = self.env['bxi.notification'].sudo()
            for plan in reviewed.sudo():
                user = plan.teacher_id.user_id
                if not user or not user.active:
                    continue
                if plan.state == 'approved':
                    title = _('Lesson plan approved: %s', plan.topic)
                else:
                    title = _('Lesson plan sent back: %s', plan.topic)
                body = '%s - %s' % (plan.subject_id.name or '', plan.class_id.name or '')
                Notification._notify(user, title, body, category='lesson_plan', record=plan)
        return res


class BxiTeacherAlerts(models.AbstractModel):
    _name = 'bxi.teacher.alerts'
    _description = 'Teacher Daily Alerts'

    @api.model
    def _already(self, user, category, record, since):
        return self.env['bxi.notification'].sudo().search_count([
            ('user_id', '=', user.id), ('category', '=', category), ('res_model', '=', record._name),
            ('res_id', '=', record.id), ('create_date', '>=', since)], limit=1)

    @api.model
    def _cron_daily(self):
        """Marks to enter (papers held but not yet marked) and tests
        tomorrow, once a day per teacher and paper."""
        Notification = self.env['bxi.notification'].sudo()
        tz = pytz.timezone(self.env.company.partner_id.tz or self.env.user.tz or 'Asia/Kolkata')
        today = datetime.now(tz).date()
        since = fields.Datetime.now() - timedelta(hours=20)
        tomorrow = today + timedelta(days=1)
        start = tz.localize(datetime.combine(tomorrow, time.min)).astimezone(pytz.utc).replace(tzinfo=None)
        end = start + timedelta(days=1)

        for exam in self.env['op.exam'].sudo().search([('state', '=', 'held'), ('end_time', '<', fields.Datetime.now())]):
            for user in exam.responsible_id.user_id.filtered('active'):
                if not self._already(user, 'marks_due', exam, since):
                    Notification._notify(user, _('Marks to enter: %s', exam.name),
                                         '%s - %s' % (exam.subject_id.name or '', exam.batch_id.name or ''),
                                         category='marks_due', record=exam)

        for exam in self.env['op.exam'].sudo().search([
                ('state', '=', 'schedule'), ('start_time', '>=', start), ('start_time', '<', end)]):
            for user in exam.responsible_id.user_id.filtered('active'):
                if not self._already(user, 'test_tomorrow', exam, since):
                    Notification._notify(user, _('Exam tomorrow: %s', exam.name),
                                         '%s - %s' % (exam.subject_id.name or '', exam.batch_id.name or ''),
                                         category='test_tomorrow', record=exam)

        for session in self.env['bxi.assessment.session'].sudo().search([
                ('state', '=', 'scheduled'), ('exam_date', '=', tomorrow)]):
            user = session.teacher_id.user_id
            if user and user.active and not self._already(user, 'test_tomorrow', session, since):
                Notification._notify(user, _('Online test tomorrow: %s', session.exam_id.name),
                                     '%s - %d students' % (session.class_id.name or '', len(session.student_ids)),
                                     category='test_tomorrow', record=session)
