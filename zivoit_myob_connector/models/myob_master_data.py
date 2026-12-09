# -*- coding: utf-8 -*-
from odoo import api, fields, models


class MyobCompanyFile(models.Model):
    _name = 'myob.company.file'
    _description = 'MYOB Company File'
    _order = 'name'

    name = fields.Char(required=True)
    backend_id = fields.Many2one('myob.backend', required=True, ondelete='cascade', index=True)
    company_id = fields.Many2one(related='backend_id.company_id', store=True)
    myob_id = fields.Char('Business ID / GUID', required=True)
    uri = fields.Char('API URI', required=True)
    country = fields.Char()
    product_version = fields.Char()
    serial_number = fields.Char()

    _uniq_file = models.Constraint(
        'UNIQUE(backend_id, myob_id)', 'This company file is already registered on the connection.')


class MyobAccount(models.Model):
    _name = 'myob.account'
    _description = 'MYOB General Ledger Account'
    _order = 'display_code, name'
    _rec_names_search = ['name', 'display_code']

    name = fields.Char(required=True)
    display_code = fields.Char('MYOB Code', help='MYOB DisplayID, e.g. 4-1000')
    backend_id = fields.Many2one('myob.backend', required=True, ondelete='cascade', index=True)
    company_id = fields.Many2one(related='backend_id.company_id', store=True)
    myob_uid = fields.Char('MYOB UID', required=True, index=True)
    account_type = fields.Char('MYOB Type')
    classification = fields.Char()
    is_header = fields.Boolean()
    active = fields.Boolean(default=True)
    odoo_account_id = fields.Many2one(
        'account.account', string='Odoo Account', check_company=True,
        help='Odoo account matched with this MYOB account. Used to choose the MYOB '
             'income/expense account when exporting products and service lines, and '
             'the Odoo account when importing service lines.')

    _uniq_uid = models.Constraint('UNIQUE(backend_id, myob_uid)', 'MYOB account already imported.')

    @api.depends('name', 'display_code')
    def _compute_display_name(self):
        for rec in self:
            rec.display_name = '%s %s' % (rec.display_code or '', rec.name or '') if rec.display_code else rec.name


class MyobTaxCode(models.Model):
    _name = 'myob.tax.code'
    _description = 'MYOB Tax Code'
    _order = 'code'
    _rec_names_search = ['code', 'name']

    code = fields.Char(required=True)
    name = fields.Char('Description')
    backend_id = fields.Many2one('myob.backend', required=True, ondelete='cascade', index=True)
    company_id = fields.Many2one(related='backend_id.company_id', store=True)
    myob_uid = fields.Char('MYOB UID', required=True, index=True)
    tax_type = fields.Char('MYOB Tax Type')
    rate = fields.Float('Rate (%)', digits=(16, 2))
    odoo_sale_tax_id = fields.Many2one(
        'account.tax', string='Odoo Sales Tax', check_company=True,
        domain="[('type_tax_use', '=', 'sale')]")
    odoo_purchase_tax_id = fields.Many2one(
        'account.tax', string='Odoo Purchase Tax', check_company=True,
        domain="[('type_tax_use', '=', 'purchase')]")

    _uniq_uid = models.Constraint('UNIQUE(backend_id, myob_uid)', 'MYOB tax code already imported.')

    @api.depends('code', 'name', 'rate')
    def _compute_display_name(self):
        for rec in self:
            rec.display_name = '%s (%s%%)' % (rec.code, ('%g' % rec.rate))
