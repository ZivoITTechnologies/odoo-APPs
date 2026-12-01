# -*- coding: utf-8 -*-
from datetime import timedelta

from odoo import fields
from odoo.tests import tagged

from .common import ZivoDsCommon


@tagged('post_install', '-at_install', 'zivo_ds')
class TestOperations(ZivoDsCommon):

    def test_01_po_confirmation_sets_sla(self):
        so, po = self._confirm_dropship()
        po.button_confirm()
        self.assertEqual(po.zivo_ds_ack_state, 'pending')
        self.assertTrue(po.zivo_ds_ack_deadline and po.zivo_ds_dispatch_deadline)
        self.assertLess(po.zivo_ds_ack_deadline, po.zivo_ds_dispatch_deadline)
        self.assertEqual(po.zivo_ds_sla_status, 'on_track')

    def test_02_auto_confirm_po(self):
        self.company.zivo_ds_auto_confirm_po = True
        so, po = self._confirm_dropship()
        self.assertEqual(po.state, 'purchase')
        self.assertEqual(po.zivo_ds_ack_state, 'pending')

    def test_03_watchdog_raises_and_ack_resolves(self):
        so, po = self._confirm_dropship()
        po.button_confirm()
        past = fields.Datetime.now() - timedelta(hours=1)
        po.write({'zivo_ds_ack_deadline': past, 'zivo_ds_dispatch_deadline': past})
        self.env['purchase.order']._cron_zivo_ds_sla_watchdog()
        Exc = self.env['zivo.ds.exception']
        ack = Exc.search([('purchase_order_id', '=', po.id), ('exception_type', '=', 'ack_late')])
        disp = Exc.search([('purchase_order_id', '=', po.id), ('exception_type', '=', 'dispatch_late')])
        self.assertTrue(ack and disp)
        self.assertEqual(ack.sale_order_id, so)
        self.assertEqual(po.zivo_ds_sla_status, 'breached')
        self.assertTrue(po.zivo_ds_delay_risk > 0)
        self.env['purchase.order']._cron_zivo_ds_sla_watchdog()
        self.assertEqual(Exc.search_count([('purchase_order_id', '=', po.id), ('exception_type', '=', 'ack_late')]), 1)
        po.action_zivo_ds_acknowledge()
        self.assertEqual(ack.state, 'resolved')
        po.action_zivo_ds_mark_dispatched()
        self.assertEqual(disp.state, 'resolved')
        self.assertEqual(po.zivo_ds_sla_status, 'done')

    def test_04_tracking_valid_notifies_customer(self):
        so, po = self._confirm_dropship()
        po.button_confirm()
        shipment = po._zivo_ds_add_tracking('delhivery', '1234 5678 9012', fields.Date.today() + timedelta(days=3))
        self.assertTrue(shipment.is_valid, shipment.validation_message)
        self.assertEqual(shipment.tracking_ref, '123456789012')
        self.assertTrue(shipment.customer_notified)
        self.assertEqual(shipment.customer_id, self.customer, 'Customer is the delivery address, not the supplier')
        mail = self.env['mail.mail'].search([('model', '=', 'zivo.ds.shipment'), ('res_id', '=', shipment.id)])
        self.assertIn(self.customer, mail.recipient_ids)
        self.assertIn('delhivery.com', shipment.tracking_url)
        self.assertTrue(po.zivo_ds_dispatch_date, 'Adding tracking marks the PO dispatched')
        self.assertEqual(po.zivo_ds_ack_state, 'acknowledged')
        self.assertEqual(so.zivo_ds_shipment_count, 1)

    def test_05_invalid_and_duplicate_tracking(self):
        so, po = self._confirm_dropship()
        po.button_confirm()
        bad = po._zivo_ds_add_tracking('indiapost', 'XYZ123')
        self.assertFalse(bad.is_valid)
        self.assertTrue(self.env['zivo.ds.exception'].search([('shipment_id', '=', bad.id), ('exception_type', '=', 'tracking_invalid')]))
        self.assertFalse(bad.customer_notified)
        good = po._zivo_ds_add_tracking('indiapost', 'EE123456789IN')
        self.assertTrue(good.is_valid)
        so2, po2 = self._confirm_dropship()
        po2.button_confirm()
        dup = po2._zivo_ds_add_tracking('indiapost', 'EE123456789IN')
        self.assertFalse(dup.is_valid)
        self.assertIn('Already used', dup.validation_message)

    def test_06_multi_package_and_delivery(self):
        so, po = self._confirm_dropship(qty=2.0, price=1500.0)
        po.button_confirm()
        s1 = po._zivo_ds_add_tracking('bluedart', '12345678901')
        s2 = po._zivo_ds_add_tracking('bluedart', '12345678902')
        self.assertEqual(len(po.zivo_ds_shipment_ids), 2)
        s1._zivo_add_event('out_for_delivery', 'With courier', 'Hyderabad')
        self.assertEqual(s1.state, 'out_for_delivery')
        (s1 | s2).action_mark_delivered()
        self.assertTrue(all(s.delivered_date for s in (s1 | s2)))

    def test_07_delivery_late_and_tracking_missing(self):
        so, po = self._confirm_dropship()
        po.button_confirm()
        picking = po._zivo_ds_dropship_picking()
        for move in picking.move_ids:
            move.quantity = move.product_uom_qty
        picking.button_validate()
        self.env['purchase.order']._cron_zivo_ds_sla_watchdog()
        Exc = self.env['zivo.ds.exception']
        missing = Exc.search([('picking_id', '=', picking.id), ('exception_type', '=', 'tracking_missing')])
        self.assertTrue(missing)
        shipment = po._zivo_ds_add_tracking('dtdc', 'D12345678', fields.Date.today() - timedelta(days=1))
        self.assertTrue(shipment.is_valid)
        self.assertEqual(missing.state, 'resolved')
        self.env['purchase.order']._cron_zivo_ds_sla_watchdog()
        self.assertTrue(Exc.search([('shipment_id', '=', shipment.id), ('exception_type', '=', 'delivery_late')]))

    def test_08_supplier_reject(self):
        so, po = self._confirm_dropship()
        po.button_confirm()
        po.action_zivo_ds_reject('Out of stock')
        self.assertEqual(po.zivo_ds_ack_state, 'rejected')
        exc = self.env['zivo.ds.exception'].search([('purchase_order_id', '=', po.id), ('exception_type', '=', 'no_supplier')])
        self.assertEqual(exc.sale_order_id, so)

    def test_09_india_gst_bill_to_ship_to(self):
        self.company.country_id = self.env.ref('base.in')
        so, po = self._confirm_dropship()
        po.button_confirm()
        picking = po._zivo_ds_dropship_picking()
        self.assertTrue(picking.is_dropship)
        self.assertEqual(picking.zivo_ds_ship_to_gstin, 'URP')
        self.assertEqual(picking.zivo_ds_dispatch_from_id, self.supplier_cheap)
        self.assertEqual(picking.zivo_ds_gst_status, 'ok')
        payload = picking._zivo_ds_ewaybill_payload()
        self.assertEqual(payload['shipToGSTIN'], 'URP')
        self.assertEqual(payload['transactionType'], 3, 'Dispatch from supplier = Bill-from/Dispatch-from')
        self.customer.vat = 'BADGSTIN'
        picking.invalidate_recordset()
        picking._compute_zivo_ds_gst()
        self.assertEqual(picking.zivo_ds_gst_status, 'missing')
        self.customer.vat = '36AABCU9603R1ZM'
        picking._compute_zivo_ds_gst()
        self.assertEqual(picking.zivo_ds_gst_status, 'ok')
        self.assertEqual(picking.zivo_ds_ship_to_gstin, '36AABCU9603R1ZM')

    def test_10_gst_exception_on_validation(self):
        self.company.write({'country_id': self.env.ref('base.in').id, 'zivo_ds_ewaybill_threshold': 500.0})
        self.supplier_cheap.state_id = False
        so, po = self._confirm_dropship()
        po.button_confirm()
        picking = po._zivo_ds_dropship_picking()
        self.assertEqual(picking.zivo_ds_gst_status, 'missing')
        for move in picking.move_ids:
            move.quantity = move.product_uom_qty
        picking.button_validate()
        self.assertTrue(self.env['zivo.ds.exception'].search([('picking_id', '=', picking.id), ('exception_type', '=', 'gst_missing')]))
        self.assertTrue(po.zivo_ds_dispatch_date, 'Validating the dropship transfer marks the PO dispatched')

    def test_11_white_label_slip_renders(self):
        so, po = self._confirm_dropship()
        po.button_confirm()
        picking = po._zivo_ds_dropship_picking()
        self.assertEqual(picking.partner_id, self.supplier_cheap, 'Odoo puts the supplier on dropship transfers')
        html, _ = self.env['ir.actions.report']._render_qweb_html(
            'zivoit_dropship_ai.report_zivo_ds_slip', picking.ids)
        self.assertIn(b'Packing Slip', html)
        self.assertIn(b'Asha Customer', html)
        self.assertNotIn(b'CheapSupply', html, 'Supplier name must not appear on the white-label slip')
