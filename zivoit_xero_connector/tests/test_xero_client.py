# -*- coding: utf-8 -*-
import base64
import hashlib
import hmac
import time
from datetime import date
from urllib.parse import parse_qs, urlparse

from odoo.tests import BaseCase, tagged

from odoo.addons.zivoit_xero_connector.models import xero_client as xc
from .common import FakeSession, FakeXero, TENANT


class MemoryStore:
    def __init__(self, **tokens):
        self.tokens = tokens

    def get_tokens(self):
        return dict(self.tokens)

    def save_tokens(self, tokens):
        self.tokens = dict(tokens)


@tagged('post_install', '-at_install', 'xero')
class TestXeroClient(BaseCase):

    def _client(self, fake, **tokens):
        tokens.setdefault('access_token', fake.access_token)
        tokens.setdefault('refresh_token', 'refresh-1')
        tokens.setdefault('expires_at', time.time() + 1000)
        store = MemoryStore(**tokens)
        client = xc.XeroClient('cid', 'secret', store, tenant_id=TENANT,
                               session=FakeSession(fake), sleep=lambda s: None)
        return client, store

    def test_parse_dates(self):
        self.assertEqual(xc.parse_xero_date('/Date(1518685950940+0000)/'), date(2018, 2, 15))
        self.assertEqual(xc.parse_xero_date('2026-03-01T00:00:00'), date(2026, 3, 1))
        self.assertEqual(xc.parse_xero_date('2026-03-01T10:20:00Z'), date(2026, 3, 1))
        self.assertIsNone(xc.parse_xero_date(''))
        self.assertIsNone(xc.parse_xero_date('garbage'))

    def test_error_format(self):
        payload = {'Message': 'A validation exception occurred', 'Elements': [
            {'ValidationErrors': [{'Message': 'Email is invalid'}, {'Message': 'Email is invalid'}]},
            {'ValidationErrors': [{'Message': 'Name required'}]}]}
        self.assertEqual(xc.format_xero_error(payload), 'Email is invalid; Name required')
        self.assertEqual(xc.format_xero_error({'Detail': 'TokenExpired'}), 'TokenExpired')
        self.assertEqual(xc.format_xero_error('x', 'default'), 'default')

    def test_webhook_signature(self):
        body = b'{"events":[],"firstEventSequence":0,"lastEventSequence":0,"entropy":"ABC"}'
        key = 'webhook-key'
        sig = base64.b64encode(hmac.new(key.encode(), body, hashlib.sha256).digest()).decode()
        self.assertTrue(xc.verify_webhook_signature(body, sig, key))
        self.assertFalse(xc.verify_webhook_signature(body, sig, 'other'))
        self.assertFalse(xc.verify_webhook_signature(body + b' ', sig, key))
        self.assertFalse(xc.verify_webhook_signature(body, None, key))

    def test_authorize_url_scopes(self):
        url = xc.build_authorize_url('cid', 'https://odoo/xero/oauth/callback', 'st')
        qs = parse_qs(urlparse(url).query)
        scopes = qs['scope'][0].split()
        self.assertIn('accounting.invoices', scopes)
        self.assertIn('accounting.payments', scopes)
        self.assertIn('offline_access', scopes)
        self.assertNotIn('accounting.transactions', scopes)
        legacy = parse_qs(urlparse(xc.build_authorize_url('cid', 'r', 's', legacy_scopes=True)).query)
        self.assertIn('accounting.transactions', legacy['scope'][0].split())
        self.assertEqual(qs['state'], ['st'])
        self.assertEqual(qs['response_type'], ['code'])

    def test_expired_token_is_refreshed_and_rotated(self):
        fake = FakeXero()
        client, store = self._client(fake, access_token='old', expires_at=time.time() - 10)
        client.get('Organisation')
        self.assertEqual(fake.token_calls[-1]['grant_type'], 'refresh_token')
        self.assertEqual(store.tokens['refresh_token'], 'refresh-2')
        self.assertEqual(store.tokens['access_token'], fake.access_token)

    def test_401_triggers_single_refresh(self):
        fake = FakeXero()
        client, store = self._client(fake, access_token='stale-but-not-expired')
        data = client.get('Organisation')
        self.assertEqual(data['Organisations'][0]['Name'], 'Demo Company (AU)')
        self.assertEqual(len(fake.token_calls), 1)

    def test_revoked_refresh_token_raises_auth_error(self):
        fake = FakeXero()
        client, _store = self._client(fake, access_token='x', refresh_token='revoked', expires_at=0)
        with self.assertRaises(xc.XeroAuthError):
            client.get('Organisation')

    def test_rate_limit_retry(self):
        fake = FakeXero()
        slept = []
        client, _store = self._client(fake)
        client._sleep = slept.append
        fake.fail_next = [(429, {'Retry-After': '3', 'X-Rate-Limit-Problem': 'minute'}), (503, {})]
        data = client.get('Accounts')
        self.assertEqual(len(data['Accounts']), 3)
        self.assertEqual(slept[0], 3)
        self.assertEqual(len(slept), 2)

    def test_rate_limit_gives_up(self):
        fake = FakeXero()
        client, _store = self._client(fake)
        fake.fail_next = [(429, {'Retry-After': '1'})] * 10
        with self.assertRaises(xc.XeroApiError) as ctx:
            client.get('Accounts')
        self.assertEqual(ctx.exception.status_code, 429)

    def test_paging_and_headers(self):
        fake = FakeXero()
        for i in range(250):
            fake.add_contact(Name='Contact %03d' % i)
        client, _store = self._client(fake)
        from datetime import datetime
        records = list(client.get_all('Contacts', 'Contacts', modified_since=datetime(2026, 1, 2, 3, 4, 5)))
        self.assertEqual(len(records), 250)
        pages = [c['params']['page'] for c in fake.calls]
        self.assertEqual(pages, [1, 2, 3])
        self.assertEqual(fake.calls[0]['headers']['xero-tenant-id'], TENANT)
        self.assertEqual(fake.calls[0]['headers']['If-Modified-Since'], '2026-01-02T03:04:05')

    def test_no_tenant(self):
        fake = FakeXero()
        client, _store = self._client(fake)
        client.tenant_id = None
        with self.assertRaises(xc.XeroApiError):
            client.get('Accounts')
        # Connections endpoint works without a tenant
        self.assertEqual(client.get_connections()[0]['tenantId'], TENANT)

    def test_not_connected(self):
        client = xc.XeroClient('cid', 'secret', MemoryStore(), tenant_id=TENANT,
                               session=FakeSession(FakeXero()))
        with self.assertRaises(xc.XeroAuthError):
            client.get('Accounts')
