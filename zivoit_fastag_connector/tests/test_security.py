from odoo.exceptions import AccessError
from odoo.tests import Form, new_test_user, tagged

from .common import FastagCommon


@tagged('post_install', '-at_install', 'zivoit_fastag')
class TestSecurity(FastagCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.user = new_test_user(cls.env, 'fastag_user', groups='zivoit_fastag_connector.group_user')
        cls.other_company = cls.setup_other_company()['company']

    def test_user_rights(self):
        self.ingest(self.row('U1'), self.row('U2', '2026-03-10 10:04'))
        account = self.account.with_user(self.user)
        self.assertEqual(account.name, 'Test Wallet')
        with self.assertRaises(AccessError):
            account.name = 'Changed'
        with self.assertRaises(AccessError):
            account.api_key  # noqa: B018
        with self.assertRaises(AccessError):
            self.line('U1').with_user(self.user).unlink()
        self.line('U2').with_user(self.user).action_dispute()
        dispute = self.line('U2').dispute_ids.with_user(self.user)
        dispute.action_raise()
        trip = self.env['zivoit.fastag.trip'].with_user(self.user).create({
            'vehicle_id': self.vehicle.id, 'origin': 'A', 'destination': 'B', 'state': 'running',
            'date_start': '2026-03-09 00:00:00'})
        trip.action_done()
        self.assertEqual(trip.toll_count, 2)
        self.Transaction.with_user(self.user).get_dashboard_data(30)
        # A user can register a toll by hand; the wallet and the Fleet cost follow.
        self.account.balance = 5000
        form = Form(self.Transaction.with_user(self.user))
        form.reference = 'MANUAL-1'
        form.account_id = account
        form.tag_id = self.tag.with_user(self.user)
        form.amount = 80
        form.save()
        self.assertEqual(self.line('MANUAL-1').vehicle_id, self.vehicle)
        self.assertTrue(self.line('MANUAL-1').service_log_id)

    def test_outsider(self):
        outsider = new_test_user(self.env, 'outsider', groups='base.group_user')
        with self.assertRaises(AccessError):
            self.account.with_user(outsider).read(['name'])

    def test_companies(self):
        account = self.env['zivoit.fastag.account'].create({'name': 'Other', 'company_id': self.other_company.id})
        self.assertNotIn(account, self.env['zivoit.fastag.account'].with_user(self.user).search([]))
        # A vehicle of one company is never matched with a wallet of another company.
        self.ingest(self.row('Y1'), account=account)
        self.assertFalse(self.line('Y1', account).vehicle_id)
        # The same reference may exist on two wallets.
        self.ingest(self.row('Y1'))
        self.assertEqual(self.line('Y1').vehicle_id, self.vehicle)

    def test_forms_open(self):
        self.ingest(self.row('Z1'))
        for record in (self.account, self.tag, self.plaza, self.line('Z1'), self.line('Z1').log_id, self.vehicle):
            Form(record)
        for model in ('account', 'tag', 'plaza', 'transaction', 'trip', 'import', 'sync', 'statement'):
            Form(self.env[f'zivoit.fastag.{model}'])
        with Form(self.env['zivoit.fastag.account']) as form:
            form.name = 'Preset'
            form.provider = 'idspay'
            self.assertIn('toll-history', form.api_url)
