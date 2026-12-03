# -*- coding: utf-8 -*-
from odoo import fields, models


class VertexTaxLine(models.Model):
    _name = 'vertex.tax.line'
    _description = 'Vertex Jurisdiction Tax Detail'
    _order = 'line_number, sequence, id'

    sale_order_id = fields.Many2one('sale.order', ondelete='cascade', index=True)
    move_id = fields.Many2one('account.move', ondelete='cascade', index=True)
    company_id = fields.Many2one('res.company')
    currency_id = fields.Many2one('res.currency')
    sequence = fields.Integer(default=10)
    line_number = fields.Integer('Line #')
    line_description = fields.Char('Document Line')
    jurisdiction = fields.Char()
    jurisdiction_type = fields.Char('Level')
    jurisdiction_code = fields.Char('Jurisdiction ID')
    imposition = fields.Char()
    tax_type = fields.Char()
    tax_result = fields.Char('Result')
    rate = fields.Float('Rate (%)', digits=(16, 4))
    taxable_amount = fields.Monetary('Taxable', currency_field='currency_id')
    tax_amount = fields.Monetary('Tax', currency_field='currency_id')
