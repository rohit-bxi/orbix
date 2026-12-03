##############################################################################
#
#    OpenEduCat Inc
#    Copyright (C) 2009-TODAY OpenEduCat Inc(<https://www.openeducat.org>).
#
#    This program is free software: you can redistribute it and/or modify
#    it under the terms of the GNU Lesser General Public License as
#    published by the Free Software Foundation, either version 3 of the
#    License, or (at your option) any later version.
#
#    This program is distributed in the hope that it will be useful,
#    but WITHOUT ANY WARRANTY; without even the implied warranty of
#    MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
#    GNU Lesser General Public License for more details.
#
#    You should have received a copy of the GNU Lesser General Public License
#    along with this program.  If not, see <http://www.gnu.org/licenses/>.
#
##############################################################################
from odoo import _, api, fields, models
from odoo.exceptions import ValidationError


class OpGradeConfiguration(models.Model):
    _name = "op.grade.configuration"
    _rec_name = "result"
    _description = "Grade Configuration"

    min_per = fields.Integer('Minimum Percentage', required=True)
    max_per = fields.Integer('Maximum Percentage', required=True)
    result = fields.Char('Result to Display', required=True)
    grade_point = fields.Float(
        'Grade Point', digits=(4, 2),
        help='GPA points of this grade, e.g. 4.0. Only the lowest grade may '
             'have 0: while another one does, no GPA is shown.')

    def _has_grade_points(self):
        """Whether a GPA can be worked out: only the lowest grade may be
        worth 0 points."""
        return len(self) > 1 and all(
            grade.grade_point for grade in self.sorted('min_per')[1:])

    @api.constrains("grade_point")
    def _check_grade_point(self):
        for record in self:
            if record.grade_point < 0:
                raise ValidationError(_("Grade Point cannot be negative."))

    def _for_percentage(self, percentage):
        """The grade of `percentage` among these. Ranges are whole numbers,
        so 80-89 covers everything below 90: 89.5 is not left without a
        grade."""
        for grade in self.sorted('min_per', reverse=True):
            if grade.min_per <= percentage < grade.max_per + 1:
                return grade
        # Bonus marks: above 100 is the top grade.
        return self.sorted('min_per', reverse=True)[:1] if percentage > 100 else self.browse()

    @api.constrains("max_per")
    def max_per_validation(self):
        for record in self:
            if record.max_per > 100:
                raise ValidationError(_(
                    "Maximum percentage should not be greater than 100"))
            if record.max_per < record.min_per:
                raise ValidationError(_(
                    "Minimum percentage should be not greater than Maximum percentage"))
