# -*- coding: utf-8 -*-
from odoo import api, fields, models

MYOB_TYPES = [
    ('customer', 'Customer'),
    ('supplier', 'Supplier'),
    ('item', 'Item'),
    ('invoice', 'Sale Invoice'),
    ('bill', 'Purchase Bill'),
    ('customer_payment', 'Customer Payment'),
    ('supplier_payment', 'Supplier Payment'),
]

TYPE_MODEL = {
    'customer': 'res.partner',
    'supplier': 'res.partner',
    'item': 'product.product',
    'invoice': 'account.move',
    'bill': 'account.move',
    'customer_payment': 'account.payment',
    'supplier_payment': 'account.payment',
}


class MyobMapping(models.Model):
    """Link between one Odoo record and one MYOB record of a company file."""
    _name = 'myob.mapping'
    _description = 'MYOB Record Mapping'
    _order = 'last_sync desc, id desc'

    backend_id = fields.Many2one('myob.backend', 'Connection', required=True, ondelete='cascade', index=True)
    company_id = fields.Many2one(related='backend_id.company_id', store=True)
    myob_type = fields.Selection(MYOB_TYPES, 'Type', required=True, index=True)
    res_model = fields.Char('Odoo Model', required=True, index=True)
    res_id = fields.Many2oneReference('Odoo Record ID', model_field='res_model', required=True, index=True)
    record_name = fields.Char('Odoo Record', compute='_compute_record_name')
    myob_uid = fields.Char('MYOB UID', required=True, index=True)
    myob_number = fields.Char('MYOB Number')
    myob_layout = fields.Char('MYOB Layout', help='Item or Service for invoices and bills.')
    row_version = fields.Char('Row Version')
    direction = fields.Selection([('import', 'Imported'), ('export', 'Exported')])
    last_sync = fields.Datetime('Last Synchronised', default=fields.Datetime.now)

    _uniq_myob = models.Constraint(
        'UNIQUE(backend_id, myob_type, myob_uid)', 'This MYOB record is already mapped.')
    _uniq_odoo = models.Constraint(
        'UNIQUE(backend_id, myob_type, res_model, res_id)', 'This Odoo record is already mapped.')

    @api.depends('res_model', 'res_id')
    def _compute_record_name(self):
        for rec in self:
            name = False
            if rec.res_model and rec.res_id and rec.res_model in self.env:
                record = self.env[rec.res_model].sudo().browse(rec.res_id).exists()
                name = record.display_name if record else '(deleted #%s)' % rec.res_id
            rec.record_name = name

    def action_open_record(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'res_model': self.res_model,
            'res_id': self.res_id,
            'view_mode': 'form',
            'target': 'current',
        }
