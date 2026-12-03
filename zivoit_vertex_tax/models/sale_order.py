# -*- coding: utf-8 -*-
from odoo import api, fields, models


class SaleOrder(models.Model):
    _name = 'sale.order'
    _inherit = ['sale.order', 'vertex.document.mixin']

    vertex_tax_line_ids = fields.One2many(
        'vertex.tax.line', 'sale_order_id', string='Vertex Tax Details', copy=False)

    is_vertex = fields.Boolean('Uses Vertex', compute='_compute_is_vertex')
    vertex_total_tax = fields.Monetary(
        'Vertex Total Tax', copy=False, readonly=True, currency_field='currency_id')
    vertex_tax_difference = fields.Monetary(
        'Rounding Difference', compute='_compute_vertex_tax_difference',
        currency_field='currency_id',
        help="Difference between the tax returned by Vertex and the tax computed in Odoo.")

    @api.depends('company_id', 'fiscal_position_id', 'partner_id', 'partner_shipping_id')
    def _compute_is_vertex(self):
        self._vertex_compute_is_vertex()

    @api.depends('vertex_total_tax', 'amount_tax', 'vertex_status')
    def _compute_vertex_tax_difference(self):
        self._vertex_compute_difference()

    def _vertex_tax_link_field(self):
        return 'sale_order_id'

    def _vertex_destination_partner(self):
        return self.partner_shipping_id or self.partner_id

    def _vertex_origin_partner(self):
        warehouse = self['warehouse_id'] if 'warehouse_id' in self._fields else False
        if warehouse and warehouse.partner_id:
            return warehouse.partner_id
        return self.company_id.partner_id

    def _vertex_document_date(self):
        return (self.date_order and self.date_order.date()) or fields.Date.context_today(self)

    def _vertex_lines(self):
        result = []
        for line in self.order_line:
            if line.display_type or not line.product_uom_qty:
                continue
            unit = line.price_unit * (1.0 - (line.discount or 0.0) / 100.0)
            result.append({
                'line': line,
                'product': line.product_id,
                'quantity': line.product_uom_qty,
                'unit_price': unit,
                'extended': self.currency_id.round(unit * line.product_uom_qty),
                'name': line.name,
            })
        return result

    def write(self, vals):
        res = super().write(vals)
        if 'order_line' in vals or 'partner_shipping_id' in vals:
            self._vertex_mark_outdated()
        return res

    def action_confirm(self):
        for order in self.filtered(lambda o: o.state in ('draft', 'sent')):
            config = order._vertex_get_applicable_config()
            if config and config.calc_on_sale:
                order._vertex_compute_taxes('QUOTATION')
        return super().action_confirm()


class SaleOrderLine(models.Model):
    _inherit = 'sale.order.line'

    @api.model_create_multi
    def create(self, vals_list):
        lines = super().create(vals_list)
        lines.order_id._vertex_mark_outdated()
        return lines

    def write(self, vals):
        res = super().write(vals)
        if {'product_id', 'product_uom_qty', 'price_unit', 'discount'} & set(vals):
            self.order_id._vertex_mark_outdated()
        return res
