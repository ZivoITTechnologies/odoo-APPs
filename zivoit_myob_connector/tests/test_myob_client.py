# -*- coding: utf-8 -*-
from urllib.parse import parse_qs, urlparse

from odoo.tests import TransactionCase, tagged

from ..services import myob_client
from ..services.myob_client import MyobApiError, MyobClient
from .fake_myob import CF, FakeMyob


@tagged('post_install', '-at_install', 'myob')
class TestMyobClient(TransactionCase):

    def setUp(self):
        super().setUp()
        self.fake = FakeMyob()
        self.refreshes = []

        def refresh():
            self.refreshes.append(1)
            return 'fresh-token'

        self.client = MyobClient('key-123', lambda: 'access-1', refresh, CF, sleep=lambda s: None)

    def test_authorize_url_uses_granular_scopes(self):
        url = myob_client.build_authorize_url('key-123', 'https://odoo.example.com/myob/oauth/callback',
                                              state='7-abc')
        query = parse_qs(urlparse(url).query)
        self.assertEqual(query['client_id'], ['key-123'])
        self.assertEqual(query['response_type'], ['code'])
        self.assertEqual(query['prompt'], ['consent'])
        self.assertEqual(query['state'], ['7-abc'])
        self.assertIn('sme-sales', query['scope'][0])
        self.assertIn('sme-contacts-customer', query['scope'][0])
        self.assertNotIn('CompanyFile', query['scope'][0])

    def test_headers(self):
        with self.fake.patched():
            self.client.get('')
        headers = self.fake.requests[0]['headers']
        self.assertEqual(headers['Authorization'], 'Bearer access-1')
        self.assertEqual(headers['x-myobapi-key'], 'key-123')
        self.assertEqual(headers['x-myobapi-version'], 'v2')
        self.assertNotIn('x-myobapi-cftoken', headers)

    def test_cftoken_header_when_company_file_login(self):
        client = MyobClient('key', lambda: 't', lambda: 't', CF, cf_username='Administrator', cf_password='')
        with self.fake.patched():
            client.get('')
        self.assertEqual(self.fake.requests[0]['headers']['x-myobapi-cftoken'], 'QWRtaW5pc3RyYXRvcjo=')

    def test_pagination_follows_next_page_link(self):
        for i in range(7):
            self.fake.add('Contact/Customer', {'CompanyName': 'Customer %s' % i})
        with self.fake.patched():
            items = list(self.client.get_all('Contact/Customer', page_size=3))
        self.assertEqual(len(items), 7)
        self.assertEqual(len(self.fake.requests), 3)

    def test_filter_is_sent(self):
        self.fake.add('Contact/Customer', {'CompanyName': 'Old', 'LastModified': '2026-01-01T00:00:00'})
        self.fake.add('Contact/Customer', {'CompanyName': 'New', 'LastModified': '2026-12-05T00:00:00'})
        with self.fake.patched():
            items = list(self.client.get_all('Contact/Customer', "LastModified gt datetime'2026-06-01T00:00:00'"))
        self.assertEqual([i['CompanyName'] for i in items], ['New'])

    def test_create_returns_uid_from_location(self):
        with self.fake.patched():
            uid = self.client.create('Contact/Customer', {
                'CompanyName': 'Acme', 'SellingDetails': {'TaxCode': {'UID': 'x'}}})
        self.assertEqual(self.fake.records('Contact/Customer')[0]['UID'], uid)

    def test_401_triggers_refresh_and_retry(self):
        self.fake.expired_tokens.add('access-1')
        with self.fake.patched():
            self.client.get('')
        self.assertEqual(len(self.refreshes), 1)
        self.assertEqual(self.fake.requests[-1]['headers']['Authorization'], 'Bearer fresh-token')

    def test_429_is_retried(self):
        self.fake.fail_next = [(429, {'Errors': [{'Message': 'Too many'}]}), (503, {})]
        with self.fake.patched():
            data = self.client.get('')
        self.assertEqual(data['Name'], 'Demo Pty Ltd')
        self.assertEqual(len(self.fake.requests), 3)

    def test_validation_error_message(self):
        with self.fake.patched():
            with self.assertRaises(MyobApiError) as err:
                self.client.create('Contact/Customer', {'CompanyName': 'No tax'})
        self.assertEqual(err.exception.status, 400)
        self.assertIn('TaxCode is required', str(err.exception))

    def test_token_exchange(self):
        with self.fake.patched():
            data = myob_client.exchange_code('key', 'secret', 'good-code', 'https://x/cb')
            with self.assertRaises(MyobApiError):
                myob_client.exchange_code('key', 'secret', 'bad-code', 'https://x/cb')
        self.assertEqual(data['access_token'], 'access-1')
        self.assertEqual(self.fake.token_requests[0]['grant_type'], 'authorization_code')

    def test_list_company_files(self):
        with self.fake.patched():
            files = self.client.list_company_files()
        self.assertEqual(files[0]['Uri'], CF)
