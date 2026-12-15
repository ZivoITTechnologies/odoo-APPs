# -*- coding: utf-8 -*-
import json

from odoo.tests import HttpCase, tagged

from ..models.deel_api import compute_signature


@tagged('post_install', '-at_install', 'deel')
class TestDeelWebhook(HttpCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.backend = cls.env['deel.backend'].create({
            'name': 'Deel Webhook Test', 'environment': 'demo', 'webhook_signing_key': 'whsec_test',
            'create_vendor_bills': False,
        })

    def _post(self, payload, key='whsec_test', token=None):
        body = json.dumps(payload).encode()
        headers = {'Content-Type': 'application/json',
                   'x-deel-signature': compute_signature(key, body) if key else ''}
        return self.url_open('/deel/webhook/%s' % (token or self.backend.webhook_token),
                             data=body, headers=headers)

    def test_valid_contract_event(self):
        payload = {'data': {'meta': {'event_type': 'contract.created', 'event_id': 'evt_1'},
                            'resource': {'id': 'ctr_wh_1', 'title': 'Webhook Contract', 'type': 'eor',
                                         'status': 'in_progress',
                                         'worker': {'full_name': 'Web Hook', 'email': 'wh@x.test'}}}}
        resp = self._post(payload)
        self.assertEqual(resp.status_code, 200, resp.text)
        self.assertEqual(resp.json()['status'], 'processed')
        contract = self.env['deel.contract'].search([('deel_id', '=', 'ctr_wh_1')])
        self.assertEqual(contract.name, 'Webhook Contract')
        event = self.env['deel.webhook.event'].search([('event_id', '=', 'evt_1')])
        self.assertTrue(event.signature_valid)
        # duplicate delivery is ignored
        resp = self._post(payload)
        self.assertEqual(resp.json()['status'], 'duplicate')
        self.assertEqual(self.env['deel.webhook.event'].search_count([('event_id', '=', 'evt_1')]), 1)

    def test_invalid_signature(self):
        resp = self._post({'data': {'meta': {'event_type': 'contract.created'}}}, key='wrong')
        self.assertEqual(resp.status_code, 401)
        self.assertFalse(self.env['deel.webhook.event'].search([('backend_id', '=', self.backend.id)]))

    def test_unknown_token(self):
        resp = self._post({'data': {}}, token='nope')
        self.assertEqual(resp.status_code, 404)

    def test_event_without_resource_triggers_refresh(self):
        resp = self._post({'data': {'meta': {'event_type': 'time-off.created', 'event_id': 'evt_2'}}})
        self.assertEqual(resp.json()['status'], 'processed')
        self.assertEqual(self.env['deel.time.off'].search_count([('backend_id', '=', self.backend.id)]), 6)

    def test_unhandled_event(self):
        resp = self._post({'data': {'meta': {'event_type': 'benefits.updated', 'event_id': 'evt_3'},
                                    'resource': {'id': 'x'}}})
        self.assertEqual(resp.json()['status'], 'ignored')
