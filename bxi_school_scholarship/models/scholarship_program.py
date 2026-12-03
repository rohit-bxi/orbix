# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
from odoo import _, api, fields, models
from odoo.exceptions import ValidationError

SCHOLARSHIP_TYPES = [
    ('merit', 'Merit-Based'),
    ('need_based', 'Need-Based'),
    ('sports', 'Sports Scholarship'),
    ('academic_excellence', 'Academic Excellence'),
    ('other', 'Other'),
]

CATEGORIES = [
    ('academic', 'Academic'),
    ('stem', 'STEM'),
    ('arts', 'Arts'),
    ('leadership', 'Leadership'),
    ('sports', 'Sports'),
    ('community', 'Community'),
    ('other', 'Other'),
]


class ScholarshipProgram(models.Model):
    _name = 'bxi.scholarship.program'
    _description = 'Scholarship Program'
    _order = 'name'

    name = fields.Char(required=True)
    scholarship_type = fields.Selection(SCHOLARSHIP_TYPES, required=True, default='merit')
    description = fields.Text()
    default_coverage_type = fields.Selection([
        ('percentage', 'Percentage Discount'),
        ('fixed_amount', 'Fixed Amount'),
    ], string='Default Coverage Type', default='percentage')
    default_coverage_percentage = fields.Float('Default Coverage (%)')
    default_fixed_amount = fields.Monetary('Default Fixed Amount')
    default_max_amount_limit = fields.Monetary('Default Maximum Amount Limit')
    budget_amount = fields.Monetary(
        'Budget Allocated', help='Total budget allocated to this scholarship program.')
    currency_id = fields.Many2one('res.currency', default=lambda self: self.env.company.currency_id)
    active = fields.Boolean(default=True)
    company_id = fields.Many2one('res.company', default=lambda self: self.env.company)

    # -- what the student app shows ---------------------------------------------
    is_published = fields.Boolean('Show in the App', copy=False,
                                  help='Families can find this program in the app and apply for it.')
    subtitle = fields.Char(help='e.g. Academic Excellence Award')
    category = fields.Selection(CATEGORIES, default='academic', required=True)
    award_amount = fields.Monetary('Award Amount', help='The amount shown to families before a decision.')
    award_period = fields.Selection([('per_year', 'Per Year'), ('one_time', 'One-time')],
                                    default='per_year', required=True)
    duration_years = fields.Integer('Duration (Years)', default=1)
    renewable = fields.Boolean()
    application_fee = fields.Monetary(help='0 = free')
    academic_year_id = fields.Many2one('op.academic.year', string='Academic Year',
                                       help='Empty = the year the application is started in.')
    open_date = fields.Date('Applications Open')
    deadline_date = fields.Date('Application Deadline')
    decision_date = fields.Date('Expected Decision')
    disbursement_date = fields.Date('Award Applied On')
    course_ids = fields.Many2many('op.course', string='Eligible Classes', help='Empty = every class.')
    requires_essay = fields.Boolean(default=True)
    requires_income_certificate = fields.Boolean()
    requires_marksheet = fields.Boolean(default=True)
    requires_recommendation = fields.Boolean()
    eligibility_ids = fields.One2many('bxi.scholarship.eligibility', 'program_id', string='Eligibility', copy=True)
    step_ids = fields.One2many('bxi.scholarship.step', 'program_id', string='Application Process', copy=True)
    resource_ids = fields.One2many('bxi.scholarship.resource', 'program_id', string='Resources')

    scholarship_ids = fields.One2many('bxi.student.scholarship', 'program_id', string='Scholarships')
    recipient_count = fields.Integer(compute='_compute_budget_usage')
    amount_disbursed = fields.Monetary(compute='_compute_budget_usage')
    budget_utilization = fields.Float('Budget Utilization (%)', compute='_compute_budget_usage')

    @api.depends('scholarship_ids.scholarship_amount', 'scholarship_ids.approval_status',
                 'scholarship_ids.active', 'budget_amount')
    def _compute_budget_usage(self):
        for program in self:
            approved = program.scholarship_ids.filtered(
                lambda s: s.approval_status == 'approved' and s.active)
            program.recipient_count = len(approved)
            program.amount_disbursed = sum(approved.mapped('scholarship_amount'))
            program.budget_utilization = (
                program.amount_disbursed / program.budget_amount * 100.0) if program.budget_amount else 0.0

    @api.constrains('open_date', 'deadline_date', 'award_amount', 'application_fee', 'duration_years')
    def _check_app_values(self):
        for program in self:
            if program.open_date and program.deadline_date and program.open_date > program.deadline_date:
                raise ValidationError(_('The deadline must be after the day applications open.'))
            if program.award_amount < 0 or program.application_fee < 0:
                raise ValidationError(_('Award Amount and Application Fee cannot be negative.'))
            if program.duration_years < 1:
                raise ValidationError(_('Duration must be at least 1 year.'))

    def _amount_in(self, currency):
        """The program's award amount, in `currency`."""
        if not self.award_amount:
            return 0.0
        if not currency or not self.currency_id or currency == self.currency_id:
            return self.award_amount
        return self.currency_id._convert(
            self.award_amount, currency, self.company_id or self.env.company, fields.Date.context_today(self))

    def _total_value(self, amount):
        """`amount` over the whole duration."""
        return amount * (self.duration_years or 1) if self.award_period == 'per_year' else amount

    def _required_document_types(self):
        return [key for key, needed in (
            ('income_certificate', self.requires_income_certificate),
            ('marksheet', self.requires_marksheet),
            ('recommendation', self.requires_recommendation)) if needed]

    def _accepts_class(self, course):
        self.ensure_one()
        return not self.course_ids or course in self.course_ids

    def _application_year(self):
        """The academic year a new application belongs to."""
        self.ensure_one()
        today = fields.Date.context_today(self)
        return self.academic_year_id or self.env['op.academic.year'].sudo().search(
            [('start_date', '<=', today), ('end_date', '>=', today)], order='start_date desc', limit=1)

    def _active_application(self, student):
        """The student's live application for this program and year."""
        self.ensure_one()
        return self.env['bxi.student.scholarship'].sudo().search([
            ('program_id', '=', self.id), ('student_id', '=', student.id),
            ('academic_year_id', '=', self._application_year().id), ('approval_status', '!=', 'rejected'),
        ], limit=1)

    def _apply_error(self, student, course, submitting=False):
        """(code, message) why `student`, of class `course`, cannot apply -
        or, when `submitting`, cannot hand in an application - else None."""
        self.ensure_one()
        today = fields.Date.context_today(self)
        if not self.active or not self.is_published:
            return 'not_open', _('This scholarship is not open for applications.')
        if self.open_date and today < self.open_date:
            return 'not_open_yet', _('Applications open on %s.', fields.Date.to_string(self.open_date))
        if self.deadline_date and today > self.deadline_date:
            return 'deadline_passed', _('The deadline was %s.', fields.Date.to_string(self.deadline_date))
        if not self._accepts_class(course):
            return 'class_not_eligible', _('This scholarship is not for your class.')
        if not submitting:
            if not self._application_year():
                return 'no_academic_year', _('The school has not set up the current academic year.')
            if self._active_application(student):
                return 'already_applied', _('There is already an application for this scholarship.')
        return None
