"""The student's medical record behind the app's Health Report: lab
results, allergies and current medicines."""
from odoo import _, api, fields, models
from odoo.exceptions import ValidationError


class HealthLabResult(models.Model):
    _name = 'op.health.lab.result'
    _description = 'Lab Result'
    _order = 'test_date desc, sequence, id'

    student_id = fields.Many2one('op.student', string='Student', required=True, index=True, ondelete='cascade')
    sequence = fields.Integer(default=10)
    name = fields.Char(string='Test', required=True)
    test_date = fields.Date(required=True, default=fields.Date.context_today)
    value = fields.Char(string='Result', required=True, help='With its unit, e.g. 180 mg/dL')
    reference_range = fields.Char(help='e.g. <200 mg/dL')
    status = fields.Selection([
        ('optimal', 'Optimal'), ('good', 'Good'), ('normal', 'Normal'), ('low', 'Low'), ('high', 'High'),
        ('attention', 'Needs Attention'),
    ], required=True, default='normal')
    company_id = fields.Many2one('res.company', default=lambda self: self.env.company)


class HealthAllergy(models.Model):
    _name = 'op.health.allergy'
    _description = 'Allergy'
    _order = 'id'

    student_id = fields.Many2one('op.student', string='Student', required=True, index=True, ondelete='cascade')
    name = fields.Char(string='Allergy', required=True)
    severity = fields.Selection([('mild', 'Mild'), ('moderate', 'Moderate'), ('severe', 'Severe')],
                                required=True, default='mild')
    note = fields.Char()
    company_id = fields.Many2one('res.company', default=lambda self: self.env.company)

    @api.model_create_multi
    def create(self, vals_list):
        allergies = super().create(vals_list)
        # The Medical Alert ribbon reads this box.
        allergies.student_id.sudo().filtered(lambda s: not s.is_allergy).write({'is_allergy': True})
        return allergies


class HealthMedication(models.Model):
    _name = 'op.health.medication'
    _description = 'Medicine'
    _order = 'id'

    student_id = fields.Many2one('op.student', string='Student', required=True, index=True, ondelete='cascade')
    name = fields.Char(string='Medicine', required=True)
    dosage = fields.Char(help='e.g. 1000 IU daily')
    start_date = fields.Date()
    end_date = fields.Date(help='Empty = still taken.')
    company_id = fields.Many2one('res.company', default=lambda self: self.env.company)

    @api.constrains('start_date', 'end_date')
    def _check_dates(self):
        for medicine in self:
            if medicine.start_date and medicine.end_date and medicine.end_date < medicine.start_date:
                raise ValidationError(_('The medicine cannot end before it starts.'))


class OpStudent(models.Model):
    _inherit = 'op.student'

    _HEALTH_GROUPS = ('op_health_center.group_health_staff,op_health_center.group_health_manager,'
                      'openeducat_core.group_op_back_office_admin')

    lab_result_ids = fields.One2many('op.health.lab.result', 'student_id', string='Lab Results',
                                     groups=_HEALTH_GROUPS)
    allergy_ids = fields.One2many('op.health.allergy', 'student_id', string='Allergies', groups=_HEALTH_GROUPS)
    medication_ids = fields.One2many('op.health.medication', 'student_id', string='Medicines', groups=_HEALTH_GROUPS)
