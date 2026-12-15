# -*- coding: utf-8 -*-
from odoo import fields, models


class DeelTimesheet(models.Model):
    _name = 'deel.timesheet'
    _description = 'Deel Timesheet'
    _order = 'date desc, id desc'

    deel_id = fields.Char(string='Deel ID', required=True, index=True, copy=False)
    backend_id = fields.Many2one('deel.backend', required=True, ondelete='cascade')
    company_id = fields.Many2one(related='backend_id.company_id', store=True)
    contract_id = fields.Many2one('deel.contract', index=True)
    employee_id = fields.Many2one(related='contract_id.employee_id', store=True)
    date = fields.Date()
    quantity = fields.Float(string='Hours')
    description = fields.Char()
    status = fields.Char()
    source = fields.Selection([('deel', 'Pulled from Deel'), ('odoo', 'Pushed from Odoo')], default='deel')
    analytic_line_id = fields.Many2one('account.analytic.line', string='Odoo Timesheet Line')

    _deel_uniq = models.Constraint('UNIQUE (backend_id, deel_id)', 'This Deel timesheet is already imported.')
