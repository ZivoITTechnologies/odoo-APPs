# -*- coding: utf-8 -*-
from odoo import fields, models


class HrDepartment(models.Model):
    _inherit = 'hr.department'

    deel_id = fields.Char(string='Deel Department ID', copy=False, index=True)
