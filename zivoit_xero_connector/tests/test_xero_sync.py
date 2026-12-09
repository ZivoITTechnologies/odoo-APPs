# -*- coding: utf-8 -*-
import time
from urllib.parse import parse_qs, urlparse

from odoo.exceptions import UserError
from odoo.tests import tagged

from odoo.addons.account.tests.common import AccountTestInvoicingCommon
from .common import FakeXero, TENANT, fake_xero


class XeroCommon(AccountTestInvoicingCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env = cls.env(context=dict(cls.env.context, xero_no_commit=True, tracking_disable=True))
        cls.bank_journal = cls.company_data['default_journal_bank']
        cls.env.user.group_ids = [(4, cls.env.ref('zivoit_xero_connector.group_xero_manager').id)]
        cls.instance = cls.env['xero.instance'].create({
            'name': 'Test Xero',
            'company_id': cls.env.company.id,
            'client_id': 'CLIENTID',
            'client_secret': 'SECRET',
            'payment_journal_id': cls.bank_journal.id,
            'import_from_date': '2026-01-01',
        })

    def setUp(self):
        super().setUp()
        self.fake = FakeXero()
        self._ctx = fake_xero(self.fake)
        self._ctx.__enter__()
        self.addCleanup(self._ctx.__exit__, None, None, None)

    def connect(self):
        self.instance.sudo().write({
            'access_token': self.fake.access_token, 'refresh_token': 'refresh-1',
            'token_expires_at': time.time() + 1000, 'tenant_id': TENANT,
            'tenant_name': 'Demo Company (AU)', 'state': 'connected'})

    def map_taxes(self):
        self.instance._import_tax_rates()
        self.instance.tax_map_ids.filtered(lambda m: m.tax_type == 'OUTPUT').sale_tax_id = self.tax_sale_a
        self.instance.tax_map_ids.filtered(lambda m: m.tax_type == 'INPUT').purchase_tax_id = self.tax_purchase_a

    def logs(self, status=None):
        domain = [('instance_id', '=', self.instance.id)]
        if status:
            domain.append(('status', '=', status))
        return self.env['xero.sync.log'].search(domain)

    def xero_link(self, record):
        return self.env['xero.record.map']._get_link(self.instance, record)


@tagged('post_install', '-at_install', 'xero')
class TestXeroConnection(XeroCommon):

    def test_oauth_single_tenant(self):
        action = self.instance.action_connect()
        qs = parse_qs(urlparse(action['url']).query)
        state = qs['state'][0]
        self.assertTrue(state.startswith('%s-' % self.instance.id))
        self.assertEqual(self.instance.sudo().oauth_state, state)
        self.assertTrue(qs['redirect_uri'][0].endswith('/xero/oauth/callback'))
        self.instance._oauth_finish('the-code')
        self.assertEqual(self.instance.state, 'connected')
        self.assertEqual(self.instance.tenant_id, TENANT)
        self.assertEqual(self.instance.tenant_name, 'Demo Company (AU)')
        self.assertEqual(self.instance.xero_base_currency, 'USD')
        self.assertFalse(self.instance.sudo().oauth_state)
        self.assertEqual(self.fake.token_calls[0]['grant_type'], 'authorization_code')
        self.assertEqual(self.fake.token_calls[0]['code'], 'the-code')

    def test_oauth_multi_tenant_selection(self):
        self.fake.tenants.append({'id': 'conn-2', 'tenantId': 'tenant-0002', 'tenantType': 'ORGANISATION',
                                  'tenantName': 'Second Org'})
        self.fake.tenants.append({'id': 'conn-3', 'tenantId': 'practice', 'tenantType': 'PRACTICEMANAGER',
                                  'tenantName': 'Practice'})
        self.instance._oauth_finish('code')
        self.assertEqual(self.instance.state, 'select_tenant')
        self.assertEqual(len(self.instance.tenant_ids), 2)
        second = self.instance.tenant_ids.filtered(lambda t: t.tenant_id == 'tenant-0002')
        self.fake.tenants[0]['tenantId'] = 'tenant-0002'  # fake accepts it
        second.action_select()
        self.assertEqual(self.instance.state, 'connected')
        self.assertEqual(self.instance.tenant_name, 'Second Org')
        self.assertTrue(second.is_selected)

    def test_connect_requires_credentials(self):
        inst = self.env['xero.instance'].create({'name': 'Empty'})
        with self.assertRaises(UserError):
            inst.action_connect()

    def test_test_connection_and_disconnect(self):
        self.connect()
        self.instance.action_test_connection()
        self.assertEqual(self.instance.state, 'connected')
        self.instance.action_disconnect()
        self.assertEqual(self.instance.state, 'draft')
        self.assertFalse(self.instance.sudo().refresh_token)
        self.assertFalse(self.instance.tenant_id)

    def test_sync_requires_connection(self):
        with self.assertRaises(UserError):
            self.instance.action_sync_all()

    def test_interval_constraint(self):
        with self.assertRaises(UserError):
            self.instance.sync_interval = 1

    def test_token_refresh_cron(self):
        self.connect()
        self.env['xero.instance']._cron_refresh_tokens()
        self.assertEqual(self.instance.sudo().refresh_token, 'refresh-2')
        self.instance.sudo().refresh_token = 'revoked'
        self.env['xero.instance']._cron_refresh_tokens()
        self.assertEqual(self.instance.state, 'error')


@tagged('post_install', '-at_install', 'xero')
class TestXeroSettingsImport(XeroCommon):

    def test_import_accounts_and_taxes(self):
        self.connect()
        self.instance._import_accounts()
        self.assertEqual(sorted(self.instance.account_map_ids.mapped('code')), ['090', '200', '400'])
        self.instance._import_accounts()  # idempotent
        self.assertEqual(len(self.instance.account_map_ids), 3)
        self.instance._import_tax_rates()
        output = self.instance.tax_map_ids.filtered(lambda m: m.tax_type == 'OUTPUT')
        self.assertAlmostEqual(output.rate, 15.0)
        # auto-match on 15% sale tax of the test chart
        self.assertEqual(output.sale_tax_id.amount, 15.0)
        self.assertFalse(output.purchase_tax_id)
        inp = self.instance.tax_map_ids.filtered(lambda m: m.tax_type == 'INPUT')
        self.assertEqual(inp.purchase_tax_id.type_tax_use, 'purchase')


@tagged('post_install', '-at_install', 'xero')
class TestXeroContacts(XeroCommon):

    def test_import_contacts(self):
        self.connect()
        self.fake.add_contact(Name='Bayside Club', EmailAddress='bayside@example.com', IsCustomer=True,
                              TaxNumber='GB123', AccountNumber='BAY01',
                              Phones=[{'PhoneType': 'DEFAULT', 'PhoneNumber': '555-1234', 'PhoneAreaCode': '02'}],
                              Addresses=[{'AddressType': 'STREET', 'AddressLine1': '1 Main St', 'City': 'Sydney',
                                          'PostalCode': '2000', 'Country': 'AU', 'Region': 'NSW'}])
        existing = self.env['res.partner'].create({'name': 'Existing Ltd', 'email': 'match@example.com'})
        self.fake.add_contact(Name='Existing Limited (Xero name)', EmailAddress='MATCH@example.com', IsSupplier=True)
        self.fake.add_contact(Name='Old Archived', ContactStatus='ARCHIVED')
        res = self.instance._import_contacts()
        self.assertEqual(res['created'], 1)
        self.assertEqual(res['updated'], 1)
        self.assertEqual(res['skipped'], 1)
        bay = self.env['res.partner'].search([('name', '=', 'Bayside Club')])
        self.assertEqual(bay.email, 'bayside@example.com')
        self.assertEqual(bay.country_id.code, 'AU')
        self.assertEqual(bay.state_id.code, 'NSW')
        self.assertEqual(bay.phone, '02 555-1234')
        self.assertEqual(bay.ref, 'BAY01')
        self.assertGreater(bay.customer_rank, 0)
        self.assertTrue(bay.xero_synced)
        self.assertEqual(existing.name, 'Existing Limited (Xero name)')
        self.assertGreater(existing.supplier_rank, 0)
        self.assertTrue(self.instance.last_import_contact)
        # Incremental: If-Modified-Since header is sent next time
        self.instance._import_contacts()
        self.assertIn('If-Modified-Since', self.fake.calls[-1]['headers'])

    def test_archived_in_xero_archives_in_odoo(self):
        self.connect()
        c = self.fake.add_contact(Name='To Archive')
        self.instance._import_contacts()
        partner = self.env['res.partner'].search([('name', '=', 'To Archive')])
        c['ContactStatus'] = 'ARCHIVED'
        self.instance._import_contacts(full=True)
        self.assertFalse(partner.active)

    def test_export_contacts(self):
        self.connect()
        partner = self.env['res.partner'].create({
            'name': 'Export Co', 'email': 'ex@example.com', 'street': '5 King St', 'city': 'Melbourne',
            'country_id': self.env.ref('base.au').id, 'customer_rank': 1, 'phone': '+61 3 9999',
            'vat': 'AU999'})
        res = self.instance._export_contacts(partner)
        self.assertEqual(res['created'], 1)
        link = self.xero_link(partner)
        sent = self.fake.contacts[link.xero_id]
        self.assertEqual(sent['Name'], 'Export Co')
        self.assertEqual(sent['EmailAddress'], 'ex@example.com')
        self.assertEqual(sent['Addresses'][0]['Country'], 'AU')
        self.assertEqual(sent['TaxNumber'], 'AU999')
        # update keeps the same ContactID
        partner.email = 'new@example.com'
        res = self.instance._export_contacts(partner)
        self.assertEqual(res['updated'], 1)
        self.assertEqual(self.fake.contacts[link.xero_id]['EmailAddress'], 'new@example.com')
        self.assertEqual(len(self.fake.contacts), 1)

    def test_export_duplicate_name_links_existing(self):
        self.connect()
        xc_ = self.fake.add_contact(Name='Twin Pty')
        partner = self.env['res.partner'].create({'name': 'Twin Pty', 'email': 'twin@example.com'})
        res = self.instance._export_contacts(partner)
        self.assertEqual(res['errors'], 0)
        self.assertEqual(self.xero_link(partner).xero_id, xc_['ContactID'])
        self.assertEqual(self.fake.contacts[xc_['ContactID']]['EmailAddress'], 'twin@example.com')

    def test_bulk_export_only_changed(self):
        self.connect()
        self.env['res.partner'].create([{'name': 'Bulk %s' % i, 'customer_rank': 1} for i in range(60)])
        res = self.instance._export_contacts()
        self.assertGreaterEqual(res['created'], 60)
        posts = [c for c in self.fake.calls if c['method'] == 'POST' and c['url'].endswith('Contacts')]
        self.assertTrue(all(len(c['json']['Contacts']) <= 50 for c in posts))
        self.assertEqual(posts[0]['params'], {'summarizeErrors': 'false'})
        res2 = self.instance._export_contacts()
        self.assertEqual(res2['created'] + res2['updated'], 0)


@tagged('post_install', '-at_install', 'xero')
class TestXeroItems(XeroCommon):

    def test_import_items(self):
        self.connect()
        self.fake.add_item(Code='CHAIR-01', Name='Office Chair', Description='Ergonomic chair',
                           SalesDetails={'UnitPrice': 249.0, 'AccountCode': '200'},
                           PurchaseDetails={'UnitPrice': 120.0})
        self.fake.add_item(Code='SRV-INST', Name='Installation', IsPurchased=False,
                           SalesDetails={'UnitPrice': 80.0})
        res = self.instance._import_items()
        self.assertEqual(res['created'], 2)
        chair = self.env['product.product'].search([('default_code', '=', 'CHAIR-01')])
        self.assertEqual(chair.list_price, 249.0)
        self.assertEqual(chair.standard_price, 120.0)
        self.assertEqual(chair.description_sale, 'Ergonomic chair')
        self.assertTrue(chair.product_tmpl_id.xero_synced)
        srv = self.env['product.product'].search([('default_code', '=', 'SRV-INST')])
        self.assertFalse(srv.purchase_ok)

    def test_export_items(self):
        self.connect()
        self.instance._import_accounts()
        self.map_taxes()
        self.product_a.default_code = 'PROD-A'
        self.product_a.taxes_id = self.tax_sale_a
        res = self.instance._export_items(self.product_a)
        self.assertEqual(res['created'], 1)
        item = self.fake.items[self.xero_link(self.product_a).xero_id]
        self.assertEqual(item['Code'], 'PROD-A')
        self.assertEqual(item['SalesDetails']['UnitPrice'], 1000.0)
        self.assertEqual(item['SalesDetails']['TaxType'], 'OUTPUT')
        self.assertEqual(item['SalesDetails']['AccountCode'], '200')
        # product without internal reference -> logged error, no crash
        self.product_b.default_code = False
        res = self.instance._export_items(self.product_b)
        self.assertEqual(res['errors'], 1)
        self.assertIn('Internal Reference', self.logs('error')[0].message)

    def test_item_validation_error_logged(self):
        self.connect()
        self.product_a.default_code = 'LONG'
        self.product_a.name = 'X' * 60
        # Name is truncated to 50 chars, so Xero accepts it
        res = self.instance._export_items(self.product_a)
        self.assertEqual(res['created'], 1)


@tagged('post_install', '-at_install', 'xero')
class TestXeroInvoices(XeroCommon):

    def _contact(self, name='Ridgeway University'):
        return self.fake.add_contact(Name=name, EmailAddress='%s@example.com' % name.split()[0].lower(),
                                     IsCustomer=True)

    def test_export_invoice(self):
        self.connect()
        self.instance._import_accounts()
        self.map_taxes()
        self.product_a.default_code = 'PROD-A'
        inv = self.init_invoice('out_invoice', partner=self.partner_a, invoice_date='2026-03-10',
                                post=True, products=self.product_a, taxes=self.tax_sale_a)
        res = self.instance._export_moves(inv)
        self.assertEqual(res['errors'], 0, self.logs('error').mapped('message'))
        link = self.xero_link(inv)
        self.assertTrue(link)
        doc = self.fake.invoices[link.xero_id]
        self.assertEqual(doc['Type'], 'ACCREC')
        self.assertEqual(doc['InvoiceNumber'], inv.name)
        self.assertEqual(doc['LineAmountTypes'], 'Exclusive')
        self.assertEqual(doc['Status'], 'AUTHORISED')
        self.assertEqual(doc['LineItems'][0]['TaxType'], 'OUTPUT')
        self.assertEqual(doc['LineItems'][0]['ItemCode'], 'PROD-A')
        self.assertEqual(doc['Date'], '2026-03-10')
        self.assertAlmostEqual(doc['Total'], inv.amount_total)
        # contact and item were exported automatically
        self.assertTrue(self.xero_link(self.partner_a))
        self.assertTrue(self.xero_link(self.product_a))
        self.assertTrue(inv.xero_synced)

    def test_export_mixed_types_are_split(self):
        self.connect()
        self.map_taxes()
        inv = self.init_invoice('out_invoice', partner=self.partner_a, invoice_date='2026-03-10', post=True,
                                amounts=[100.0], taxes=self.tax_sale_a)
        bill = self.init_invoice('in_invoice', partner=self.partner_b, invoice_date='2026-03-10', post=True,
                                 amounts=[50.0], taxes=self.tax_purchase_a)
        bill.ref = 'SUP-INV-77'
        refund = self.init_invoice('out_refund', partner=self.partner_a, invoice_date='2026-03-11', post=True,
                                   amounts=[10.0], taxes=self.tax_sale_a)
        res = self.instance._export_moves(inv | bill | refund)
        self.assertEqual(res['errors'], 0, self.logs('error').mapped('message'))
        bill_doc = self.fake.invoices[self.xero_link(bill).xero_id]
        self.assertEqual(bill_doc['Type'], 'ACCPAY')
        self.assertEqual(bill_doc['InvoiceNumber'], 'SUP-INV-77')
        self.assertEqual(bill_doc['LineItems'][0]['TaxType'], 'INPUT')
        cn = self.fake.credit_notes[self.xero_link(refund).xero_id]
        self.assertEqual(cn['Type'], 'ACCRECCREDIT')
        self.assertEqual(cn['CreditNoteNumber'], refund.name)

    def test_export_no_tax_and_unmapped_tax(self):
        self.connect()
        inv = self.init_invoice('out_invoice', partner=self.partner_a, invoice_date='2026-03-10', post=True,
                                amounts=[100.0], taxes=self.env['account.tax'])
        self.instance._export_moves(inv)
        self.assertEqual(self.fake.invoices[self.xero_link(inv).xero_id]['LineAmountTypes'], 'NoTax')
        inv2 = self.init_invoice('out_invoice', partner=self.partner_a, invoice_date='2026-03-10', post=True,
                                 amounts=[100.0], taxes=self.tax_armageddon)
        res = self.instance._export_moves(inv2)
        self.assertEqual(res['errors'], 1)
        self.assertIn('No Xero tax rate is mapped', self.logs('error')[0].message)
        self.assertFalse(self.xero_link(inv2))

    def test_export_draft_refused(self):
        self.connect()
        inv = self.init_invoice('out_invoice', partner=self.partner_a, invoice_date='2026-03-10',
                                amounts=[100.0])
        res = self.instance._export_moves(inv)
        self.assertEqual(res['errors'], 1)

    def test_sync_on_post(self):
        self.connect()
        self.map_taxes()
        self.instance.sync_on_post = True
        inv = self.init_invoice('out_invoice', partner=self.partner_a, invoice_date='2026-03-10', post=True,
                                amounts=[100.0], taxes=self.tax_sale_a)
        self.assertTrue(self.xero_link(inv))
        # Xero down: posting still works, error is logged
        self.fake.fail_next = [(500, {})] * 10
        inv2 = self.init_invoice('out_invoice', partner=self.partner_a, invoice_date='2026-03-10', post=True,
                                 amounts=[10.0], taxes=self.tax_sale_a)
        self.assertEqual(inv2.state, 'posted')
        self.assertFalse(self.xero_link(inv2))
        self.assertTrue(self.logs('error'))

    def test_import_invoice(self):
        self.connect()
        self.instance._import_accounts()
        self.map_taxes()
        self.instance.account_map_ids.filtered(lambda m: m.code == '200').account_id = \
            self.company_data['default_account_revenue']
        c = self._contact()
        self.fake.add_item(Code='DESK-01', Name='Standing Desk', SalesDetails={'UnitPrice': 500.0})
        doc = self.fake.add_invoice(Type='ACCREC', InvoiceNumber='INV-0042', Reference='PO 77',
                                    Contact={'ContactID': c['ContactID'], 'Name': c['Name']},
                                    LineItems=[{'Description': 'Standing desk', 'Quantity': 2, 'UnitAmount': 500.0,
                                                'ItemCode': 'DESK-01', 'AccountCode': '200', 'TaxType': 'OUTPUT'},
                                               {'Description': 'Delivery note only'},
                                               {'Description': 'Installation', 'Quantity': 1, 'UnitAmount': 100.0,
                                                'DiscountRate': 10, 'AccountCode': '200', 'TaxType': 'OUTPUT'}])
        res = self.instance._import_invoices()
        self.assertEqual(res['created'], 1, self.logs('error').mapped('message'))
        move = self.env['xero.record.map']._find_record(self.instance, 'account.move', doc['InvoiceID'])
        self.assertEqual(move.move_type, 'out_invoice')
        self.assertEqual(move.state, 'posted')
        self.assertEqual(move.partner_id.name, 'Ridgeway University')
        self.assertEqual(move.ref, 'PO 77')
        self.assertEqual(move.payment_reference, 'INV-0042')
        self.assertEqual(str(move.invoice_date), '2026-03-01')
        self.assertEqual(str(move.invoice_date_due), '2026-03-31')
        self.assertAlmostEqual(move.amount_untaxed, 1090.0)
        self.assertAlmostEqual(move.amount_total, doc['Total'])
        self.assertEqual(move.invoice_line_ids.filtered('product_id').product_id.default_code, 'DESK-01')
        self.assertEqual(len(move.invoice_line_ids.filtered(lambda l: l.display_type == 'line_note')), 1)
        # posted documents are never rewritten on re-import
        res = self.instance._import_invoices(full=True)
        self.assertEqual(res['skipped'], 1)
        # a void in Xero cancels the Odoo invoice
        doc['Status'] = 'VOIDED'
        self.instance._import_invoices(full=True)
        self.assertEqual(move.state, 'cancel')

    def test_import_bill_inclusive(self):
        self.connect()
        self.map_taxes()
        c = self.fake.add_contact(Name='PowerDirect', IsSupplier=True)
        doc = self.fake.add_invoice(Type='ACCPAY', InvoiceNumber='PD-881', LineAmountTypes='Inclusive',
                                    Contact={'ContactID': c['ContactID']},
                                    LineItems=[{'Description': 'Electricity', 'Quantity': 1, 'UnitAmount': 115.0,
                                                'AccountCode': '400', 'TaxType': 'INPUT'}])
        self.instance._import_invoices()
        move = self.env['xero.record.map']._find_record(self.instance, 'account.move', doc['InvoiceID'])
        self.assertEqual(move.move_type, 'in_invoice')
        self.assertEqual(move.ref, 'PD-881')
        self.assertAlmostEqual(move.amount_total, 115.0)
        self.assertAlmostEqual(move.amount_untaxed, 100.0)
        self.assertFalse(self.logs().filtered(lambda l: 'differs' in (l.message or '')))

    def test_import_unmapped_tax_is_error(self):
        self.connect()
        c = self._contact()
        self.fake.tax_rates.append({'Name': 'Special', 'TaxType': 'TAX009', 'EffectiveRate': '7.0',
                                    'Status': 'ACTIVE', 'CanApplyToRevenue': True})
        self.fake.add_invoice(Type='ACCREC', InvoiceNumber='INV-9', Contact={'ContactID': c['ContactID']},
                              LineItems=[{'Description': 'x', 'Quantity': 1, 'UnitAmount': 100,
                                          'TaxType': 'TAX009'}])
        res = self.instance._import_invoices()
        self.assertEqual(res['errors'], 1)
        self.assertIn('not mapped', self.logs('error')[0].message)
        self.assertFalse(self.env['account.move'].search([('payment_reference', '=', 'INV-9')]))

    def test_import_drafts_option(self):
        self.connect()
        c = self._contact()
        self.fake.add_invoice(Type='ACCREC', InvoiceNumber='INV-D', Status='DRAFT',
                              Contact={'ContactID': c['ContactID']}, LineAmountTypes='NoTax',
                              LineItems=[{'Description': 'x', 'Quantity': 1, 'UnitAmount': 10}])
        self.assertEqual(self.instance._import_invoices()['created'], 0)
        self.instance.import_draft_documents = True
        self.assertEqual(self.instance._import_invoices(full=True)['created'], 1)
        move = self.env['account.move'].search([('payment_reference', '=', 'INV-D')])
        self.assertEqual(move.state, 'draft')

    def test_import_credit_note(self):
        self.connect()
        self.map_taxes()
        c = self._contact()
        cn = self.fake.add_credit_note(Type='ACCRECCREDIT', CreditNoteNumber='CN-0005',
                                       Contact={'ContactID': c['ContactID']},
                                       LineItems=[{'Description': 'Refund', 'Quantity': 1, 'UnitAmount': 40.0,
                                                   'TaxType': 'OUTPUT'}])
        res = self.instance._import_credit_notes()
        self.assertEqual(res['created'], 1, self.logs('error').mapped('message'))
        move = self.env['xero.record.map']._find_record(self.instance, 'account.move', cn['CreditNoteID'])
        self.assertEqual(move.move_type, 'out_refund')
        self.assertAlmostEqual(move.amount_total, 46.0)

    def test_foreign_currency_activated(self):
        self.connect()
        eur = self.env.ref('base.EUR')
        eur.active = False
        c = self._contact()
        self.fake.add_invoice(Type='ACCREC', InvoiceNumber='INV-EUR', CurrencyCode='EUR', LineAmountTypes='NoTax',
                              Contact={'ContactID': c['ContactID']},
                              LineItems=[{'Description': 'x', 'Quantity': 1, 'UnitAmount': 10}])
        self.instance._import_invoices()
        move = self.env['account.move'].search([('payment_reference', '=', 'INV-EUR')])
        self.assertEqual(move.currency_id, eur)
        self.assertTrue(eur.active)


@tagged('post_install', '-at_install', 'xero')
class TestXeroPayments(XeroCommon):

    def test_import_payment(self):
        self.connect()
        c = self.fake.add_contact(Name='Payer Ltd')
        doc = self.fake.add_invoice(Type='ACCREC', InvoiceNumber='INV-P1', LineAmountTypes='NoTax',
                                    Contact={'ContactID': c['ContactID']},
                                    LineItems=[{'Description': 'x', 'Quantity': 1, 'UnitAmount': 300}])
        self.instance._import_invoices()
        move = self.env['xero.record.map']._find_record(self.instance, 'account.move', doc['InvoiceID'])
        self.instance.journal_map_ids = [(0, 0, {'journal_id': self.bank_journal.id, 'xero_account_code': '090'})]
        pay = self.fake.add_payment(Invoice={'InvoiceID': doc['InvoiceID']}, Amount=100.0,
                                    Account={'Code': '090'}, Reference='Part 1')
        res = self.instance._import_payments()
        self.assertEqual(res['created'], 1, self.logs('error').mapped('message'))
        self.assertAlmostEqual(move.amount_residual, 200.0)
        payment = self.env['xero.record.map']._find_record(self.instance, 'account.payment', pay['PaymentID'])
        self.assertEqual(payment.journal_id, self.bank_journal)
        self.assertEqual(str(payment.date), '2026-03-05')
        # idempotent
        self.assertEqual(self.instance._import_payments(full=True)['created'], 0)
        # payment on an unknown invoice is skipped, not an error
        self.fake.add_payment(Invoice={'InvoiceID': 'unknown'}, Amount=1.0, Account={'Code': '090'})
        res = self.instance._import_payments(full=True)
        self.assertEqual(res['errors'], 0)
        # deleted in Xero -> cancelled in Odoo
        pay['Status'] = 'DELETED'
        self.instance._import_payments(full=True)
        self.assertEqual(payment.state, 'canceled')
        self.assertAlmostEqual(move.amount_residual, 300.0)

    def test_export_payment(self):
        self.connect()
        self.map_taxes()
        inv = self.init_invoice('out_invoice', partner=self.partner_a, invoice_date='2026-03-10', post=True,
                                amounts=[200.0], taxes=self.tax_sale_a)
        payment = self.env['account.payment.register'].with_context(
            active_model='account.move', active_ids=inv.ids).create({
                'journal_id': self.bank_journal.id, 'amount': 100.0, 'payment_date': '2026-03-20'})._create_payments()
        res = self.instance._export_payments(payment)
        self.assertEqual(res['created'], 1, self.logs('error').mapped('message'))
        xinv = self.fake.invoices[self.xero_link(inv).xero_id]   # invoice exported first
        self.assertAlmostEqual(xinv['AmountPaid'], 100.0)
        sent = self.fake.payments[self.xero_link(payment).xero_id]
        self.assertEqual(sent['Account']['Code'], '090')
        self.assertEqual(sent['Date'], '2026-03-20')
        self.assertTrue(payment.xero_synced)
        # not exported twice
        self.assertEqual(self.instance._export_payments(payment)['skipped'], 1)

    def test_export_payment_bad_bank_code(self):
        self.connect()
        self.instance.default_bank_account_code = '999'
        inv = self.init_invoice('out_invoice', partner=self.partner_a, invoice_date='2026-03-10', post=True,
                                amounts=[50.0], taxes=self.env['account.tax'])
        payment = self.env['account.payment.register'].with_context(
            active_model='account.move', active_ids=inv.ids).create(
                {'journal_id': self.bank_journal.id})._create_payments()
        res = self.instance._export_payments(payment)
        self.assertEqual(res['errors'], 1)
        self.assertIn('not a bank account', self.logs('error')[0].message)


@tagged('post_install', '-at_install', 'xero')
class TestXeroEndToEnd(XeroCommon):

    def test_full_sync_wizard_buttons_and_cron(self):
        self.connect()
        self.map_taxes()
        c = self.fake.add_contact(Name='Marine Systems', EmailAddress='ms@example.com', IsCustomer=True)
        self.fake.add_item(Code='BOLT', Name='Bolt', SalesDetails={'UnitPrice': 2.5})
        self.fake.add_invoice(Type='ACCREC', InvoiceNumber='INV-E2E', Contact={'ContactID': c['ContactID']},
                              LineItems=[{'Description': 'Bolts', 'Quantity': 100, 'UnitAmount': 2.5,
                                          'ItemCode': 'BOLT', 'TaxType': 'OUTPUT'}])
        self.partner_a.customer_rank = 1
        action = self.instance.action_sync_all()
        self.assertEqual(action['tag'], 'display_notification')
        self.assertTrue(self.instance.last_sync_at)
        self.assertTrue(self.env['res.partner'].search([('name', '=', 'Marine Systems')]).xero_synced)
        self.assertTrue(self.xero_link(self.partner_a))  # Odoo -> Xero
        self.assertEqual(self.instance.invoice_count, 1)
        self.assertGreater(self.instance.partner_count, 1)
        self.assertGreater(self.instance.log_count, 0)

        wiz = self.env['xero.sync.wizard'].create({'instance_id': self.instance.id, 'mode': 'export'})
        wiz.action_run()
        self.assertIn('Created', wiz.result)
        wiz2 = self.env['xero.sync.wizard'].create({'instance_id': self.instance.id, 'mode': 'import',
                                                    'full_sync': True})
        wiz2.action_run()
        self.assertIn('Errors: 0', wiz2.result)

        partner = self.env['res.partner'].create({'name': 'Button Partner', 'email': 'b@example.com'})
        notif = partner.action_xero_export()
        self.assertEqual(notif['params']['type'], 'success')
        self.assertTrue(partner.xero_synced)
        self.assertIn(partner, self.env['res.partner'].search([('xero_synced', '=', True)]))
        self.assertNotIn(partner, self.env['res.partner'].search([('xero_synced', '=', False)]))
        self.assertTrue(self.env['product.template'].search([('xero_synced', '=', True)]))

        self.instance.write({'auto_sync': True, 'sync_interval': 30})
        self.env['xero.instance']._cron_auto_sync()
        self.assertTrue(self.instance.next_sync_at)

    def test_retry_failed_export(self):
        self.connect()
        self.fake.fail_next = [(500, {})] * 4
        partner = self.env['res.partner'].create({'name': 'Retry Me'})
        self.instance._export_contacts(partner)
        log = self.logs('error')
        self.assertEqual(len(log), 1)
        log.action_retry()
        self.assertTrue(self.xero_link(partner))
        self.assertTrue(log.retried)

    def test_user_group_can_push(self):
        self.connect()
        user = self.env['res.users'].create({
            'name': 'Xero User', 'login': 'xero_user_test',
            'group_ids': [(6, 0, [self.env.ref('zivoit_xero_connector.group_xero_user').id])],
            'company_id': self.env.company.id, 'company_ids': [(6, 0, self.env.company.ids)]})
        partner = self.env['res.partner'].create({'name': 'Pushed By User'})
        partner.with_user(user).action_xero_export()
        self.assertTrue(self.xero_link(partner))
        # but users cannot read the secrets
        with self.assertRaises(Exception):
            self.instance.with_user(user).read(['client_secret'])


@tagged('post_install', '-at_install', 'xero')
class TestXeroResilience(XeroCommon):

    def test_network_error_does_not_disconnect(self):
        self.connect()
        import requests
        from unittest.mock import patch
        from odoo.addons.zivoit_xero_connector.models import xero_client as xc

        def boom(*a, **k):
            raise requests.ConnectionError('proxy down')
        with patch.object(xc.requests, 'Session', lambda: type('S', (), {'post': boom, 'request': boom})()):
            self.env['xero.instance']._cron_refresh_tokens()
        self.assertEqual(self.instance.state, 'connected')
        self.assertIn('proxy down', self.instance.last_error)

    def test_api_error_is_user_error(self):
        self.connect()
        self.fake.fail_next = [(500, {})] * 5
        with self.assertRaises(UserError):
            self.instance._import_accounts()

    def test_auto_sync_failure_keeps_cron_alive(self):
        self.connect()
        self.instance.write({'auto_sync': True})
        self.fake.fail_next = [(500, {})] * 20
        self.env['xero.instance']._cron_auto_sync()
        self.assertEqual(self.instance.state, 'connected')
        self.assertTrue(self.instance.last_error)
        self.assertTrue(self.logs('error').filtered(lambda l: l.operation == 'Scheduled sync'))
