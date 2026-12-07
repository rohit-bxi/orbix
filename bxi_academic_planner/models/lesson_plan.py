# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""A lesson plan for one chapter and one section, and whether it was
taught. Marking it taught starts its chapter for that section."""
from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError


class BxiLessonPlan(models.Model):
    _inherit = 'bxi.lesson.plan'

    chapter_id = fields.Many2one(
        'bxi.syllabus.chapter', string='Chapter', index=True, tracking=True,
        domain="[('class_id', '=', class_id), ('subject_id', '=', subject_id)]")
    batch_id = fields.Many2one('op.batch', string='Section', index=True, tracking=True,
                               domain="[('course_id', '=', class_id)]")
    taught = fields.Boolean('Taught', tracking=True, copy=False)
    taught_on = fields.Date('Taught On', tracking=True, copy=False)

    @api.constrains('chapter_id', 'class_id', 'subject_id', 'batch_id')
    def _check_bxi_planner_links(self):
        for plan in self:
            chapter = plan.chapter_id
            if chapter and (chapter.class_id != plan.class_id or chapter.subject_id != plan.subject_id):
                raise ValidationError(_('%(chapter)s is not a chapter of %(subject)s for %(class)s.',
                                        chapter=chapter.display_name, subject=plan.subject_id.name,
                                        **{'class': plan.class_id.name}))
            if plan.batch_id and plan.batch_id.course_id != plan.class_id:
                raise ValidationError(_('%(section)s is not a section of %(class)s.',
                                        section=plan.batch_id.display_name, **{'class': plan.class_id.name}))

    def action_bxi_mark_taught(self, taught=True, on=None):
        """Mark these plans taught on `on` (default today) - or, with
        taught=False, not taught. A taught plan with a chapter and a
        section starts that chapter for the section."""
        today = fields.Date.context_today(self)
        on = on or today
        if taught and on > today:
            raise UserError(_('A lesson cannot be marked taught on a future date.'))
        for plan in self:
            if taught and plan.state == 'rejected':
                raise UserError(_('%s was sent back for revision: resubmit it first.', plan.topic))
            plan.write({'taught': taught, 'taught_on': on if taught else False})
            if taught and plan.chapter_id and plan.batch_id:
                rows = plan.chapter_id._ensure_progress(plan.batch_id)
                rows.filtered(lambda r: r.state == 'pending')._bxi_set_state(
                    'in_progress', teacher=plan.teacher_id, on=on)
        return True
