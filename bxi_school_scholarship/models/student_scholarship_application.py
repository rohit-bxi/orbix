# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""A family's own scholarship application: what they still have to fill
in, the files they sent and the steps the office ticks."""
from odoo import _, api, fields, models

from .scholarship_program_details import MANUAL_STEP_KINDS

# Document type -> (label, the office's "submitted" tick box).
DOCUMENT_TYPES = {
    'income_certificate': ('Income certificate', 'income_certificate_submitted'),
    'marksheet': ('Marksheet / transcript', 'academic_marksheet_submitted'),
    'recommendation': ('Recommendation letter', 'recommendation_letter_submitted'),
    'other': ('Other document', None),
}


class StudentScholarshipDocument(models.Model):
    _name = 'bxi.student.scholarship.document'
    _description = 'Scholarship Application Document'
    _order = 'id'

    scholarship_id = fields.Many2one('bxi.student.scholarship', required=True, ondelete='cascade', index=True)
    doc_type = fields.Selection([(key, label) for key, (label, _f) in DOCUMENT_TYPES.items()],
                                string='Type', required=True, default='other')
    attachment_id = fields.Many2one('ir.attachment', string='File', required=True, ondelete='cascade')

    @api.model_create_multi
    def create(self, vals_list):
        documents = super().create(vals_list)
        for document in documents:
            # The file belongs to this row: whoever may read the row may open it.
            document.attachment_id.sudo().write({'res_model': self._name, 'res_id': document.id})
        documents.scholarship_id._sync_document_ticks()
        return documents

    def unlink(self):
        removed = {}
        for document in self:
            removed.setdefault(document.scholarship_id, []).append(document.doc_type)
        attachments = self.attachment_id.sudo()
        res = super().unlink()
        attachments.exists().unlink()
        for scholarship, doc_types in removed.items():
            scholarship._clear_document_ticks(doc_types)
        return res


class StudentScholarshipStep(models.Model):
    _name = 'bxi.student.scholarship.step'
    _description = 'Scholarship Application Step Done'
    _order = 'sequence, id'

    scholarship_id = fields.Many2one('bxi.student.scholarship', required=True, ondelete='cascade', index=True)
    step_id = fields.Many2one('bxi.scholarship.step', required=True, ondelete='cascade')
    sequence = fields.Integer(related='step_id.sequence', store=True)
    name = fields.Char(related='step_id.name')
    done = fields.Boolean()
    done_date = fields.Date()

    _unique_step = models.Constraint('unique(scholarship_id, step_id)', 'This step is already on the application.')

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get('done') and not vals.get('done_date'):
                vals['done_date'] = fields.Date.context_today(self)
        return super().create(vals_list)

    def write(self, vals):
        if 'done' in vals and 'done_date' not in vals:
            vals = dict(vals, done_date=fields.Date.context_today(self) if vals['done'] else False)
        return super().write(vals)


class StudentScholarship(models.Model):
    _inherit = 'bxi.student.scholarship'

    origin = fields.Selection([('office', 'School Office'), ('family', 'Student / Parent')], string='Started By',
                              default='office', required=True, readonly=True, copy=False,
                              help='A draft started by the office stays hidden from the family.')
    applicant_user_id = fields.Many2one('res.users', string='Applied By', readonly=True, copy=False)
    submitted_date = fields.Date(readonly=True, copy=False)
    decision_date = fields.Date(readonly=True, copy=False)
    interview_date = fields.Date(copy=False)
    disbursement_date = fields.Date(string='Award Applied On', copy=False,
                                    help='When the award takes effect. Empty = the program\'s date.')
    essay = fields.Text(string='Essay / Statement', copy=False)
    application_document_ids = fields.One2many('bxi.student.scholarship.document', 'scholarship_id',
                                               string='Application Documents', copy=False)
    step_line_ids = fields.One2many('bxi.student.scholarship.step', 'scholarship_id', string='Steps', copy=False)
    award_amount = fields.Monetary(compute='_compute_award_amount',
                                   help='The fee discount once approved, else what the program offers.')
    progress = fields.Integer(string='Progress (%)', compute='_compute_progress')

    # In the database, so that two taps on Apply cannot start two.
    _unique_family_application = models.UniqueIndex(
        "(student_id, program_id, academic_year_id) WHERE origin = 'family' AND active IS TRUE"
        " AND approval_status != 'rejected'",
        'There is already an application for this scholarship.')

    @api.depends('approval_status', 'scholarship_amount', 'fixed_amount', 'program_id.award_amount',
                 'program_id.currency_id', 'currency_id')
    def _compute_award_amount(self):
        for scholarship in self:
            # The real discount wins once approved; a fixed sum beats the
            # program's headline only when there is no headline.
            offered = scholarship.program_id._amount_in(scholarship.currency_id)
            amount = scholarship.scholarship_amount if scholarship.approval_status == 'approved' else 0.0
            scholarship.award_amount = amount or offered or scholarship.scholarship_amount or scholarship.fixed_amount

    @api.depends('approval_status', 'essay', 'application_document_ids.doc_type', 'program_id',
                 'income_certificate_submitted', 'academic_marksheet_submitted', 'recommendation_letter_submitted')
    def _compute_progress(self):
        for scholarship in self:
            if scholarship.approval_status != 'draft':
                scholarship.progress = 100
                continue
            total = len(scholarship._required_items()) + 1  # + handing it in
            done = total - 1 - len(scholarship._missing_items())
            scholarship.progress = round(100.0 * done / total)

    # -- what is still to do ----------------------------------------------------

    def _required_items(self):
        """[(key, label)] the family has to provide, in order."""
        self.ensure_one()
        program = self.program_id
        items = [('essay', _('Submit essay'))] if program.requires_essay else []
        items += [(key, _('Upload %s', DOCUMENT_TYPES[key][0].lower())) for key in program._required_document_types()]
        return items

    def _missing_items(self):
        self.ensure_one()
        have = set(self.application_document_ids.mapped('doc_type'))
        missing = []
        for key, label in self._required_items():
            if key == 'essay':
                done = bool((self.essay or '').strip())
            else:
                # The office may have ticked a paper copy instead.
                done = key in have or self[DOCUMENT_TYPES[key][1]]
            if not done:
                missing.append((key, label))
        return missing

    def _sync_document_ticks(self):
        """Tick the office's "submitted" boxes for the files that arrived."""
        for scholarship in self:
            have = set(scholarship.application_document_ids.mapped('doc_type'))
            vals = {field: True for key, (_label, field) in DOCUMENT_TYPES.items()
                    if field and key in have and not scholarship[field]}
            if vals:
                scholarship.write(vals)

    def _clear_document_ticks(self, doc_types):
        """Untick the boxes of removed files that have no file left."""
        self.ensure_one()
        have = set(self.application_document_ids.mapped('doc_type'))
        vals = {DOCUMENT_TYPES[key][1]: False for key in set(doc_types) - have if DOCUMENT_TYPES[key][1]}
        if vals:
            self.write(vals)

    # -- steps ------------------------------------------------------------------

    def _sync_steps(self):
        """One row per program step the office ticks by hand."""
        for scholarship in self:
            wanted = scholarship.program_id.step_ids.filtered(lambda s: s.kind in MANUAL_STEP_KINDS)
            rows = scholarship.step_line_ids
            rows.filtered(lambda r: r.step_id.program_id != scholarship.program_id).unlink()
            missing = wanted - rows.exists().step_id
            if missing:
                self.env['bxi.student.scholarship.step'].create([
                    {'scholarship_id': scholarship.id, 'step_id': step.id} for step in missing])

    def action_sync_steps(self):
        self._sync_steps()

    def _application_steps(self):
        """[{step, done, date}] for the whole process of the program."""
        self.ensure_one()
        missing = {key for key, _label in self._missing_items()}
        sent = self.approval_status != 'draft'
        decided = self.approval_status in ('approved', 'rejected')
        rows = {row.step_id: row for row in self.step_line_ids}
        result = []
        for step in self.program_id.step_ids:
            if step.kind == 'application':
                done, when = sent, self.submitted_date
            elif step.kind == 'documents':
                files = {key for key in missing if key.startswith('document:') or key in DOCUMENT_TYPES}
                done, when = sent or not files, self.submitted_date
            elif step.kind == 'decision':
                done, when = decided, self.decision_date or self.approval_date
            else:
                row = rows.get(step)
                done, when = bool(row and row.done), row and row.done_date
            result.append({'step': step, 'done': done, 'date': when if done else False})
        return result

    # -- life cycle -------------------------------------------------------------

    @api.model_create_multi
    def create(self, vals_list):
        scholarships = super().create(vals_list)
        scholarships._sync_steps()
        return scholarships

    def write(self, vals):
        res = super().write(vals)
        if 'program_id' in vals:
            self._sync_steps()
        return res

    def unlink(self):
        # Through the ORM, so the files go too.
        self.application_document_ids.unlink()
        return super().unlink()

    def action_submit(self):
        res = super().action_submit()
        self._sync_steps()
        self.write({'submitted_date': fields.Date.context_today(self)})
        return res

    def action_approve(self):
        res = super().action_approve()
        self.write({'decision_date': fields.Date.context_today(self)})
        return res

    def action_reject(self):
        res = super().action_reject()
        self.write({'decision_date': fields.Date.context_today(self)})
        return res

    def action_reset_to_draft(self):
        res = super().action_reset_to_draft()
        self.write({'submitted_date': False, 'decision_date': False})
        return res

    @api.model
    def _family_domain(self):
        """What a family may see: never the office's own drafts."""
        return ['|', ('origin', '=', 'family'), ('approval_status', '!=', 'draft')]
