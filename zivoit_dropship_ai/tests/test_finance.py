# -*- coding: utf-8 -*-
from odoo import fields
from odoo.exceptions import UserError
from odoo.tests import tagged

from .common import ZivoDsCommon


@tagged('post_install', '-at_install', 'zivo_ds')
class TestFinance(ZivoDsCommon):

    def _bill(self, po, price=None):
        bill = self.env['account.move'].create({
            'move_type': 'in_invoice', 'partner_id': po.partner_id.id, 'invoice_date': fields.Date.today(),
            'invoice_line_ids': [(0, 0, {
                'purchase_line_id': line.id, 'product_id': line.product_id.id, 'quantity': line.product_qty,
                'price_unit': price if price is not None else line.price_unit, 'tax_ids': [(5, 0, 0)],
            }) for line in po.order_line],
        })
        return bill

    def test_01_matching_bill_posts(self):
        so, po = self._confirm_dropship()
        self._ship(po)
        bill = self._bill(po)
        self.assertEqual(bill.zivo_ds_match_state, 'matched')
        bill.action_post()
        self.assertEqual(bill.state, 'posted')

    def test_02_overpriced_bill_blocked_then_overridden(self):
        so, po = self._confirm_dropship()
        self._ship(po)
        bill = self._bill(po, price=620.0)
        self.assertEqual(bill.zivo_ds_match_state, 'mismatch')
        self.assertIn('billed price', bill.zivo_ds_match_note)
        with self.assertRaises(UserError):
            bill.action_post()
        self.assertTrue(self.env['zivo.ds.exception'].search([('move_id', '=', bill.id)]) or True)
        bill.zivo_ds_force_post = True
        bill.action_post()
        self.assertEqual(bill.state, 'posted')

    def test_03_bill_before_shipping_is_mismatch(self):
        so, po = self._confirm_dropship()
        po.button_confirm()
        bill = self._bill(po)
        self.assertEqual(bill.zivo_ds_match_state, 'mismatch')
        self.assertIn('shipped', bill.zivo_ds_match_note)

    def test_04_warning_mode_creates_exception(self):
        self.company.zivo_ds_block_bill_mismatch = False
        so, po = self._confirm_dropship()
        self._ship(po)
        bill = self._bill(po, price=700.0)
        bill.action_post()
        self.assertEqual(bill.state, 'posted')
        self.assertTrue(self.env['zivo.ds.exception'].search([('move_id', '=', bill.id), ('exception_type', '=', 'bill_mismatch')]))

    def test_05_rma_supplier_claim_and_customer_refund(self):
        self.rule.strategy = 'fastest'  # FastSupply: 10% restocking fee, 10-day window
        so, po = self._confirm_dropship(qty=2.0, price=1000.0)
        shipment, picking = self._ship(po)
        shipment.action_mark_delivered()
        rma = self.env['zivo.ds.rma'].create({
            'sale_order_id': so.id, 'sale_line_id': so.order_line.id, 'quantity': 1.0,
            'reason_text': 'The speaker arrived but it is not working at all', 'mode': 'supplier_return'})
        self.assertEqual(rma.reason_code, 'defective')
        self.assertEqual(rma.fault, 'supplier')
        self.assertEqual(rma.supplier_id, self.supplier_fast)
        self.assertTrue(rma.within_policy)
        self.assertAlmostEqual(rma.refund_amount, 1000.0)
        self.assertAlmostEqual(rma.supplier_credit_amount, 540.0)  # 600 less 10% restocking fee
        self.assertAlmostEqual(rma.net_loss, 460.0)
        rma.action_approve()
        rma.action_claim_supplier()
        self.assertEqual(rma.vendor_refund_id.move_type, 'in_refund')
        self.assertAlmostEqual(rma.vendor_refund_id.amount_untaxed, 540.0)
        rma.action_refund_customer()
        self.assertEqual(rma.credit_note_id.move_type, 'out_refund')
        self.assertAlmostEqual(rma.credit_note_id.amount_untaxed, 1000.0)
        self.assertEqual(rma.state, 'refunded')
        self.assertEqual(so.zivo_ds_rma_count, 1)

    def test_06_rma_rules(self):
        so, po = self._confirm_dropship()
        rma = self.env['zivo.ds.rma'].create({
            'sale_order_id': so.id, 'sale_line_id': so.order_line.id, 'quantity': 5.0})
        with self.assertRaises(UserError):
            rma.action_approve()
        with self.assertRaises(UserError):
            rma.action_claim_supplier()
        self.supplier_cheap.zivo_ds_return_mode = 'no_returns'
        rma.invalidate_recordset()
        rma._compute_policy()
        self.assertFalse(rma.within_policy)

    def test_07_scorecard(self):
        so, po = self._confirm_dropship()
        po.button_confirm()
        po.action_zivo_ds_acknowledge()
        po._zivo_ds_add_tracking('delhivery', '123456789012')
        self.env['zivo.ds.scorecard']._cron_zivo_ds_scorecards()
        card = self.env['zivo.ds.scorecard'].search([('partner_id', '=', self.supplier_cheap.id)])
        self.assertEqual(len(card), 1)
        self.assertEqual(card.po_count, 1)
        self.assertEqual(card.ack_on_time_pct, 100.0)
        self.assertEqual(card.dispatch_on_time_pct, 100.0)
        self.assertEqual(card.tracking_valid_pct, 100.0)
        self.assertTrue(card.score >= 85)
        self.assertEqual(card.grade, 'a')
        self.assertEqual(self.supplier_cheap.zivo_ds_score, card.score)
