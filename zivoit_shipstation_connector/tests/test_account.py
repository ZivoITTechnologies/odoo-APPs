from odoo.exceptions import AccessError, UserError
from odoo.tests import new_test_user, tagged

from .common import ShipStationCommon


@tagged('post_install', '-at_install', 'zivoit_shipstation')
class TestAccount(ShipStationCommon):

    def test_connect_loads_metadata_once(self):
        account = self.make_account()
        self.assertEqual(len(account.carrier_ids), 3)
        self.assertEqual(len(account.carrier_ids.service_ids), 6)
        self.assertEqual(len(account.package_ids), 6)
        self.assertEqual(len(account.warehouse_ids), 1)
        account.action_sync_metadata()
        self.assertEqual(len(account.carrier_ids.service_ids), 6)
        self.assertEqual(len(account.package_ids), 6)

    def test_removed_service_is_archived(self):
        account = self.make_account()
        extra = self.env['zivoit.shipstation.service'].create({
            'carrier_id': account.carrier_ids[0].id, 'code': 'old_service', 'name': 'Old'})
        account.action_sync_metadata()
        self.assertFalse(extra.active)

    def test_wrong_key(self):
        account = self.env['zivoit.shipstation.account'].create({
            'name': 'Bad', 'api_key': 'bad', 'company_id': self.company.id})
        account.action_connect()
        self.assertEqual(account.state, 'error')
        self.assertEqual(account.last_error, 'Invalid API key')

    def test_changing_key_disconnects(self):
        account = self.make_account()
        account.api_key = 'other'
        self.assertEqual(account.state, 'draft')

    def test_v1_and_mixed_accounts(self):
        account = self.make_account('v1')
        self.assertEqual(len(account.carrier_ids.service_ids), 6)
        self.assertEqual(account.store_ids.mapped('name'), ['Amazon US', 'Manual Orders'])
        mixed = self.make_account('v2', use_v1_orders=True, v1_api_key='good-key', v1_api_secret='good-secret')
        self.assertTrue(mixed.has_v1)
        self.assertEqual(len(mixed.store_ids), 2)

    def test_product_matching(self):
        account = self.make_account()
        account.action_import_products()
        self.assertEqual(self.lamp.ss_product_ref, 'p-1')
        self.assertIn('SS-GHOST', account.message_ids[0].body)

    def test_low_balance_alert_is_not_repeated(self):
        account = self.make_account(low_balance=500)
        account._check_balances()
        account._check_balances()
        self.assertEqual(len(account.activity_ids), 1)

    def test_webhooks(self):
        account = self.make_account()
        with self.assertRaises(UserError):  # http://localhost is not reachable by ShipStation
            self.env['ir.config_parameter'].sudo().search([('key', '=', 'web.base.url')]).value = 'http://localhost:8069'
            account.action_enable_webhooks()
        self.env['ir.config_parameter'].sudo().search([('key', '=', 'web.base.url')]).value = 'https://shop.example.com'
        account.invalidate_recordset()
        account.action_enable_webhooks()
        self.assertEqual({hook['event'] for hook in self.fake.webhooks.values()},
                         {'track', 'label_created_v2', 'fulfillment_shipped_v2'})
        account.action_enable_webhooks()
        self.assertEqual(len(self.fake.webhooks), 3, "Enabling twice must not duplicate the subscriptions")
        account.action_disable_webhooks()
        self.assertFalse(self.fake.webhooks)
        self.assertFalse(account.webhook_active)

    def test_keys_are_hidden_from_users(self):
        account = self.make_account()
        user = new_test_user(
            self.env, 'ss_user', groups='stock.group_stock_user', company_id=self.company.id, company_ids=[(6, 0, self.company.ids)])
        restricted = account.with_user(user)
        self.assertEqual(restricted.name, account.name)
        with self.assertRaises(AccessError):
            restricted.read(['api_key'])
        with self.assertRaises(AccessError):
            restricted.write({'name': 'x'})
        with self.assertRaises(AccessError):
            self.env['zivoit.shipstation.log'].with_user(user).search_count([])

    def test_company_isolation(self):
        account = self.make_account()
        other = self.env['res.company'].create({'name': 'Other'})
        user = new_test_user(
            self.env, 'ss_other', groups='zivoit_shipstation_connector.group_shipstation_manager',
            company_id=other.id, company_ids=[(6, 0, other.ids)])
        self.assertFalse(self.env['zivoit.shipstation.account'].with_user(user).with_context(
            allowed_company_ids=other.ids).search([('id', '=', account.id)]))

    def test_logs(self):
        account = self.make_account()
        logs = self.env['zivoit.shipstation.log'].search([('account_id', '=', account.id)])
        self.assertTrue(logs)
        self.assertNotIn('good-key', ''.join(f'{log.request}{log.response}{log.endpoint}' for log in logs))
