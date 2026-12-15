# -*- coding: utf-8 -*-
from odoo import _, fields, models


class HrEmployee(models.Model):
    _inherit = 'hr.employee'

    deel_person_id = fields.Char(string='Deel Person ID', copy=False, index=True, groups='hr.group_hr_user')
    deel_backend_id = fields.Many2one('deel.backend', string='Deel Connection', copy=False,
                                      groups='hr.group_hr_user')
    deel_hiring_type = fields.Char(string='Deel Hiring Type', copy=False, groups='hr.group_hr_user')
    deel_hiring_status = fields.Char(string='Deel Status', copy=False, groups='hr.group_hr_user')
    deel_start_date = fields.Date(string='Deel Start Date', copy=False, groups='hr.group_hr_user')
    deel_last_sync = fields.Datetime(string='Last Deel Sync', copy=False, groups='hr.group_hr_user')
    deel_contract_ids = fields.One2many('deel.contract', 'employee_id', groups='hr.group_hr_user')
    deel_contract_count = fields.Integer(compute='_compute_deel_contract_count', groups='hr.group_hr_user')

    def _compute_deel_contract_count(self):
        for rec in self:
            rec.deel_contract_count = len(rec.deel_contract_ids)

    def action_view_deel_contracts(self):
        self.ensure_one()
        return {'type': 'ir.actions.act_window', 'name': _('Deel Contracts'), 'res_model': 'deel.contract',
                'view_mode': 'list,form', 'domain': [('employee_id', '=', self.id)]}
