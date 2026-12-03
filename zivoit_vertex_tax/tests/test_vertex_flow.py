# -*- coding: utf-8 -*-
import json
from datetime import timedelta

from odoo import Command, fields
from odoo.exceptions import UserError, ValidationError
from odoo.tests import Form, tagged

from .common import VertexCommon


@tagged('post_install', '-at_install', 'vertex')
class TestVertexFlow(VertexCommon):

    # ---- sales orders ---------------------------------------------------------
    def test_sale_order_compute(self):
        order = self._create_order(self.customer_ca)
        self.assertTrue(order.is_vertex)
        order.action_vertex_compute()
        self.assertEqual(order.vertex_status, 'done')
        chair_line, rx_line = order.order_line
        self.assertEqual(chair_line.tax_ids.mapped('name'), ['Vertex 9.5%'])
        self.assertTrue(chair_line.tax_ids.is_vertex)
        self.assertFalse(rx_line.tax_ids, "Non-taxable product class must carry no tax")
        self.assertAlmostEqual(order.amount_tax, 19.0)
        self.assertAlmostEqual(order.vertex_total_tax, 19.0)
        self.assertAlmostEqual(order.vertex_tax_difference, 0.0)
        self.assertEqual(len(order.vertex_tax_line_ids), 6)
        self.assertAlmostEqual(sum(order.vertex_tax_line_ids.mapped('tax_amount')), 19.0)
        self.assertEqual(order.vertex_log_count, 1)

    def test_vertex_tax_reused_and_account(self):
        o1 = self._create_order(self.customer_ca)
        o2 = self._create_order(self.customer_ca)
        (o1 | o2).action_vertex_compute()
        self.assertEqual(o1.order_line[0].tax_ids, o2.order_line[0].tax_ids)
        tax = o1.order_line[0].tax_ids
        rep = tax.invoice_repartition_line_ids.filtered(lambda l: l.repartition_type == 'tax')
        self.assertEqual(rep.account_id, self.tax_account)
        self.assertEqual(tax.tax_group_id.name, 'Vertex Sales Tax')

    def test_rate_modes(self):
        order = self._create_order(self.customer_ca, [(self.prod_general, 10, 349.0)])
        order.action_vertex_compute()
        # jurisdiction amounts rounded separately by Vertex: 209.40 + 8.73 + 113.43
        self.assertAlmostEqual(order.vertex_total_tax, 331.56)
        self.assertEqual(order.order_line.tax_ids.name, 'Vertex 9.5%')
        self.assertAlmostEqual(order.amount_tax, 331.55)
        self.assertAlmostEqual(order.vertex_tax_difference, 0.01)
        self.config.rate_mode = 'exact'
        order.action_vertex_compute()
        self.assertEqual(order.order_line.tax_ids.name, 'Vertex 9.5003%')
        self.assertAlmostEqual(order.amount_tax, 331.56)
        self.assertAlmostEqual(order.vertex_tax_difference, 0.0)

    def test_confirm_triggers_calculation(self):
        order = self._create_order(self.customer_ca)
        order.action_confirm()
        self.assertEqual(order.state, 'sale')
        self.assertEqual(order.vertex_status, 'done')
        self.assertAlmostEqual(order.amount_tax, 19.0)

    def test_payload_content(self):
        order = self._create_order(self.customer_exempt)
        payload = order._vertex_prepare_payload(self.config, 'QUOTATION')
        self.assertEqual(payload['saleMessageType'], 'QUOTATION')
        self.assertEqual(payload['seller']['company'], 'ZIVO')
        self.assertEqual(payload['seller']['physicalOrigin']['mainDivision'], 'CA')
        self.assertTrue(payload['customer']['isTaxExempt'])
        self.assertEqual(payload['customer']['exemptionCertificate']['value'], 'EX-12345')
        self.assertEqual(payload['customer']['destination']['postalCode'], '90012')
        self.assertEqual(payload['lineItems'][0]['product'],
                         {'value': 'CHAIR-01', 'productClass': 'GENERAL'})
        self.assertEqual(payload['lineItems'][0]['extendedPrice'], 200.0)
        self.assertEqual(payload['currency']['isoCurrencyCodeAlpha'], order.currency_id.name)

    def test_exempt_customer(self):
        order = self._create_order(self.customer_exempt)
        order.action_vertex_compute()
        self.assertFalse(order.order_line.tax_ids)
        self.assertEqual(order.amount_tax, 0.0)
        self.assertEqual(set(order.vertex_tax_line_ids.mapped('tax_result')), {'EXEMPT'})

    def test_discount_is_applied(self):
        order = self._create_order(self.customer_ca, [(self.prod_general, 1, 200.0)])
        order.order_line.discount = 50.0
        order.action_vertex_compute()
        self.assertAlmostEqual(order.amount_tax, 9.5)

    def test_product_class_from_category(self):
        categ = self.env['product.category'].create({'name': 'Medical', 'vertex_product_class': 'EXEMPT'})
        product = self.env['product.product'].create({'name': 'Bandage', 'categ_id': categ.id})
        self.assertEqual(product.product_tmpl_id._vertex_product_class(), 'EXEMPT')
        self.config.default_product_class = 'GENERAL'
        other = self.env['product.product'].create({'name': 'Pen'})
        self.assertEqual(other.product_tmpl_id._vertex_product_class(self.config), 'GENERAL')

    def test_outdated_on_line_change(self):
        order = self._create_order(self.customer_ca)
        order.action_vertex_compute()
        order.order_line[0].product_uom_qty = 5
        self.assertEqual(order.vertex_status, 'outdated')
        order.action_vertex_compute()
        self.assertEqual(order.vertex_status, 'done')
        self.assertAlmostEqual(order.amount_tax, 47.5)

    def test_replace_taxes_disabled_keeps_other_taxes(self):
        self.config.replace_taxes = False
        order = self._create_order(self.customer_ca, [(self.prod_general, 1, 100.0)])
        default_tax = self.company_data['default_tax_sale']
        self.assertIn(default_tax, order.order_line.tax_ids)
        order.action_vertex_compute()
        self.assertIn(default_tax, order.order_line.tax_ids)
        self.assertTrue(order.order_line.tax_ids.filtered('is_vertex'))

    # ---- applicability ------------------------------------------------------
    def test_fiscal_position_gate(self):
        self.config.apply_to_all = False
        order = self._create_order(self.customer_ca)
        self.assertFalse(order.is_vertex)
        with self.assertRaises(UserError):
            order.action_vertex_compute()
        fpos = self.env['account.fiscal.position'].create({'name': 'US Vertex', 'is_vertex': True})
        order.fiscal_position_id = fpos
        self.assertTrue(order.is_vertex)
        order.action_vertex_compute()
        self.assertEqual(order.vertex_status, 'done')

    def test_country_filter(self):
        order = self._create_order(self.customer_be)
        self.assertFalse(order.is_vertex)
        order.action_confirm()
        self.assertEqual(order.vertex_status, 'none')

    def test_missing_zip_raises(self):
        partner = self.env['res.partner'].create({'name': 'No Zip', 'country_id': self.us.id})
        order = self._create_order(partner)
        with self.assertRaises(UserError):
            order.action_vertex_compute()

    def test_warn_mode_keeps_taxes(self):
        self.config.error_mode = 'warn'
        partner = self.env['res.partner'].create({'name': 'No Zip', 'country_id': self.us.id})
        order = self._create_order(partner)
        order.action_confirm()
        self.assertEqual(order.state, 'sale')
        self.assertEqual(order.vertex_status, 'error')
        self.assertTrue(order.vertex_message)

    # ---- invoices -------------------------------------------------------------
    def test_invoice_post_commits(self):
        move = self._create_invoice(self.customer_ca)
        self.assertTrue(move.is_vertex)
        move.action_post()
        self.assertEqual(move.state, 'posted')
        self.assertTrue(move.vertex_committed)
        self.assertEqual(move.vertex_status, 'committed')
        self.assertEqual(move.vertex_transaction_id, move.name)
        self.assertAlmostEqual(move.amount_tax, 19.0)
        tax_line = move.line_ids.filtered(lambda l: l.display_type == 'tax')
        self.assertEqual(tax_line.account_id, self.tax_account)
        logs = self.env['vertex.log'].search([('res_model', '=', 'account.move'), ('res_id', '=', move.id)])
        messages = [json.loads(l.request_body)['saleMessageType'] for l in logs]
        self.assertIn('INVOICE', messages)
        invoice_req = json.loads(logs.filtered(lambda l: 'INVOICE' in l.request_body)[:1].request_body)
        self.assertEqual(invoice_req['transactionId'], move.name)
        self.assertEqual(invoice_req['documentNumber'], move.name)

    def test_invoice_from_sale_order(self):
        order = self._create_order(self.customer_ca)
        order.action_confirm()
        order.order_line.qty_delivered = 0
        for line in order.order_line:
            line.qty_delivered = line.product_uom_qty
        invoice = order._create_invoices()
        invoice.action_post()
        self.assertTrue(invoice.vertex_committed)
        self.assertAlmostEqual(invoice.amount_tax, order.amount_tax)

    def test_credit_note_negative(self):
        refund = self._create_invoice(self.customer_ca, 'out_refund')
        refund.action_post()
        self.assertTrue(refund.vertex_committed)
        self.assertAlmostEqual(refund.amount_tax, 19.0)
        log = self.env['vertex.log'].search([
            ('res_model', '=', 'account.move'), ('res_id', '=', refund.id)], limit=1)
        self.assertLess(json.loads(log.request_body)['lineItems'][0]['extendedPrice'], 0)

    def test_reset_to_draft_deletes_transaction(self):
        move = self._create_invoice(self.customer_ca)
        move.action_post()
        move.button_draft()
        self.assertFalse(move.vertex_committed)
        self.assertTrue(self.env['vertex.log'].search_count([
            ('operation', '=', 'delete'), ('res_id', '=', move.id)]))
        move.action_post()
        self.assertTrue(move.vertex_committed)

    def test_vendor_bill_ignored(self):
        bill = self._create_invoice(self.customer_ca, 'in_invoice')
        self.assertFalse(bill.is_vertex)
        bill.action_post()
        self.assertFalse(bill.vertex_committed)

    def test_calc_on_invoice_disabled(self):
        self.config.calc_on_invoice = False
        move = self._create_invoice(self.customer_ca)
        move.action_post()
        self.assertFalse(move.vertex_committed)

    # ---- partner / wizard / config -------------------------------------------------
    def test_address_validation(self):
        self.customer_ca.action_vertex_validate_address()
        self.assertTrue(self.customer_ca.vertex_address_validated)
        self.assertTrue(self.customer_ca.vertex_tax_area_id)
        self.assertEqual(self.customer_ca.city, 'LOS ANGELES')
        self.assertTrue(self.customer_ca.zip.startswith('90012-'))
        self.customer_ca.street = 'Other street 1'
        self.assertFalse(self.customer_ca.vertex_address_validated)

    def test_bulk_wizard(self):
        orders = self._create_order(self.customer_ca) | self._create_order(self.customer_be)
        wizard = self.env['vertex.bulk.compute'].with_context(
            active_model='sale.order', active_ids=orders.ids).create({})
        self.assertEqual(wizard.document_count, 2)
        self.assertEqual(wizard.eligible_count, 1)
        wizard.action_compute()
        self.assertIn('1 document(s) recomputed', wizard.result_message)
        self.assertEqual(orders[0].vertex_status, 'done')

    def test_test_connection_simulator(self):
        action = self.config.action_test_connection()
        self.assertEqual(self.config.state, 'connected')
        self.assertEqual(action['params']['type'], 'success')
        self.assertIn('9.50', self.config.last_test_message)

    def test_simulated_log_uses_real_endpoint(self):
        order = self._create_order(self.customer_ca)
        order.action_vertex_compute()
        log = self.env['vertex.log'].search([('res_model', '=', 'sale.order'), ('res_id', '=', order.id)])
        self.assertEqual(log.url, 'https://calcconnect.vertexsmb.com/vertex-ws/v2/supplies')
        self.assertTrue(log.simulated)
        self.assertEqual(log.summary_message_type, 'QUOTATION')
        self.assertEqual(log.summary_document, order.name)
        self.assertEqual(log.summary_line_count, 2)
        self.assertAlmostEqual(log.summary_total_tax, 19.0)
        self.assertIn('Los Angeles', log.summary_destination)
        self.assertIn('(State)', log.summary_jurisdictions)

    def test_draft_invoice_has_no_fake_number(self):
        move = self._create_invoice(self.customer_ca)
        payload = move._vertex_prepare_payload(self.config, 'QUOTATION')
        self.assertNotIn('documentNumber', payload)
        order = self._create_order(self.customer_ca)
        self.assertEqual(order._vertex_prepare_payload(self.config, 'QUOTATION')['documentNumber'], order.name)

    def test_one_active_connection_per_company(self):
        with self.assertRaises(ValidationError):
            self.env['vertex.config'].create({'name': 'Second', 'company_id': self.env.company.id})

    def test_log_purge(self):
        self._create_order(self.customer_ca).action_vertex_compute()
        logs = self.env['vertex.log'].search([('config_id', '=', self.config.id)])
        self.assertTrue(logs)
        self.env.cr.execute("UPDATE vertex_log SET create_date = %s WHERE id IN %s",
                            (fields.Datetime.now() - timedelta(days=200), tuple(logs.ids)))
        self.env['vertex.config']._cron_purge_logs()
        self.assertFalse(logs.exists())

    def test_log_level_errors_only(self):
        self.config.log_level = 'errors'
        order = self._create_order(self.customer_ca)
        order.action_vertex_compute()
        self.assertEqual(order.vertex_log_count, 0)

    def test_sale_form_onchange(self):
        with Form(self.env['sale.order']) as form:
            form.partner_id = self.customer_ca
            with form.order_line.new() as line:
                line.product_id = self.prod_general
        order = form.save()
        self.assertTrue(order.is_vertex)
        order.action_vertex_compute()
        self.assertAlmostEqual(order.amount_tax, 9.5)
