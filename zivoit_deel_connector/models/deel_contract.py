# -*- coding: utf-8 -*-
from odoo import _, api, fields, models

from .deel_backend import CONTRACT_TYPES, TIME_BASED_TYPES


class DeelContract(models.Model):
    _name = 'deel.contract'
    _description = 'Deel Contract'
    _inherit = ['mail.thread']
    _order = 'start_date desc, id desc'

    name = fields.Char(required=True, tracking=True)
    deel_id = fields.Char(string='Deel ID', required=True, index=True, copy=False)
    backend_id = fields.Many2one('deel.backend', required=True, ondelete='cascade')
    company_id = fields.Many2one(related='backend_id.company_id', store=True)
    contract_type = fields.Selection(CONTRACT_TYPES, default='other', required=True)
    contract_type_raw = fields.Char(string='Deel Contract Type')
    category = fields.Selection([
        ('eor', 'EOR'), ('payroll', 'Payroll'), ('contractor', 'Contractor')],
        compute='_compute_category', store=True)
    is_time_based = fields.Boolean(compute='_compute_category', store=True)
    status = fields.Char(tracking=True)
    worker_name = fields.Char()
    worker_email = fields.Char()
    employee_id = fields.Many2one('hr.employee', index=True)
    partner_id = fields.Many2one('res.partner', string='Contractor Vendor')
    country_id = fields.Many2one('res.country', string='Worker Country')
    job_title = fields.Char()
    legal_entity_id = fields.Many2one('deel.legal.entity')
    currency_id = fields.Many2one('res.currency')
    rate = fields.Monetary(string='Rate / Salary', currency_field='currency_id')
    scale = fields.Char()
    frequency = fields.Char()
    start_date = fields.Date()
    end_date = fields.Date()
    invoice_ids = fields.One2many('deel.invoice', 'contract_id')
    timesheet_ids = fields.One2many('deel.timesheet', 'contract_id')
    invoice_count = fields.Integer(compute='_compute_invoice_stats')
    total_invoiced = fields.Monetary(compute='_compute_invoice_stats', currency_field='currency_id')
    timesheet_hours = fields.Float(compute='_compute_invoice_stats')
    raw_data = fields.Text(string='Deel Payload', readonly=True)

    _deel_uniq = models.Constraint('UNIQUE (backend_id, deel_id)', 'This Deel contract is already imported.')

    @api.depends('contract_type')
    def _compute_category(self):
        for rec in self:
            if rec.contract_type == 'eor':
                rec.category = 'eor'
            elif rec.contract_type in ('global_payroll', 'employee'):
                rec.category = 'payroll'
            else:
                rec.category = 'contractor'
            rec.is_time_based = rec.contract_type in TIME_BASED_TYPES

    def _compute_invoice_stats(self):
        for rec in self:
            rec.invoice_count = len(rec.invoice_ids)
            rec.total_invoiced = sum(rec.invoice_ids.mapped('total'))
            rec.timesheet_hours = sum(rec.timesheet_ids.mapped('quantity'))

    def action_view_invoices(self):
        self.ensure_one()
        return {'type': 'ir.actions.act_window', 'name': _('Invoices'), 'res_model': 'deel.invoice',
                'view_mode': 'list,form', 'domain': [('contract_id', '=', self.id)]}

    def action_view_timesheets(self):
        self.ensure_one()
        return {'type': 'ir.actions.act_window', 'name': _('Timesheets'), 'res_model': 'deel.timesheet',
                'view_mode': 'list,form', 'domain': [('contract_id', '=', self.id)]}

    def action_refresh_from_deel(self):
        for rec in self:
            backend = rec.backend_id.sudo()
            data = backend._get_client().get_contract(rec.deel_id)
            if data:
                backend._upsert_contract(data)
        return True
