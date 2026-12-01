# -*- coding: utf-8 -*-
import base64
from unittest.mock import patch

from odoo.tests import tagged

from .common import ZivoDsCommon


@tagged('post_install', '-at_install', 'zivo_ds')
class TestAiAndTools(ZivoDsCommon):

    def test_01_email_reader_rules(self):
        so, po = self._confirm_dropship()
        po.button_confirm()
        text = ('Hi team,\nYour order %s is confirmed and dispatched today via Delhivery.\n'
                'AWB: 987654321098. Expected delivery 2026-12-12.\nInvoice No: INV-4471\nRegards' % po.name)
        res = self.env['zivo.ds.ai']._parse_supplier_text(text)
        self.assertEqual(res['po_names'], [po.name])
        self.assertEqual(res['carrier'], 'delhivery')
        self.assertIn('987654321098', res['tracking_refs'])
        self.assertTrue(res['acknowledged'] and res['dispatched'])
        self.assertEqual(res['invoice_ref'], 'INV-4471')
        self.assertEqual(res['eta'], '2026-12-12')
        wiz = self.env['zivo.ds.email.reader'].create({'text': text})
        wiz.action_read()
        self.assertEqual(wiz.purchase_order_id, po)
        wiz.action_apply()
        self.assertEqual(po.zivo_ds_ack_state, 'acknowledged')
        self.assertEqual(po.zivo_ds_shipment_ids.tracking_ref, '987654321098')
        self.assertEqual(po.zivo_ds_shipment_ids.source, 'email')

    def test_02_email_reader_rejection(self):
        so, po = self._confirm_dropship()
        po.button_confirm()
        res = self.env['zivo.ds.ai']._parse_supplier_text('Sorry, %s cannot fulfil, item out of stock.' % po.name)
        self.assertTrue(res['rejected'])

    def test_03_return_classifier(self):
        AI = self.env['zivo.ds.ai']
        self.assertEqual(AI._classify_return('Box was crushed and the glass is broken'), ('damaged', 'carrier'))
        self.assertEqual(AI._classify_return('You sent me the wrong size'), ('wrong_item', 'supplier'))
        self.assertEqual(AI._classify_return('I changed my mind'), ('changed_mind', 'customer'))
        self.assertEqual(AI._classify_return('hmm'), ('other', 'unknown'))

    def test_04_copilot(self):
        so, po = self._confirm_dropship()
        po.button_confirm()
        wiz = self.env['zivo.ds.copilot'].create({'question': 'Which CheapSupply orders are awaiting acknowledgement?'})
        wiz.action_ask()
        self.assertEqual(wiz.result_model, 'purchase.order')
        self.assertEqual(wiz.result_count, 1)
        self.assertIn(po.name, wiz.answer_html)
        action = wiz.action_open_results()
        self.assertEqual(action['res_model'], 'purchase.order')
        self.assertEqual(self.env['zivo.ds.ai']._copilot_intent('show invalid tracking numbers')[0], 'invalid_tracking')
        self.assertEqual(self.env['zivo.ds.ai']._copilot_intent('rank my suppliers')[0], 'supplier_ranking')

    def test_05_llm_is_validated_and_optional(self):
        icp = self.env['ir.config_parameter'].sudo()
        icp.set_param('zivoit_dropship_ai.ai_provider', 'openai')
        icp.set_param('zivoit_dropship_ai.ai_api_key', 'test-key')
        AI = self.env['zivo.ds.ai'].with_context(zivo_ds_offline=False)
        with patch.object(type(AI), '_llm', return_value='{"intent": "returns"}'):
            self.assertEqual(AI._copilot_intent('zzz something vague')[0], 'returns')
        with patch.object(type(AI), '_llm', return_value='{"intent": "drop_database"}'):
            self.assertEqual(AI._copilot_intent('zzz something vague')[0], 'open_exceptions',
                             'Unknown intents from the LLM are ignored')
        with patch.object(type(AI), '_llm', return_value=False):
            self.assertEqual(AI._classify_return('hmm'), ('other', 'unknown'))

    def test_06_delay_risk(self):
        so, po = self._confirm_dropship()
        po.button_confirm()
        risk = self.env['zivo.ds.ai']._delay_risk(po)
        self.assertIn(risk['label'], ('low', 'medium', 'high'))
        self.assertTrue(0 <= risk['score'] <= 100)
        self.assertIn(po.name, risk['explanation'])

    def test_07_feed_import_csv(self):
        csv_data = 'sku,qty,cost,lead_days,supplier_sku\nDS-SPK,42,560,2,FS-9\nUNKNOWN,5,1,1,X\n'
        wiz = self.env['zivo.ds.feed.import'].create({
            'partner_id': self.supplier_fast.id, 'file': base64.b64encode(csv_data.encode()), 'filename': 'feed.csv'})
        wiz.action_import()
        self.assertIn('1 line(s) imported', wiz.result)
        self.assertIn('UNKNOWN', wiz.result)
        line = self.env['zivo.ds.feed.line'].search([('partner_id', '=', self.supplier_fast.id), ('product_id', '=', self.product.id)])
        self.assertEqual(line.qty_available, 42)
        self.assertEqual(line.supplier_sku, 'FS-9')
        self.assertEqual(self.seller_fast.price, 560.0)
        self.assertEqual(self.seller_fast.delay, 2)

    def test_08_dashboard(self):
        so, po = self._confirm_dropship()
        po.button_confirm()
        data = self.env['zivo.ds.dashboard'].get_dashboard_data()
        self.assertGreaterEqual(data['kpis']['routed'], 1)
        self.assertGreaterEqual(data['kpis']['active_pos'], 1)
        self.assertTrue(any(s['id'] == self.supplier_cheap.id for s in data['suppliers']))

    def test_09_partner_api_key(self):
        self.supplier_fast.action_zivo_ds_generate_api_key()
        key = self.supplier_fast.zivo_ds_api_key
        self.assertTrue(key and len(key) > 30)
        self.assertEqual(self.env['res.partner']._zivo_ds_find_by_api_key(key), self.supplier_fast)
        self.assertFalse(self.env['res.partner']._zivo_ds_find_by_api_key('short'))
