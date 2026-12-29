import json
from datetime import datetime, timezone

from odoo.tests import HttpCase, tagged

from .common import ShipStationCommon
from .test_api import make_key, sign


@tagged('post_install', '-at_install', 'zivoit_shipstation')
class TestWebhook(ShipStationCommon, HttpCase):

    def setUp(self):
        super().setUp()
        self.account = self.make_account()
        self.method = self.make_method(self.account)
        self.private, jwk = make_key()
        self.fake.jwks = {'keys': [jwk]}
        # the test client itself uses requests: only the connector is faked
        self.url = f'/shipstation/webhook/{self.account.webhook_token}'

    def post(self, data, url=None, signed=True, **headers):
        body = json.dumps(data).encode()
        if signed:
            stamp = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
            headers = {
                'x-shipengine-rsa-sha256-key-id': 'key-1', 'x-shipengine-timestamp': stamp,
                'x-shipengine-rsa-sha256-signature': sign(self.private, body, stamp), **headers}
        return self.url_open(url or self.url, data=body, headers={'Content-Type': 'application/json', **headers})

    def jobs(self, kind):
        return self.env['zivoit.shipstation.job'].search([('account_id', '=', self.account.id), ('kind', '=', kind)])

    def test_tracking_webhook(self):
        picking = self.make_order(self.method).picking_ids
        picking.button_validate()
        label = picking.ss_label_ids
        response = self.post({
            'resource_url': 'https://evil.example.com', 'resource_type': 'API_TRACK',
            'data': {'tracking_number': label.tracking_number, 'status_code': 'DE'}})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(label.tracking_status, 'unknown', "The payload itself is never trusted")
        self.assertEqual(self.jobs('track').res_id, label.id)
        self.fake.tracking[label.external_id] = {
            'status_code': 'DE', 'status_description': 'Delivered', 'actual_delivery_date': '2026-12-30T10:00:00Z', 'events': []}
        self.run_jobs()
        self.assertEqual(label.tracking_status, 'delivered')

    def test_label_webhook_syncs(self):
        self.assertEqual(self.post({'resource_type': 'API_LABEL_CREATED'}).status_code, 200)
        self.assertEqual(len(self.jobs('sync_shipments')), 1)
        self.post({'resource_type': 'API_LABEL_CREATED'})
        self.assertEqual(len(self.jobs('sync_shipments')), 1)

    def test_refused_calls(self):
        self.assertEqual(self.post({}, url='/shipstation/webhook/unknown').status_code, 404)
        self.assertEqual(self.post({}, signed=False).status_code, 401)
        self.assertEqual(self.post({}, **{'x-shipengine-rsa-sha256-signature': 'AAAA'}).status_code, 401)
        self.assertEqual(self.post({}, **{'x-shipengine-rsa-sha256-key-id': 'other'}).status_code, 401)
        self.assertFalse(self.jobs('sync_shipments'))

    def test_customer_page(self):
        picking = self.make_order(self.method).picking_ids
        picking.button_validate()
        label = picking.ss_label_ids
        response = self.url_open(f'/shipstation/track/{label.access_token}')
        self.assertEqual(response.status_code, 200)
        self.assertIn(label.tracking_number, response.text)
        self.assertNotIn('good-key', response.text)
        self.assertEqual(self.url_open('/shipstation/track/nope').status_code, 404)
        label.action_void()
        self.assertEqual(self.url_open(f'/shipstation/track/{label.access_token}').status_code, 404)
