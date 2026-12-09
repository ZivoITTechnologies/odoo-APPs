# -*- coding: utf-8 -*-
import base64
import hashlib
import hmac
import json
import time

from odoo.tests import HttpCase, tagged

from .common import FakeXero, TENANT, fake_xero


@tagged('post_install', '-at_install', 'xero')
class TestXeroControllers(HttpCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.instance = cls.env['xero.instance'].create({
            'name': 'Webhook Xero', 'client_id': 'CID', 'client_secret': 'SECRET',
            'webhook_key': 'whk-secret', 'tenant_id': TENANT, 'state': 'connected',
            'access_token': 'access-1', 'refresh_token': 'refresh-1',
            'token_expires_at': time.time() + 3600,
        })

    def _post(self, body, key='whk-secret'):
        raw = json.dumps(body).encode()
        sig = base64.b64encode(hmac.new(key.encode(), raw, hashlib.sha256).digest()).decode()
        return self.url_open('/xero/webhook/%s' % self.instance.id, data=raw,
                             headers={'x-xero-signature': sig, 'Content-Type': 'application/json'})

    def test_intent_to_receive(self):
        body = {'events': [], 'firstEventSequence': 0, 'lastEventSequence': 0, 'entropy': 'XYZ'}
        self.assertEqual(self._post(body).status_code, 200)
        self.assertEqual(self._post(body, key='wrong').status_code, 401)
        resp = self.url_open('/xero/webhook/%s' % self.instance.id, data=b'{}',
                             headers={'Content-Type': 'application/json'})
        self.assertEqual(resp.status_code, 401)
        self.assertEqual(self.url_open('/xero/webhook/999999', data=b'{}').status_code, 404)

    def test_events_are_queued_and_processed(self):
        fake = FakeXero()
        contact = fake.add_contact(Name='Webhook Contact', EmailAddress='wh@example.com')
        body = {'events': [
            {'resourceId': contact['ContactID'], 'tenantId': TENANT, 'eventCategory': 'CONTACT',
             'eventType': 'UPDATE', 'eventDateUtc': '2026-12-01T10:00:00'},
            {'resourceId': 'x', 'tenantId': 'other-tenant', 'eventCategory': 'INVOICE', 'eventType': 'CREATE'},
            {'resourceId': 'y', 'tenantId': TENANT, 'eventCategory': 'SUBSCRIPTION', 'eventType': 'UPDATE'},
        ], 'firstEventSequence': 1, 'lastEventSequence': 3, 'entropy': 'ABC'}
        self.assertEqual(self._post(body).status_code, 200)
        events = self.env['xero.webhook.event'].search([('instance_id', '=', self.instance.id)])
        self.assertEqual(len(events), 2)  # other tenant dropped
        self.assertEqual(sorted(events.mapped('state')), ['ignored', 'pending'])
        with fake_xero(fake):
            self.env['xero.webhook.event'].with_context(xero_no_commit=True)._cron_process_events()
        pending = events.filtered(lambda e: e.event_category == 'CONTACT')
        self.assertEqual(pending.state, 'done', pending.message)
        self.assertTrue(self.env['res.partner'].search([('name', '=', 'Webhook Contact')]))

    def test_oauth_callback_rejects_bad_state(self):
        self.authenticate('admin', 'admin')
        resp = self.url_open('/xero/oauth/callback?code=abc&state=%s-forged' % self.instance.id)
        self.assertEqual(resp.status_code, 200)
        self.assertIn('Xero authorisation failed', resp.text)

    def test_oauth_callback_success(self):
        self.authenticate('admin', 'admin')
        fake = FakeXero()
        self.instance.write({'state': 'draft', 'tenant_id': False})
        action = self.instance.action_connect()
        state = self.instance.sudo().oauth_state
        self.assertIn(state, action['url'])
        with fake_xero(fake):
            resp = self.url_open('/xero/oauth/callback?code=good&state=%s' % state, allow_redirects=False)
        self.assertIn(resp.status_code, (302, 303))
        self.assertIn('/odoo/action-', resp.headers['Location'])
        self.instance.invalidate_recordset()
        self.assertEqual(self.instance.state, 'connected')
        self.assertEqual(self.instance.tenant_id, TENANT)

    def test_oauth_callback_user_cancelled(self):
        self.authenticate('admin', 'admin')
        self.instance.action_connect()
        state = self.instance.sudo().oauth_state
        resp = self.url_open('/xero/oauth/callback?error=access_denied&state=%s' % state, allow_redirects=False)
        self.assertIn(resp.status_code, (302, 303))
        self.instance.invalidate_recordset()
        self.assertEqual(self.instance.state, 'error')
