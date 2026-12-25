from unittest.mock import patch

from odoo import fields
from odoo.exceptions import UserError, ValidationError
from odoo.tests import tagged
from odoo.tests.common import _super_send

from ..services import fastag_api
from .common import FakeProvider, FastagCommon


@tagged('post_install', '-at_install', 'zivoit_fastag')
class TestSync(FastagCommon):
    """Real HTTP calls against a small local server that answers like a provider."""

    @classmethod
    def _request_handler(cls, session, request, **kwargs):
        if '//127.0.0.1:' in request.url:
            return _super_send(session, request, **kwargs)
        return super()._request_handler(session, request, **kwargs)

    def setUp(self):
        super().setUp()
        self.provider = FakeProvider()
        self.addCleanup(self.provider.stop)
        self.sleeps = []
        original = fastag_api.FastagApiClient.__init__
        sleeps = self.sleeps

        def quick(client, *args, **kwargs):
            original(client, *args, **{**kwargs, 'sleep': sleeps.append})

        patcher = patch.object(fastag_api.FastagApiClient, '__init__', quick)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.api = self.env['zivoit.fastag.account'].create({
            'name': 'API Wallet', 'provider': 'idspay', 'api_key': 'secret-key-123', 'company_id': self.company.id,
            'api_url': f'{self.provider.url}/toll', 'balance_url': f'{self.provider.url}/balance'})
        self.env['zivoit.fastag.tag'].create([
            {'name': 'API1', 'account_id': self.api.id, 'vehicle_id': self.vehicle.id, 'vehicle_class': '7'},
            {'name': 'API2', 'account_id': self.api.id, 'vehicle_id': self.vehicle_2.id, 'vehicle_class': '7'}])
        self.provider.answers['/toll'] = lambda body: {'status': 'SUCCESS', 'transactions': [{
            'timestamp': '2026-03-10 14:20:10', 'plaza_name': 'Alpha Test', 'amount': '300.00',
            'transaction_id': f"NETC-{body['vehicle_number']}", 'status': 'DEBITED'}]}
        self.provider.answers['/balance'] = lambda body: {'status': 'SUCCESS', 'data': {
            'balance': 250.5 if body['vehicle_number'] == 'TS09AB1234' else '1,900.00', 'tag_status': 'ACTIVE'}}

    def test_sync(self):
        self.assertEqual(self.api.action_test_connection()['params']['type'], 'success')
        self.assertFalse(self.api.transaction_count, 'The test imports nothing')
        self.api.action_sync()
        self.assertEqual(self.api.state, 'connected')
        self.assertTrue(self.api.last_sync)
        line = self.line('NETC-TS09AB1234', self.api)
        self.assertEqual((line.vehicle_id, line.amount, line.type, line.plaza_id),
                         (self.vehicle, 300, 'toll', self.plaza))
        path, headers, body = self.provider.requests[0]
        self.assertEqual((path, headers['Authorization']), ('/toll', 'Bearer secret-key-123'))
        self.assertRegex(body['from_date'], r'^\d{4}-\d\d-\d\d$')
        self.assertEqual(sorted(self.api.tag_ids.mapped('balance')), [250.5, 1900])
        self.assertEqual(self.api.wallet_total, 2150.5)
        self.assertEqual(self.api.low_tag_count, 1)
        self.assertEqual(len(self.api.activity_ids), 1)
        self.assertEqual(self.api._sync().created, 0)
        self.api.invalidate_recordset(['transaction_count'])
        self.assertEqual(self.api.transaction_count, 2)
        self.assertEqual(len(self.api.activity_ids), 1, 'One warning per low-balance period')

    def test_retry_then_success(self):
        self.provider.queue = [(503, {}, b'busy'), (429, {'Retry-After': '7'}, b'slow down')]
        log = self.api._sync()
        self.assertEqual((log.state, log.created), ('success', 2))
        self.assertEqual(self.sleeps, [1, 7])

    def test_errors_are_logged_without_secrets(self):
        self.provider.queue = [(401, {}, {'message': 'bad secret-key-123'})] * 2
        log = self.api._sync()
        self.assertEqual(log.state, 'failed')
        self.assertIn('refused the credentials', log.message)
        self.assertEqual(self.api.state, 'error')
        self.assertFalse(self.api.last_sync)
        self.provider.queue = [(400, {}, {'message': 'bad secret-key-123'})] * 2
        log = self.api._sync()
        self.assertNotIn('secret-key-123', f'{log.message} {log.details}')
        for answer, text in ((b'<html>', 'valid JSON'), ({'other': 1}, 'No transaction list'),
                             ({'message': 'Plan expired'}, 'Plan expired')):
            self.provider.queue = [(200, {}, answer)] * 2
            self.assertIn(text, self.api._sync().message)

    def test_partial_failure_keeps_the_start_date(self):
        self.api._sync()
        self.api.last_sync = before = fields.Datetime.subtract(fields.Datetime.now(), days=2)
        self.provider.queue = [(400, {}, {'message': 'unknown vehicle'})]
        log = self.api._sync()
        self.assertEqual(log.state, 'partial')
        self.assertEqual(self.api.last_sync, before)
        # A row with an error is logged, but it does not hold back the schedule.
        self.provider.answers['/toll'] = {'transactions': [{'timestamp': 'x', 'amount': '1'}]}
        self.api._sync()
        self.assertGreater(self.api.last_sync, before)


    def test_unreachable(self):
        self.api.api_url = 'http://127.0.0.1:9/toll'
        log = self.api._sync()
        self.assertEqual(log.state, 'failed')
        self.assertIn('could not be reached', log.message)

    def test_generic_provider_with_pages(self):
        account = self.env['zivoit.fastag.account'].create({
            'name': 'Generic', 'provider': 'rest', 'company_id': self.company.id, 'request_mode': 'account',
            'api_url': f'{self.provider.url}/all', 'auth_type': 'header', 'api_key': 'k', 'api_key_header': 'X-Key',
            'api_headers': '{"X-Client": "77"}', 'page_size': 2, 'path_rows': 'data.items',
            'api_body': '{"from": "{{date_from}}", "to": "{{date_to}}", "page": "{{page}}"}',
            'api_date_format': '%d-%m-%Y', 'map_reference': 'id', 'map_date': 'read.at', 'map_amount': 'fare',
            'map_vehicle_number': 'vrn', 'map_plaza_name': 'plaza.name', 'map_status': False})
        rows = [{'id': f'G{index}', 'read': {'at': f'2026-03-1{index}T10:00:00+05:30'}, 'fare': 300,
                 'vrn': 'TS09AB1234', 'plaza': {'name': 'Alpha Test'}} for index in range(5)]
        self.provider.answers['/all'] = lambda body: {
            'data': {'items': rows[(body['page'] - 1) * 2:body['page'] * 2]}}
        log = account._sync()
        self.assertEqual((log.created, log.state), (5, 'success'))
        self.assertEqual([request[2]['page'] for request in self.provider.requests], [1, 2, 3])
        self.assertEqual(self.provider.requests[0][1]['X-Client'], '77')
        # A provider that ignores the page number does not cause an endless loop.
        self.provider.requests.clear()
        self.provider.answers['/all'] = {'data': {'items': rows[:2]}}
        self.assertEqual(account._sync().known, 2)
        self.assertEqual(len(self.provider.requests), 2)

    def test_sync_period_wizard(self):
        wizard = self.env['zivoit.fastag.sync'].create({
            'account_id': self.api.id, 'date_from': '2026-03-01', 'date_to': '2026-03-31'})
        action = wizard.action_sync()
        self.assertEqual(self.env['zivoit.fastag.sync.log'].browse(action['res_id']).created, 2)
        self.assertEqual(self.provider.requests[0][2]['from_date'], '2026-03-01')
        self.assertFalse(self.api.last_sync)
        wizard.date_to = '2026-02-01'
        with self.assertRaises(UserError):
            wizard.action_sync()

    def test_cron(self):
        cron = self.env.ref('zivoit_fastag_connector.cron_sync')
        with self.enter_registry_test_mode():
            cron.method_direct_trigger()
        self.assertEqual(self.api.transaction_count, 2)
        calls = len(self.provider.requests)
        with self.enter_registry_test_mode():
            cron.method_direct_trigger()
        self.assertEqual(len(self.provider.requests), calls, 'Not due yet')
        self.api.last_attempt = fields.Datetime.subtract(fields.Datetime.now(), hours=7)
        self.provider.queue = [(401, {}, {})] * 2
        with self.enter_registry_test_mode():
            cron.method_direct_trigger()
        self.assertEqual(self.api.state, 'error')
        self.assertIn('FASTag sync failed', ' '.join(self.api.activity_ids.mapped('summary')))

    def test_setup_checks(self):
        with self.assertRaises(UserError):
            self.account.action_sync()
        with self.assertRaises(ValidationError):
            self.api.api_url = 'http://provider.example.com/toll'
        with self.assertRaises(ValidationError):
            self.api.api_url = 'file:///etc/passwd'
        with self.assertRaises(ValidationError):
            self.api.api_body = '{broken'
        empty = self.env['zivoit.fastag.account'].create({'name': 'Empty', 'provider': 'idspay'})
        with self.assertRaises(UserError):
            empty.action_test_connection()
