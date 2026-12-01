# -*- coding: utf-8 -*-
from odoo import api, fields, models


class ZivoDsFeedLine(models.Model):
    _name = 'zivo.ds.feed.line'
    _description = 'Supplier Stock Feed Line'
    _order = 'partner_id, product_id'
    _rec_name = 'product_id'

    partner_id = fields.Many2one('res.partner', 'Supplier', required=True, index=True, ondelete='cascade')
    product_id = fields.Many2one('product.product', 'Product', required=True, index=True, ondelete='cascade')
    supplier_sku = fields.Char('Supplier SKU')
    qty_available = fields.Float('Supplier Stock', digits='Product Unit')
    cost = fields.Float('Supplier Cost', digits='Product Price')
    lead_days = fields.Integer('Lead Time (days)')
    synced_at = fields.Datetime('Last Synced', default=fields.Datetime.now)
    company_id = fields.Many2one('res.company', default=lambda self: self.env.company)
    stale = fields.Boolean('Stale (> 24h)', compute='_compute_stale')

    _partner_product_uniq = models.Constraint(
        'UNIQUE(partner_id, product_id)', 'Only one feed line per supplier and product is allowed.')

    def _compute_stale(self):
        now = fields.Datetime.now()
        for line in self:
            line.stale = not line.synced_at or (now - line.synced_at).total_seconds() > 86400

    @api.model
    def _zivo_upsert(self, partner, product, qty, cost=None, lead_days=None, supplier_sku=None):
        """Create or update one feed line; sync the vendor price list; raise a cost-spike exception."""
        line = self.search([('partner_id', '=', partner.id), ('product_id', '=', product.id)], limit=1)
        vals = {'qty_available': qty, 'synced_at': fields.Datetime.now()}
        if supplier_sku:
            vals['supplier_sku'] = supplier_sku
        if lead_days is not None:
            vals['lead_days'] = lead_days
        seller = product.seller_ids.filtered(lambda s: s.partner_id == partner)[:1]
        if cost is not None:
            old_cost = line.cost or (seller.price if seller else 0.0)
            vals['cost'] = cost
            spike = self.env.company.zivo_ds_cost_spike_pct or 0.0
            if old_cost and spike and cost > old_cost * (1 + spike / 100.0):
                self.env['zivo.ds.exception']._zivo_raise(
                    'cost_spike',
                    self.env._('%(supplier)s raised the cost of %(product)s from %(old).2f to %(new).2f.',
                               supplier=partner.display_name, product=product.display_name,
                               old=old_cost, new=cost),
                    supplier_id=partner.id, product_id=product.id)
        if line:
            line.write(vals)
        else:
            vals.update({'partner_id': partner.id, 'product_id': product.id})
            if 'cost' not in vals and seller:
                vals['cost'] = seller.price
            if 'lead_days' not in vals and seller:
                vals['lead_days'] = seller.delay
            line = self.create(vals)
        seller_vals = {}
        if cost is not None:
            seller_vals['price'] = cost
        if lead_days is not None:
            seller_vals['delay'] = lead_days
        if supplier_sku:
            seller_vals['product_code'] = supplier_sku
        if seller:
            if seller_vals:
                seller.write(seller_vals)
        elif cost is not None:
            self.env['product.supplierinfo'].create(dict(
                seller_vals, partner_id=partner.id, product_tmpl_id=product.product_tmpl_id.id,
                product_id=product.id))
        return line
