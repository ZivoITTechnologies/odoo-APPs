# -*- coding: utf-8 -*-
import json
from unittest.mock import patch

from odoo.tests import HttpCase, tagged

from odoo.addons.zivoit_meta_leads.models.meta_api import MetaGraphClient, compute_signature

from .common import meta_lead


@tagged('post_install', '-at_install', 'zivoit_meta')
class TestMetaWebhook(HttpCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.account = cls.env['zivoit.meta.account'].create({
            'name': 'Webhook account', 'app_id': '1', 'app_secret': 'hook-secret', 'access_token': 'T',
            'state': 'connected', 'sync_mode': 'webhook', 'verify_token': 'zivo_verify_123'})
        cls.page = cls.env['zivoit.meta.page'].create({
            'name': 'Hook Page', 'page_id': '555', 'account_id': cls.account.id, 'page_access_token': 'PT'})

    def _payload(self, leadgen_id='777'):
        return {'object': 'page', 'entry': [{'id': '555', 'time': 1700000000, 'changes': [{
            'field': 'leadgen', 'value': {'leadgen_id': leadgen_id, 'page_id': '555', 'form_id': 'HF1',
                                          'ad_id': 'AD', 'created_time': 1700000000}}]}]}

    def test_01_verify_handshake(self):
        ok = self.url_open('/zivoit/meta/webhook?hub.mode=subscribe&hub.verify_token=zivo_verify_123&hub.challenge=4242')
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(ok.text, '4242')
        bad = self.url_open('/zivoit/meta/webhook?hub.mode=subscribe&hub.verify_token=wrong&hub.challenge=1')
        self.assertEqual(bad.status_code, 403)

    def test_02_rejects_bad_signature(self):
        body = json.dumps(self._payload()).encode()
        res = self.url_open('/zivoit/meta/webhook', data=body, headers={
            'Content-Type': 'application/json', 'X-Hub-Signature-256': 'sha256=deadbeef'})
        self.assertEqual(res.status_code, 403)
        self.assertFalse(self.env['zivoit.meta.lead.log'].search([('leadgen_id', '=', '777')]))

    def test_03_signed_event_creates_crm_lead(self):
        body = json.dumps(self._payload('778')).encode()
        tokens = []

        def get_lead(client, leadgen_id, token):
            tokens.append(token)
            return meta_lead(leadgen_id, form_id='HF1', full_name='Webhook Lead', email='hook@example.com')

        with patch.object(MetaGraphClient, 'get_lead', autospec=True, side_effect=get_lead):
            res = self.url_open('/zivoit/meta/webhook', data=body, headers={
                'Content-Type': 'application/json',
                'X-Hub-Signature-256': compute_signature('hook-secret', body)})
            self.assertEqual(res.status_code, 200)
            self.assertEqual(res.text, 'EVENT_RECEIVED')
            # Meta retries the same delivery: must be idempotent
            res2 = self.url_open('/zivoit/meta/webhook', data=body, headers={
                'Content-Type': 'application/json',
                'X-Hub-Signature-256': compute_signature('hook-secret', body)})
            self.assertEqual(res2.status_code, 200)
        log = self.env['zivoit.meta.lead.log'].search([('leadgen_id', '=', '778')])
        self.assertEqual(len(log), 1)
        self.assertEqual(log.state, 'done', log.error)
        self.assertEqual(log.lead_id.contact_name, 'Webhook Lead')
        self.assertEqual(tokens, ['PT'])
        self.assertTrue(log.raw_payload)

    def test_04_dashboard_tour_loads(self):
        """The OWL dashboard renders without JS errors."""
        self.start_tour('/odoo/action-zivoit_meta_leads.action_meta_dashboard', 'zivoit_meta_dashboard_tour', login='admin')
