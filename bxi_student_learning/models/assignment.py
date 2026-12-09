# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""Homework details the app's Task Details screen shows that OpenEduCat
has no field for: chapter, difficulty, learning objectives and
requirements; and projects - homework whose type is marked "Project",
which the app's Project Workspace lists."""
from odoo import api, fields, models

DIFFICULTIES = [('easy', 'Easy'), ('medium', 'Medium'), ('hard', 'Hard')]


class GradingAssignmentType(models.Model):
    _inherit = 'grading.assignment.type'

    bxi_is_project = fields.Boolean(
        'Project', help="Homework of this type is a project: it shows on the student app's Project Workspace.")

    @api.model
    def _bxi_setup_project_type(self):
        """Run on install/upgrade: mark the school's "Project" type, or
        create one, unless some type is already marked."""
        if self.search_count([('bxi_is_project', '=', True)], limit=1):
            return
        types = self.search([('name', '=ilike', 'project')]) or self.search([('name', 'ilike', 'project')])
        if types:
            types.write({'bxi_is_project': True})
            return
        code = next(c for c in ('PROJECT', 'PRJ', 'BXI-PROJECT', 'BXI-PRJ-1')
                    if not self.search_count([('code', '=', c)], limit=1))
        self.create({'name': 'Project', 'code': code, 'bxi_is_project': True})


class OpAssignment(models.Model):
    _inherit = 'op.assignment'

    bxi_is_project = fields.Boolean(related='assignment_type.bxi_is_project', store=True, string='Project')

    bxi_chapter = fields.Char('Chapter')
    bxi_exercise = fields.Char('Exercise', help='The book exercise it covers, e.g. "Exercise 4.2".')
    bxi_difficulty = fields.Selection(DIFFICULTIES, string='Difficulty')
    bxi_learning_objectives = fields.Text('Learning Objectives', help='One objective per line.')
    bxi_requirements = fields.Text('Requirements', help='One requirement per line, e.g. "Submit in PDF format".')
    bxi_instructions = fields.Text(
        'Instructions', help='How to hand it in, shown under the description: "Submit your solutions as a PDF...".')
    # Task Details' "Attachments & Resources", editable in the back office:
    # the homework's own ir.attachment, files and links (a video, a site),
    # which the app's homework API lists.
    bxi_file_ids = fields.One2many(
        'ir.attachment', 'res_id', string='Files',
        domain=[('res_model', '=', 'op.assignment'), ('type', '=', 'binary')],
        context={'default_res_model': 'op.assignment', 'default_type': 'binary'})
    bxi_link_ids = fields.One2many(
        'ir.attachment', 'res_id', string='Resources',
        domain=[('res_model', '=', 'op.assignment'), ('type', '=', 'url')],
        context={'default_res_model': 'op.assignment', 'default_type': 'url'})

    def _compute_assignment_count_compute(self):
        # OpenEduCat sets the count of the whole recordset on every record
        # (`self.x = len(self.lines)`), so a list read showed the batch total
        # (14 on each homework instead of 0-2). Count each homework's own.
        for assignment in self:
            assignment.assignment_sub_line_count = len(assignment.assignment_sub_line)
