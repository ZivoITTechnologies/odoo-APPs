# -*- coding: utf-8 -*-
from odoo import _, api, fields, models
from odoo.exceptions import UserError

BILLABLE = {
    'paid': ('paid',),
    'approved': ('paid', 'approved', 'processing', 'pending', 'awaiting_payment'),
}


class DeelInvoice(models.Model):
    _name = 'deel.invoice'
    _description = 'Deel Invoice'
    _inherit = ['mail.thread']
    _order = 'issued_date desc, id desc'

    name = fields.Char(string='Invoice Number', required=True)
    deel_id = fields.Char(string='Deel ID', required=True, index=True, copy=False)
    backend_id = fields.Many2one('deel.backend', required=True, ondelete='cascade')
    company_id = fields.Many2one(related='backend_id.company_id', store=True)
    company_currency_id = fields.Many2one(related='company_id.currency_id', string='Company Currency')
    invoice_type = fields.Selection([('worker', 'Worker Invoice'), ('deel_fee', 'Deel Fee Invoice')],
                                    default='worker', required=True)
    status = fields.Char(tracking=True)
    currency_id = fields.Many2one('res.currency', required=True)
    amount = fields.Monetary(string='Worker Amount')
    deel_fee = fields.Monetary(string='Deel Fee')
    vat_total = fields.Monetary(string='VAT')
    total = fields.Monetary()
    total_company_currency = fields.Monetary(
        string='Total (Company Currency)', currency_field='company_currency_id',
        compute='_compute_total_company_currency', store=True)
    issued_date = fields.Date()
    due_date = fields.Date()
    paid_date = fields.Date()
    issued_month = fields.Char(compute='_compute_issued_month', store=True)
    contract_id = fields.Many2one('deel.contract', index=True)
    contract_category = fields.Selection([
        ('eor', 'EOR'), ('payroll', 'Payroll'), ('contractor', 'Contractor'), ('deel_fee', 'Deel Fees')],
        string='Cost Category', compute='_compute_contract_category', store=True)
    employee_id = fields.Many2one(related='contract_id.employee_id', store=True)
    partner_id = fields.Many2one(related='contract_id.partner_id', store=True, readonly=False)
    country_id = fields.Many2one(related='contract_id.country_id', store=True)
    move_id = fields.Many2one('account.move', string='Vendor Bill', copy=False, readonly=True)
    bill_state = fields.Selection(related='move_id.state', string='Bill Status')
    raw_data = fields.Text(string='Deel Payload', readonly=True)

    _deel_uniq = models.Constraint('UNIQUE (backend_id, deel_id)', 'This Deel invoice is already imported.')

    @api.depends('total', 'currency_id', 'issued_date', 'company_id')
    def _compute_total_company_currency(self):
        for rec in self:
            company = rec.company_id or self.env.company
            if not rec.currency_id or rec.currency_id == company.currency_id:
                rec.total_company_currency = rec.total
            else:
                rec.total_company_currency = rec.currency_id._convert(
                    rec.total, company.currency_id, company, rec.issued_date or fields.Date.today())

    @api.depends('invoice_type', 'contract_id.category')
    def _compute_contract_category(self):
        for rec in self:
            rec.contract_category = 'deel_fee' if rec.invoice_type == 'deel_fee' else rec.contract_id.category

    @api.depends('issued_date')
    def _compute_issued_month(self):
        for rec in self:
            rec.issued_month = rec.issued_date.strftime('%Y-%m') if rec.issued_date else False

    def _is_billable(self):
        self.ensure_one()
        trigger = self.backend_id.bill_trigger or 'paid'
        return (self.status or '').lower() in BILLABLE.get(trigger, ('paid',)) and self.total > 0

    def action_create_bill(self):
        for rec in self:
            if rec.move_id:
                continue
            rec.backend_id.sudo().with_company(rec.company_id)._create_vendor_bill(rec)
        return self.action_open_bill() if len(self) == 1 else True

    def action_open_bill(self):
        self.ensure_one()
        if not self.move_id:
            raise UserError(_('No vendor bill linked to this Deel invoice yet.'))
        return {'type': 'ir.actions.act_window', 'res_model': 'account.move', 'view_mode': 'form',
                'res_id': self.move_id.id}

    def action_download_pdf(self):
        self.ensure_one()
        url = self.backend_id.sudo()._get_client().get_invoice_download_url(self.deel_id)
        if not url:
            raise UserError(_('Deel did not return a download link for this invoice.'))
        return {'type': 'ir.actions.act_url', 'url': url, 'target': 'new'}
