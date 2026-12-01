# -*- coding: utf-8 -*-
from odoo.tests import TransactionCase


class ZivoDsCommon(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env = cls.env(context=dict(cls.env.context, tracking_disable=True, zivo_ds_offline=True))
        cls.company = cls.env.company
        cls.company.write({
            'zivo_ds_enabled': True, 'zivo_ds_min_margin_pct': 10.0, 'zivo_ds_margin_action': 'block',
            'zivo_ds_notify_customer': True, 'zivo_ds_block_bill_mismatch': True, 'zivo_ds_bill_tolerance_pct': 2.0,
        })
        # Start from a known rule set: one balanced default rule, no margin policies.
        cls.env['zivo.ds.routing.rule'].search([]).write({'active': False})
        cls.env['zivo.ds.margin.policy'].search([]).write({'active': False})
        cls.rule = cls.env['zivo.ds.routing.rule'].create({
            'name': 'Test rule', 'sequence': 1, 'strategy': 'cheapest', 'own_stock_first': True})
        cls.warehouse = cls.env['stock.warehouse'].search([('company_id', '=', cls.company.id)], limit=1)
        cls.dropship_route = cls.env.ref('stock_dropshipping.route_drop_shipping')
        cls.dropship_route.company_id = False
        india = cls.env.ref('base.in')
        cls.state_ts = cls.env.ref('base.state_in_ts')
        cls.state_mh = cls.env.ref('base.state_in_mh')
        cls.customer = cls.env['res.partner'].create({
            'name': 'Asha Customer', 'email': 'asha@example.com', 'country_id': india.id,
            'state_id': cls.state_ts.id, 'city': 'Hyderabad', 'street': '1 Main Road', 'zip': '500001'})
        cls.supplier_fast = cls.env['res.partner'].create({
            'name': 'FastSupply', 'zivo_ds_is_supplier': True, 'email': 'fast@example.com', 'zivo_ds_score': 90,
            'zivo_ds_transit_days': 2, 'country_id': india.id, 'state_id': cls.state_ts.id,
            'zivo_ds_return_window_days': 10, 'zivo_ds_restocking_fee_pct': 10.0})
        cls.supplier_cheap = cls.env['res.partner'].create({
            'name': 'CheapSupply', 'zivo_ds_is_supplier': True, 'email': 'cheap@example.com', 'zivo_ds_score': 55,
            'zivo_ds_transit_days': 6, 'country_id': india.id, 'state_id': cls.state_mh.id})
        cls.product = cls.env['product.product'].create({
            'name': 'DS Speaker', 'default_code': 'DS-SPK', 'type': 'consu', 'is_storable': True,
            'list_price': 1000.0, 'standard_price': 500.0, 'route_ids': [(6, 0, cls.dropship_route.ids)],
            'invoice_policy': 'order', 'purchase_method': 'receive', 'taxes_id': [(5, 0, 0)],
            'supplier_taxes_id': [(5, 0, 0)]})
        cls.seller_fast = cls.env['product.supplierinfo'].create({
            'partner_id': cls.supplier_fast.id, 'product_tmpl_id': cls.product.product_tmpl_id.id,
            'price': 600.0, 'delay': 1})
        cls.seller_cheap = cls.env['product.supplierinfo'].create({
            'partner_id': cls.supplier_cheap.id, 'product_tmpl_id': cls.product.product_tmpl_id.id,
            'price': 550.0, 'delay': 3})

    def _make_so(self, qty=1.0, price=1000.0, product=None, partner=None):
        return self.env['sale.order'].create({
            'partner_id': (partner or self.customer).id,
            'warehouse_id': self.warehouse.id,
            'order_line': [(0, 0, {'product_id': (product or self.product).id, 'product_uom_qty': qty,
                                   'price_unit': price, 'tax_ids': [(5, 0, 0)]})],
        })

    def _confirm_dropship(self, **kw):
        so = self._make_so(**kw)
        so.action_confirm()
        po = so.order_line.purchase_line_ids.order_id
        return so, po

    def _ship(self, po, carrier='delhivery', ref='123456789012'):
        po.button_confirm()
        shipment = po._zivo_ds_add_tracking(carrier, ref)
        picking = po._zivo_ds_dropship_picking()
        for move in picking.move_ids:
            move.quantity = move.product_uom_qty
        picking.button_validate()
        return shipment, picking
