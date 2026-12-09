# -*- coding: utf-8 -*-
from datetime import timedelta
from unittest.mock import patch

from odoo import Command, fields
from odoo.exceptions import UserError
from odoo.tests import tagged

from odoo.addons.account.tests.common import AccountTestInvoicingCommon

from .fake_myob import CF, FakeMyob


@tagged('post_install', '-at_install', 'myob')
class TestMyobSync(AccountTestInvoicingCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.env.user.group_ids |= cls.env.ref('zivoit_myob_connector.group_myob_manager')
        cls.backend = cls.env['myob.backend'].create({
            'name': 'MYOB Test',
            'company_id': cls.company.id,
            'client_id': 'key-123',
            'client_secret': 'secret-456',
            'state': 'connected',
            'export_from_date': fields.Date.today() - timedelta(days=365),
        })
        cls.cf = cls.env['myob.company.file'].create({
            'backend_id': cls.backend.id, 'name': 'Demo Pty Ltd',
            'myob_id': CF.rsplit('/', 1)[-1], 'uri': CF})
        cls.backend.company_file_id = cls.cf
        cls.env['myob.token'].create({
            'backend_id': cls.backend.id, 'access_token': 'access-1', 'refresh_token': 'refresh-0',
            'expires_at': fields.Datetime.now() + timedelta(minutes=20)})
        cls.sale_rate = cls.tax_sale_a.amount
        cls.purchase_rate = cls.tax_purchase_a.amount

    def setUp(self):
        super().setUp()
        self.fake = FakeMyob()
        self.fake.add('GeneralLedger/Account', {'DisplayID': '4-1000', 'Name': 'Sales', 'Type': 'Income',
                                                'Classification': 'Income', 'IsHeader': False, 'IsActive': True})
        self.fake.add('GeneralLedger/Account', {'DisplayID': '6-1000', 'Name': 'Purchases', 'Type': 'Expense',
                                                'Classification': 'Expense', 'IsHeader': False, 'IsActive': True})
        self.fake.add('GeneralLedger/Account', {'DisplayID': '1-1110', 'Name': 'Cheque Account', 'Type': 'Bank',
                                                'Classification': 'Asset', 'IsHeader': False, 'IsActive': True})
        self.fake.add('GeneralLedger/Account', {'DisplayID': '4-0000', 'Name': 'Income', 'Type': 'Income',
                                                'Classification': 'Income', 'IsHeader': True, 'IsActive': True})
        self.gst = self.fake.add('GeneralLedger/TaxCode', {
            'Code': 'GST', 'Description': 'Goods & Services Tax', 'Type': 'GoodsServicesTax',
            'Rate': self.sale_rate})
        self.nt = self.fake.add('GeneralLedger/TaxCode', {
            'Code': 'N-T', 'Description': 'Not Reportable', 'Type': 'GoodsServicesTax', 'Rate': 0.0})
        if self.purchase_rate != self.sale_rate:
            self.fake.add('GeneralLedger/TaxCode', {'Code': 'GSTP', 'Description': 'Purchase tax',
                                                    'Type': 'GoodsServicesTax', 'Rate': self.purchase_rate})
        self.partner_a.customer_rank = 1
        self.partner_b.supplier_rank = 1

    # ---------------------------------------------------------------- helpers
    def sync(self, *operations):
        with self.fake.patched():
            return self.backend._run_sync(operations=list(operations))

    def master(self):
        log = self.sync('master')
        self.assertEqual(log.state, 'done', log.summary)
        return log

    def mapping(self, myob_type, record):
        return self.env['myob.mapping'].search([
            ('backend_id', '=', self.backend.id), ('myob_type', '=', myob_type),
            ('res_model', '=', record._name), ('res_id', '=', record.id)])

    def make_invoice(self, move_type='out_invoice', partner=None, product=True, price=100.0, qty=2.0, post=True):
        partner = partner or (self.partner_a if move_type.startswith('out') else self.partner_b)
        tax = self.tax_sale_a if move_type.startswith('out') else self.tax_purchase_a
        line = {'name': 'Consulting', 'quantity': qty, 'price_unit': price, 'tax_ids': [Command.set(tax.ids)]}
        if product:
            line['product_id'] = self.product_a.id
        move = self.env['account.move'].create({
            'move_type': move_type, 'partner_id': partner.id,
            'invoice_date': fields.Date.today(), 'ref': 'PO-778',
            'invoice_line_ids': [Command.create(line)]})
        if post:
            move.action_post()
        return move

    # ================================================================== OAuth
    def test_oauth_connect_and_callback(self):
        backend = self.env['myob.backend'].create({
            'name': 'New', 'client_id': 'key-123', 'client_secret': 's', 'company_id': self.company.id})
        action = backend.action_connect()
        self.assertIn('secure.myob.com/oauth2/account/authorize', action['url'])
        self.assertTrue(backend.oauth_state.startswith('%s-' % backend.id))
        with self.assertRaises(UserError):
            backend._oauth_callback('good-code', 'forged-state')
        with self.fake.patched():
            backend._oauth_callback('good-code', backend.oauth_state, business_id=CF.rsplit('/', 1)[-1])
        self.assertEqual(backend.state, 'connected')
        self.assertTrue(backend.is_authorised)
        self.assertEqual(backend.connected_user, 'owner@example.com')
        self.assertEqual(backend.company_file_id.uri, CF)
        self.assertEqual(backend.company_file_id.name, 'Demo Pty Ltd')
        self.assertFalse(backend.oauth_state)

    def test_connect_requires_credentials(self):
        backend = self.env['myob.backend'].create({'name': 'Empty', 'company_id': self.company.id})
        with self.assertRaises(UserError):
            backend.action_connect()

    def test_expired_token_is_refreshed_and_persisted(self):
        token = self.env['myob.token'].search([('backend_id', '=', self.backend.id)])
        token.expires_at = fields.Datetime.now() - timedelta(minutes=1)
        self.master()
        self.assertEqual(self.fake.refresh_count, 1)
        token.invalidate_recordset()
        self.assertEqual(token.access_token, 'access-2')
        self.assertTrue(token.expires_at > fields.Datetime.now())

    def test_load_company_files_and_test_connection(self):
        with self.fake.patched():
            self.backend.action_load_company_files()
            result = self.backend.action_test_connection()
        self.assertEqual(result['tag'], 'display_notification')
        self.assertEqual(len(self.backend.company_file_ids), 1)

    # ============================================================ master data
    def test_master_data_import_and_auto_mapping(self):
        self.master()
        accounts = self.backend.myob_account_ids
        self.assertEqual(len(accounts), 4)
        self.assertEqual(self.backend.default_income_account_id.display_code, '4-1000')
        self.assertEqual(self.backend.default_expense_account_id.display_code, '6-1000')
        self.assertEqual(self.backend.deposit_account_id.display_code, '1-1110')
        gst = self.backend.myob_tax_code_ids.filtered(lambda c: c.code == 'GST')
        self.assertEqual(gst.odoo_sale_tax_id, self.tax_sale_a)
        self.assertEqual(self.backend.default_sale_tax_code_id, gst)
        self.assertEqual(self.backend.no_tax_code_id.code, 'N-T')
        # running again updates instead of duplicating
        self.master()
        self.assertEqual(len(self.backend.myob_account_ids), 4)

    # =============================================================== contacts
    def test_import_customers_create_update_skip(self):
        self.master()
        rec = self.fake.add('Contact/Customer', {
            'CompanyName': 'Kangaroo Traders', 'IsIndividual': False, 'IsActive': True, 'DisplayID': 'CUS001',
            'Addresses': [{'Location': 1, 'Street': '1 George St\nLevel 2', 'City': 'Sydney', 'State': 'NSW',
                           'PostCode': '2000', 'Country': 'Australia', 'Phone1': '02 9000 0000',
                           'Email': 'accounts@kangaroo.example'}]})
        self.fake.add('Contact/Customer', {'FirstName': 'Jane', 'LastName': 'Citizen', 'IsIndividual': True})
        log = self.sync('import_customer')
        self.assertEqual(log.created_count, 2, log.line_ids.mapped('message'))
        partner = self.env['res.partner'].search([('ref', '=', 'CUS001')])
        self.assertEqual(partner.name, 'Kangaroo Traders')
        self.assertEqual(partner.city, 'Sydney')
        self.assertEqual(partner.street2, 'Level 2')
        self.assertEqual(partner.country_id.code, 'AU')
        self.assertEqual(partner.state_id.code, 'NSW')
        self.assertTrue(partner.customer_rank)
        self.assertTrue(partner.myob_synced)
        self.assertTrue(self.env['res.partner'].search([('name', '=', 'Jane Citizen')]))
        # unchanged -> skipped
        self.backend.last_import_customer = False
        log = self.sync('import_customer')
        self.assertEqual(log.skipped_count, 2)
        # changed in MYOB -> updated, no duplicate
        stored = self.fake.store['Contact/Customer'][rec['UID']]
        stored.update(CompanyName='Kangaroo Traders Pty Ltd', RowVersion='9999', LastModified='2099-01-01T00:00:00')
        log = self.sync('import_customer')
        self.assertEqual(log.updated_count, 1)
        self.assertEqual(partner.name, 'Kangaroo Traders Pty Ltd')
        self.assertEqual(self.env['res.partner'].search_count([('ref', '=', 'CUS001')]), 1)

    def test_import_matches_existing_partner_by_email(self):
        self.master()
        existing = self.env['res.partner'].create({'name': 'Wombat Co', 'email': 'hi@wombat.example'})
        self.fake.add('Contact/Supplier', {'CompanyName': 'Wombat Company', 'Addresses': [
            {'Location': 1, 'Email': 'hi@wombat.example'}]})
        self.sync('import_supplier')
        self.assertEqual(existing.name, 'Wombat Company')
        self.assertTrue(existing.supplier_rank)
        self.assertTrue(self.mapping('supplier', existing))

    def test_export_customer_create_then_update(self):
        self.master()
        self.partner_a.write({'email': 'a@example.com', 'city': 'Melbourne', 'is_company': True})
        log = self.sync('export_customer')
        self.assertEqual(log.error_count, 0, log.line_ids.mapped('message'))
        records = self.fake.records('Contact/Customer')
        self.assertEqual(len(records), 1)
        sent = records[0]
        self.assertEqual(sent['CompanyName'], self.partner_a.name)
        self.assertEqual(sent['SellingDetails']['TaxCode']['UID'], self.gst['UID'])
        self.assertEqual(sent['Addresses'][0]['City'], 'Melbourne')
        mapping = self.mapping('customer', self.partner_a)
        self.assertEqual(mapping.myob_uid, sent['UID'])
        self.assertEqual(mapping.row_version, sent['RowVersion'])
        # nothing changed -> nothing exported
        log = self.sync('export_customer')
        self.assertEqual(log.created_count + log.updated_count, 0)
        # change in Odoo -> PUT with the right RowVersion
        self.partner_a.write({'city': 'Perth'})
        mapping.last_sync = fields.Datetime.now() - timedelta(minutes=5)
        self.partner_a.flush_recordset()
        self.env.cr.execute("UPDATE res_partner SET write_date = now() at time zone 'UTC' WHERE id = %s",
                            [self.partner_a.id])
        self.partner_a.invalidate_recordset(['write_date'])
        log = self.sync('export_customer')
        self.assertEqual(log.updated_count, 1, log.line_ids.mapped('message'))
        self.assertEqual(len(self.fake.records('Contact/Customer')), 1)
        updated = self.fake.records('Contact/Customer')[0]
        self.assertEqual(updated['Addresses'][0]['City'], 'Perth')
        self.assertTrue(any(r['method'] == 'PUT' for r in self.fake.requests))

    def test_export_contact_links_existing_myob_record(self):
        self.master()
        self.partner_a.is_company = True
        existing = self.fake.add('Contact/Customer', {
            'CompanyName': self.partner_a.name, 'SellingDetails': {'TaxCode': {'UID': self.gst['UID']}}})
        self.sync('export_customer')
        self.assertEqual(len(self.fake.records('Contact/Customer')), 1)
        self.assertEqual(self.mapping('customer', self.partner_a).myob_uid, existing['UID'])

    def test_export_individual_and_supplier(self):
        self.master()
        person = self.env['res.partner'].create({'name': 'Bruce Wayne', 'supplier_rank': 1})
        self.sync('export_supplier')
        rec = next(r for r in self.fake.records('Contact/Supplier') if r.get('LastName') == 'Wayne')
        self.assertTrue(rec['IsIndividual'])
        self.assertEqual(rec['FirstName'], 'Bruce')
        self.assertIn('BuyingDetails', rec)
        self.assertTrue(self.mapping('supplier', person))

    # ================================================================== items
    def test_export_and_import_items(self):
        self.master()
        self.product_a.default_code = 'WIDGET-1'
        log = self.sync('export_item')
        self.assertEqual(log.error_count, 0, log.line_ids.mapped('message'))
        item = next(i for i in self.fake.records('Inventory/Item') if i['Number'] == 'WIDGET-1')
        self.assertEqual(item['IncomeAccount']['UID'], self.backend.default_income_account_id.myob_uid)
        self.assertFalse(item['IsInventoried'])
        self.assertEqual(item['SellingDetails']['BaseSellingPrice'], self.product_a.lst_price)
        # import a new MYOB item
        self.fake.add('Inventory/Item', {
            'Number': 'MYOB-77', 'Name': 'Imported Gadget', 'IsSold': True, 'IsBought': False, 'IsActive': True,
            'SellingDetails': {'BaseSellingPrice': 42.5, 'TaxCode': {'UID': self.gst['UID']}},
            'IncomeAccount': {'UID': self.backend.default_income_account_id.myob_uid}})
        self.sync('import_item')
        product = self.env['product.product'].search([('default_code', '=', 'MYOB-77')])
        self.assertEqual(product.name, 'Imported Gadget')
        self.assertEqual(product.list_price, 42.5)
        self.assertEqual(product.taxes_id, self.tax_sale_a)
        # exported product is not duplicated on import
        self.assertEqual(self.env['product.product'].search_count([('default_code', '=', 'WIDGET-1')]), 1)

    # ============================================================== documents
    def test_export_invoice_item_layout(self):
        self.master()
        invoice = self.make_invoice()
        log = self.sync('export_invoice')
        self.assertEqual(log.error_count, 0, log.line_ids.mapped('message'))
        self.assertEqual(log.created_count, 1)
        sent = self.fake.records('Sale/Invoice/Item')[0]
        self.assertEqual(sent['Customer']['UID'], self.mapping('customer', self.partner_a).myob_uid)
        line = sent['Lines'][0]
        self.assertEqual(line['ShipQuantity'], 2.0)
        self.assertEqual(line['UnitPrice'], 100.0)
        self.assertEqual(line['Total'], 200.0)
        self.assertEqual(line['TaxCode']['UID'], self.gst['UID'])
        self.assertEqual(line['Item']['UID'], self.mapping('item', self.product_a).myob_uid)
        self.assertEqual(sent['Number'], self.backend._compact_number(invoice.name))
        self.assertLessEqual(len(sent['Number']), 13)
        self.assertEqual(sent['CustomerPurchaseOrderNumber'], 'PO-778')
        mapping = self.mapping('invoice', invoice)
        self.assertEqual(mapping.myob_layout, 'Item')
        self.assertTrue(invoice.myob_synced)
        # second run does not resend
        log = self.sync('export_invoice')
        self.assertEqual(len(self.fake.records('Sale/Invoice/Item')), 1)

    def test_export_invoice_service_layout_and_refund(self):
        self.master()
        invoice = self.make_invoice(product=False, qty=1, price=300)
        refund = self.make_invoice(move_type='out_refund', product=False, qty=1, price=50)
        log = self.sync('export_invoice')
        self.assertEqual(log.error_count, 0, log.line_ids.mapped('message'))
        records = self.fake.records('Sale/Invoice/Service')
        self.assertEqual(len(records), 2)
        totals = sorted(r['Lines'][0]['Total'] for r in records)
        self.assertEqual(totals, [-50.0, 300.0])
        self.assertIn('Account', records[0]['Lines'][0])
        self.assertTrue(self.mapping('invoice', refund))
        self.assertEqual(self.mapping('invoice', invoice).myob_layout, 'Service')

    def test_export_invoice_linked_when_number_exists(self):
        self.master()
        invoice = self.make_invoice()
        self.fake.add('Sale/Invoice/Item', {'Number': self.backend._compact_number(invoice.name),
                                            'Customer': {'UID': 'x'}, 'Lines': [{}]})
        self.sync('export_invoice')
        self.assertEqual(len(self.fake.records('Sale/Invoice/Item')), 1)
        self.assertTrue(self.mapping('invoice', invoice))

    def test_export_bill(self):
        self.master()
        bill = self.make_invoice(move_type='in_invoice')
        log = self.sync('export_bill')
        self.assertEqual(log.error_count, 0, log.line_ids.mapped('message'))
        sent = self.fake.records('Purchase/Bill/Item')[0]
        self.assertEqual(sent['SupplierInvoiceNumber'], 'PO-778')
        self.assertEqual(sent['Lines'][0]['BillQuantity'], 2.0)
        self.assertTrue(self.mapping('bill', bill))
        self.assertTrue(self.mapping('supplier', self.partner_b))

    def test_draft_and_foreign_currency_not_exported(self):
        self.master()
        draft = self.make_invoice(post=False)
        with self.fake.patched():
            client = self.backend._get_client()
            with self.assertRaises(UserError):
                self.backend._export_move(client, draft)
        other = self.env['res.currency'].with_context(active_test=False).search(
            [('id', '!=', self.company.currency_id.id), ('name', 'in', ('EUR', 'USD', 'GBP'))], limit=1)
        other.active = True
        self.env['res.currency.rate'].create({'currency_id': other.id, 'rate': 1.5,
                                              'company_id': self.company.id, 'name': '2020-01-01'})
        foreign = self.env['account.move'].create({
            'move_type': 'out_invoice', 'partner_id': self.partner_a.id, 'invoice_date': fields.Date.today(),
            'currency_id': other.id,
            'invoice_line_ids': [Command.create({'name': 'x', 'quantity': 1, 'price_unit': 10})]})
        foreign.action_post()
        log = self.sync('export_invoice')
        self.assertEqual(log.error_count, 1)
        self.assertIn('foreign currency', log.line_ids.filtered(lambda l: l.level == 'error').message)

    def test_import_invoice_item_layout(self):
        self.master()
        customer = self.fake.add('Contact/Customer', {'CompanyName': 'Koala Retail'})
        item = self.fake.add('Inventory/Item', {'Number': 'K-1', 'Name': 'Koala Plush', 'IsSold': True,
                                                'SellingDetails': {'BaseSellingPrice': 20}})
        self.fake.add('Sale/Invoice/Item', {
            'Number': '00000123', 'Date': '2026-11-20T00:00:00', 'Customer': {'UID': customer['UID']},
            'IsTaxInclusive': False, 'TotalAmount': 69.0, 'Terms': {'DueDate': '2026-12-20T00:00:00'},
            'Lines': [
                {'Type': 'Header', 'Description': 'Toys'},
                {'Type': 'Transaction', 'Description': 'Koala Plush', 'ShipQuantity': 3, 'UnitPrice': 20.0,
                 'Total': 60.0, 'Item': {'UID': item['UID']}, 'TaxCode': {'UID': self.gst['UID']}}]})
        log = self.sync('import_invoice')
        self.assertEqual(log.error_count, 0, log.line_ids.mapped('message'))
        move = self.env['account.move'].search([('ref', '=', '00000123')])
        self.assertEqual(move.state, 'posted')
        self.assertEqual(move.move_type, 'out_invoice')
        self.assertEqual(move.partner_id.name, 'Koala Retail')
        self.assertEqual(move.amount_untaxed, 60.0)
        self.assertAlmostEqual(move.amount_tax, 60.0 * self.sale_rate / 100, 2)
        self.assertEqual(str(move.invoice_date_due), '2026-12-20')
        product_line = move.invoice_line_ids.filtered(lambda l: l.display_type == 'product')
        self.assertEqual(product_line.product_id.default_code, 'K-1')
        self.assertEqual(product_line.quantity, 3)
        self.assertTrue(move.invoice_line_ids.filtered(lambda l: l.display_type == 'line_section'))
        # re-import never duplicates
        self.backend.last_import_invoice = False
        self.sync('import_invoice')
        self.assertEqual(self.env['account.move'].search_count([('ref', '=', '00000123')]), 1)

    def test_import_service_bill_tax_inclusive(self):
        self.master()
        self.backend.auto_post_imported = False
        supplier = self.fake.add('Contact/Supplier', {'CompanyName': 'Power Co'})
        rate = self.purchase_rate
        code = next(c for c in self.fake.records('GeneralLedger/TaxCode') if c['Rate'] == rate)
        gross = 100.0 + rate
        self.fake.add('Purchase/Bill/Service', {
            'Number': '00000044', 'SupplierInvoiceNumber': 'PWR-9', 'Date': '2026-11-25T00:00:00',
            'Supplier': {'UID': supplier['UID']}, 'IsTaxInclusive': True, 'TotalAmount': gross,
            'Lines': [{'Type': 'Transaction', 'Description': 'Electricity', 'Total': gross,
                       'Account': {'UID': self.backend.default_expense_account_id.myob_uid},
                       'TaxCode': {'UID': code['UID']}}]})
        log = self.sync('import_bill')
        self.assertEqual(log.error_count, 0, log.line_ids.mapped('message'))
        bill = self.env['account.move'].search([('ref', '=', 'PWR-9')])
        self.assertEqual(bill.move_type, 'in_invoice')
        self.assertEqual(bill.state, 'draft')
        self.assertAlmostEqual(bill.amount_total, gross, 2)
        self.assertAlmostEqual(bill.amount_untaxed, 100.0, 2)

    # =============================================================== payments
    def test_export_customer_payment(self):
        self.master()
        invoice = self.make_invoice()
        self.sync('export_invoice')
        self.env['account.payment.register'].with_context(
            active_model='account.move', active_ids=invoice.ids).create({
                'amount': 100.0, 'payment_date': fields.Date.today()})._create_payments()
        log = self.sync('export_payment')
        self.assertEqual(log.error_count, 0, log.line_ids.mapped('message'))
        payment = self.fake.records('Sale/CustomerPayment')[0]
        self.assertEqual(payment['AmountReceived'], 100.0)
        self.assertEqual(payment['Invoices'][0]['UID'], self.mapping('invoice', invoice).myob_uid)
        self.assertEqual(payment['Account']['UID'], self.backend.deposit_account_id.myob_uid)
        self.assertEqual(payment['DepositTo'], 'Account')

    def test_export_supplier_payment_exports_bill_first(self):
        self.master()
        bill = self.make_invoice(move_type='in_invoice')
        self.env['account.payment.register'].with_context(
            active_model='account.move', active_ids=bill.ids).create({
                'payment_date': fields.Date.today()})._create_payments()
        pay = self.env['account.payment'].search([('partner_id', '=', self.partner_b.id)])
        log = self.sync('export_payment')
        self.assertEqual(log.error_count, 0, log.line_ids.mapped('message'))
        payment = self.fake.records('Purchase/SupplierPayment')[0]
        self.assertEqual(payment['Lines'][0]['Purchase']['UID'], self.mapping('bill', bill).myob_uid)
        self.assertAlmostEqual(payment['AmountPaid'], pay.amount, 2)
        self.assertEqual(payment['PayFrom'], 'Account')

    def test_import_customer_payment(self):
        self.master()
        customer = self.fake.add('Contact/Customer', {'CompanyName': 'Emu Imports'})
        inv = self.fake.add('Sale/Invoice/Service', {
            'Number': '00000555', 'Date': '2026-11-01T00:00:00', 'Customer': {'UID': customer['UID']},
            'TotalAmount': 115.0, 'Lines': [{'Type': 'Transaction', 'Description': 'Service', 'Total': 100.0,
                                             'TaxCode': {'UID': self.gst['UID']}}]})
        self.sync('import_invoice')
        move = self.env['account.move'].search([('ref', '=', '00000555')])
        self.fake.add('Sale/CustomerPayment', {
            'Date': '2026-11-10T00:00:00', 'Customer': {'UID': customer['UID']}, 'AmountReceived': move.amount_total,
            'Invoices': [{'UID': inv['UID'], 'AmountApplied': move.amount_total, 'Type': 'Invoice'}]})
        log = self.sync('import_payment')
        self.assertEqual(log.error_count, 0, log.line_ids.mapped('message'))
        self.assertIn(move.payment_state, ('paid', 'in_payment'))
        log = self.sync('import_payment')  # idempotent
        self.assertEqual(log.created_count, 0)

    # ======================================================= errors & plumbing
    def test_missing_configuration_is_logged_and_sync_continues(self):
        # no master data imported -> no tax codes -> contact export fails
        self.fake.add('Contact/Customer', {'CompanyName': 'Still Imported'})
        log = self.sync('export_customer', 'import_customer')
        self.assertEqual(log.state, 'warning')
        self.assertTrue(log.error_count >= 1)
        self.assertIn('tax code', ' '.join(filter(None, log.line_ids.mapped('message'))).lower())
        self.assertTrue(self.env['res.partner'].search([('name', '=', 'Still Imported')]))

    def test_myob_validation_error_is_logged_with_payload(self):
        self.master()
        self.fake.fail_next = [(400, {'Errors': [{'Name': 'Invalid', 'Message': 'ABN is invalid'}]})]
        log = self.sync('export_customer')
        error = log.line_ids.filtered(lambda l: l.level == 'error')[:1]
        self.assertIn('ABN is invalid', error.message)
        self.assertTrue(error.payload)

    def test_missing_company_file_fails_cleanly(self):
        backend = self.backend.copy({'name': 'No file'})
        log = backend._run_sync(operations=['master'])
        self.assertEqual(log.state, 'failed')

    def test_not_authorised_backend(self):
        backend = self.env['myob.backend'].create({'name': 'No token', 'company_id': self.company.id})
        with self.assertRaises(UserError):
            backend._get_client()

    def test_cron_runs_enabled_backends(self):
        self.backend.auto_sync = True
        self.backend.write({f: False for f in (
            'import_customers', 'import_suppliers', 'import_items', 'export_items', 'export_invoices',
            'export_bills', 'export_payments')})
        with self.fake.patched():
            self.env['myob.backend']._cron_sync()
        log = self.env['myob.sync.log'].search([('backend_id', '=', self.backend.id)], limit=1)
        self.assertEqual(log.trigger, 'cron')
        self.assertIn(log.state, ('done', 'warning'))

    def test_wizard(self):
        wizard = self.env['myob.sync.wizard'].create({'backend_id': self.backend.id})
        wizard._onchange_backend_id()
        self.assertTrue(wizard.export_invoice)
        wizard.write({f: False for f in wizard._FLAGS})
        wizard.write({'master': True, 'full_resync': True})
        with self.fake.patched():
            action = wizard.action_run()
        log = self.env['myob.sync.log'].browse(action['res_id'])
        self.assertEqual(log.state, 'done', log.summary)
        self.assertEqual(len(self.backend.myob_account_ids), 4)

    def test_send_buttons(self):
        self.master()
        invoice = self.make_invoice()
        with self.fake.patched():
            invoice.action_myob_send()
            self.product_a.product_tmpl_id.action_myob_send()
        self.assertTrue(invoice.myob_synced)
        self.assertTrue(self.partner_a.myob_synced)
        self.assertTrue(self.product_a.product_tmpl_id.myob_synced)
        self.assertIn(invoice, self.env['account.move'].search([('myob_synced', '=', True)]))
        self.assertNotIn(invoice, self.env['account.move'].search([('myob_synced', '=', False)]))
        self.assertEqual(self.backend.invoice_count, 1)

    def test_send_button_raises_on_failure(self):
        self.master()
        self.fake.fail_next = [(500, {'Errors': [{'Message': 'Server exploded'}]})] * 5
        with self.fake.patched(), patch('time.sleep'):
            with self.assertRaises(UserError):
                self.partner_a.action_myob_send()

    def test_odoo_newer_wins_over_older_myob_change(self):
        self.master()
        self.partner_a.is_company = True
        self.sync('export_customer')
        mapping = self.mapping('customer', self.partner_a)
        uid = mapping.myob_uid
        mapping.last_sync = fields.Datetime.now() - timedelta(hours=2)
        stored = self.fake.store['Contact/Customer'][uid]
        stored.update(CompanyName='Old MYOB Name', RowVersion='5555', LastModified='2000-01-01T00:00:00')
        self.partner_a.flush_recordset()
        self.env.cr.execute("UPDATE res_partner SET write_date = now() at time zone 'UTC' WHERE id = %s",
                            [self.partner_a.id])
        self.partner_a.invalidate_recordset(['write_date'])
        name = self.partner_a.name
        self.backend.last_import_customer = False
        log = self.sync('import_customer')
        self.assertEqual(self.partner_a.name, name)
        self.assertEqual(log.skipped_count, 1)

    def test_log_cleanup(self):
        log = self.env['myob.sync.log'].create({'backend_id': self.backend.id,
                                                'date_start': fields.Datetime.now() - timedelta(days=90)})
        self.env['myob.sync.log']._cron_cleanup()
        self.assertFalse(log.exists())
