# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
from odoo import api, models

# Used when the school has no grade configuration: (lowest %, letter).
DEFAULT_SCALE = ((90, 'A+'), (80, 'A'), (70, 'B+'), (60, 'B'), (50, 'C'), (40, 'D'), (0, 'E'))


class BxiGradeScale(models.AbstractModel):
    """Marks % to a letter grade: the school's grade configuration
    (openeducat_exam) when it has one, else A+ to E."""
    _name = 'bxi.grade.scale'
    _description = 'Letter Grade Scale'

    @api.model
    def _bxi_scale(self):
        """[(lowest %, letter)], best first."""
        configs = self.env['op.grade.configuration'].sudo().search([], order='min_per desc')
        if configs:
            return [(c.min_per, c.result) for c in configs]
        return list(DEFAULT_SCALE)

    @api.model
    def _bxi_letters(self):
        return [letter for _low, letter in self._bxi_scale()]

    @api.model
    def _bxi_letter(self, percent, scale=None):
        """The letter for `percent` (0-100), or False for None."""
        if percent is None:
            return False
        scale = scale or self._bxi_scale()
        for low, letter in scale:
            if percent >= low:
                return letter
        return scale[-1][1] if scale else False
