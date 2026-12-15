# -*- coding: utf-8 -*-
from odoo import api, fields, models


class DeelTimeOff(models.Model):
    _name = 'deel.time.off'
    _description = 'Deel Time Off'
    _order = 'date_from desc, id desc'

    name = fields.Char()
    deel_id = fields.Char(string='Deel ID', required=True, index=True, copy=False)
    backend_id = fields.Many2one('deel.backend', required=True, ondelete='cascade')
    company_id = fields.Many2one(related='backend_id.company_id', store=True)
    employee_id = fields.Many2one('hr.employee', index=True)
    department_id = fields.Many2one(related='employee_id.department_id', store=True)
    time_off_type = fields.Char(string='Type')
    date_from = fields.Date(string='From')
    date_to = fields.Date(string='To')
    amount = fields.Float(string='Duration')
    unit = fields.Char()
    status = fields.Char()
    description = fields.Char()
    color = fields.Integer(compute='_compute_color')

    _deel_uniq = models.Constraint('UNIQUE (backend_id, deel_id)', 'This Deel time off is already imported.')

    @api.depends('status')
    def _compute_color(self):
        for rec in self:
            rec.color = {'approved': 10, 'requested': 3, 'pending': 3, 'rejected': 1,
                         'cancelled': 1}.get((rec.status or '').lower(), 0)
