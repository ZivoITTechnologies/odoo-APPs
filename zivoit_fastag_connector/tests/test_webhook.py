import hashlib
import hmac
import json

from odoo.tests import HttpCase, tagged

from .common import FastagCommon


@tagged('post_install', '-at_install', 'zivoit_fastag')
class TestWebhook(FastagCommon, HttpCase):

    def post(self, payload, token=None, headers=None):
        body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        return self.url_open(
            f'/zivoit_fastag/webhook/{token or self.account.webhook_token}', data=body,
            headers={'Content-Type': 'application/json', **(headers or {})})

    def event(self, reference, **values):
        return {'transaction_id': reference, 'timestamp': '2026-03-10 10:00:00', 'amount': '300',
                'plaza_name': 'Alpha Test', 'vehicle_number': 'TS09AB1234', 'status': 'DEBITED', **values}

    def test_webhook(self):
        self.account.webhook_enabled = True
        answer = self.post(self.event('W1'))
        self.assertEqual((answer.status_code, answer.json()['created']), (200, 1))
        self.assertEqual(self.line('W1').vehicle_id, self.vehicle)
        self.assertEqual(self.line('W1').log_id.source, 'webhook')
        self.assertEqual(self.post(self.event('W1')).json()['already_imported'], 1)
        self.assertEqual(self.post([self.event('W2'), self.event('W3')]).json()['created'], 2)
        self.assertEqual(self.post({'transactions': [self.event('W4')]}).json()['created'], 1)
        self.assertEqual(self.post(self.event('W5', amount='x')).status_code, 422)
        self.assertEqual(self.post(b'not json').status_code, 400)
        self.assertEqual(self.post(b'"text"').status_code, 400)
        self.assertEqual(self.post(self.event('W6'), token='wrong').status_code, 404)

    def test_signature(self):
        self.account.write({'webhook_enabled': True, 'webhook_secret': 'topsecret'})
        body = json.dumps(self.event('H1')).encode()
        good = hmac.new(b'topsecret', body, hashlib.sha256).hexdigest()
        self.assertEqual(self.post(body).status_code, 401)
        self.assertEqual(self.post(body, headers={'X-Signature': 'sha256=bad'}).status_code, 401)
        self.assertFalse(self.line('H1'))
        self.assertEqual(self.post(body, headers={'X-Signature': f'sha256={good}'}).status_code, 200)

    def test_disabled_and_new_address(self):
        self.account.webhook_enabled = True
        old = self.account.webhook_token
        self.account.action_new_webhook_token()
        self.assertEqual(self.post(self.event('D1'), token=old).status_code, 404)
        self.account.webhook_enabled = False
        self.assertEqual(self.post(self.event('D1')).status_code, 404)
