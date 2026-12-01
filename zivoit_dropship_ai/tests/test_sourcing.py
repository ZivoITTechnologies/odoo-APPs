# -*- coding: utf-8 -*-
import json

from odoo.exceptions import UserError
from odoo.tests import tagged

from .common import ZivoDsCommon


@tagged('post_install', '-at_install', 'zivo_ds')
class TestSourcing(ZivoDsCommon):

    def test_01_cheapest_supplier_gets_the_po(self):
        so, po = self._confirm_dropship()
        line = so.order_line
        self.assertEqual(line.zivo_ds_source, 'dropship')
        self.assertEqual(line.zivo_ds_supplier_id, self.supplier_cheap)
        self.assertEqual(po.partner_id, self.supplier_cheap, 'PO must go to the supplier chosen by the engine')
        self.assertTrue(po.zivo_ds_is_dropship)
        self.assertTrue(po._is_dropshipped())
        decision = so.zivo_ds_decision_ids
        self.assertEqual(len(decision), 1)
        self.assertEqual(len(json.loads(decision.candidates_json)), 2)
        self.assertIn('CheapSupply', decision.candidates_html)

    def test_02_fastest_strategy(self):
        self.rule.strategy = 'fastest'
        so, po = self._confirm_dropship()
        self.assertEqual(po.partner_id, self.supplier_fast)

    def test_03_best_score_strategy(self):
        self.rule.strategy = 'best_score'
        so, po = self._confirm_dropship()
        self.assertEqual(po.partner_id, self.supplier_fast)

    def test_04_balanced_strategy_prefers_region_and_score(self):
        self.rule.write({'strategy': 'balanced', 'w_cost': 10, 'w_speed': 30, 'w_score': 40, 'w_region': 20})
        self.supplier_fast.zivo_ds_region_state_ids = [(6, 0, self.state_ts.ids)]
        so, po = self._confirm_dropship()
        self.assertEqual(po.partner_id, self.supplier_fast)

    def test_05_feed_stock_excludes_short_supplier(self):
        Feed = self.env['zivo.ds.feed.line']
        Feed._zivo_upsert(self.supplier_cheap, self.product, 1.0)
        Feed._zivo_upsert(self.supplier_fast, self.product, 50.0)
        so, po = self._confirm_dropship(qty=5.0, price=1200.0)
        self.assertEqual(po.partner_id, self.supplier_fast, 'Supplier with too little feed stock must be skipped')

    def test_06_own_stock_first(self):
        self.env['stock.quant']._update_available_quantity(self.product, self.warehouse.lot_stock_id, 10.0)
        so = self._make_so(qty=2.0)
        so.action_confirm()
        self.assertEqual(so.order_line.zivo_ds_source, 'own_stock')
        self.assertFalse(so.order_line.purchase_line_ids, 'No PO when own stock covers the line')
        self.assertTrue(so.picking_ids.filtered(lambda p: not p.is_dropship), 'A normal delivery is created')

    def test_07_no_supplier_raises_exception(self):
        product = self.env['product.product'].create({
            'name': 'Orphan', 'type': 'consu', 'list_price': 100.0, 'route_ids': [(6, 0, self.dropship_route.ids)],
            'taxes_id': [(5, 0, 0)]})
        so = self._make_so(product=product, price=100.0)
        so._zivo_ds_run_engine(raise_on_block=False)
        self.assertEqual(so.order_line.zivo_ds_source, 'none')
        exc = self.env['zivo.ds.exception'].search([('sale_order_id', '=', so.id), ('exception_type', '=', 'no_supplier')])
        self.assertEqual(len(exc), 1)
        self.assertTrue(exc.suggested_action)
        so._zivo_ds_run_engine(raise_on_block=False)
        self.assertEqual(self.env['zivo.ds.exception'].search_count(
            [('sale_order_id', '=', so.id), ('exception_type', '=', 'no_supplier')]), 1, 'Exceptions are not duplicated')

    def test_08_margin_guard_blocks_then_manager_approves(self):
        so = self._make_so(price=560.0)  # cheapest landed cost 550 -> margin about 1.8%
        with self.assertRaises(UserError):
            so.action_confirm()
        self.assertEqual(so.state, 'draft')
        so.action_zivo_ds_approve_margin()
        so.action_confirm()
        self.assertEqual(so.state, 'sale')
        self.assertTrue(self.env['zivo.ds.exception'].search(
            [('sale_order_id', '=', so.id), ('exception_type', '=', 'margin')]))

    def test_09_margin_policy_flag_and_fees(self):
        self.env['zivo.ds.margin.policy'].create({
            'name': 'Marketplace', 'min_margin_pct': 30.0, 'channel_fee_pct': 15.0, 'action': 'flag'})
        so = self._make_so(price=1000.0)
        so.action_confirm()  # flag: confirmation goes through
        line = so.order_line
        self.assertAlmostEqual(line.zivo_ds_landed_cost, 550.0 + 150.0, places=2)
        self.assertAlmostEqual(line.zivo_ds_margin_pct, 30.0, places=2)
        so2 = self._make_so(price=900.0)
        so2.action_confirm()
        self.assertTrue(self.env['zivo.ds.exception'].search(
            [('sale_order_id', '=', so2.id), ('exception_type', '=', 'margin')]))

    def test_10_check_sourcing_preview_and_manual_override(self):
        so = self._make_so()
        res = so.action_zivo_ds_check_sourcing()
        self.assertEqual(res['tag'], 'display_notification')
        self.assertEqual(so.state, 'draft')
        self.assertTrue(so.zivo_ds_decision_ids)
        so.order_line.zivo_ds_manual = True
        so.order_line.zivo_ds_source = False
        so._zivo_ds_run_engine()
        self.assertFalse(so.order_line.zivo_ds_source, 'Manual lines are skipped by the engine')

    def test_11_freight_in_landed_cost(self):
        self.supplier_cheap.zivo_ds_freight_per_order = 100.0  # 550 + 100 = 650 > 600
        so, po = self._confirm_dropship()
        self.assertEqual(po.partner_id, self.supplier_fast)

    def test_12_cost_spike_exception(self):
        self.env['zivo.ds.feed.line']._zivo_upsert(self.supplier_cheap, self.product, 10.0, cost=700.0)
        exc = self.env['zivo.ds.exception'].search([('exception_type', '=', 'cost_spike'),
                                                    ('product_id', '=', self.product.id)])
        self.assertTrue(exc)
        self.assertEqual(self.seller_cheap.price, 700.0, 'Feed cost updates the vendor price list')
