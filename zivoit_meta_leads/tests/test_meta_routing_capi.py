# -*- coding: utf-8 -*-
import json

from odoo.tests import tagged

from odoo.addons.zivoit_meta_leads.models.meta_api import sha256_normalized

from .common import MetaCommon, meta_lead


@tagged('post_install', '-at_install', 'zivoit_meta')
class TestMetaRoutingCapi(MetaCommon):

    def test_01_round_robin(self):
        team2 = self.env['crm.team'].create({'name': 'Kitchen Squad'})
        rule = self.env['zivoit.meta.routing.rule'].create({
            'name': 'Kitchen form', 'account_id': self.account.id, 'form_ids': [(6, 0, self.form.ids)],
            'team_id': team2.id, 'user_ids': [(6, 0, [self.user_a.id, self.user_b.id])],
            'tag_ids': [(0, 0, {'name': 'Kitchen'})], 'priority': '2'})
        users = []
        for i in range(4):
            log = self.ingest(meta_lead('RR%s' % i, email='rr%s@example.com' % i, phone_number='+91 9000000%03d' % i))
            self.assertEqual(log.rule_id, rule)
            self.assertEqual(log.lead_id.team_id, team2)
            self.assertEqual(log.lead_id.priority, '2')
            self.assertIn('Kitchen', log.lead_id.tag_ids.mapped('name'))
            users.append(log.lead_id.user_id)
        self.assertEqual(users, [self.user_a, self.user_b, self.user_a, self.user_b])
        self.assertEqual(rule.matched_count, 4)

    def test_02_answer_and_platform_conditions(self):
        vip = self.env['zivoit.meta.routing.rule'].create({
            'name': 'High budget', 'sequence': 1, 'account_id': self.account.id,
            'answer_key': 'budget', 'answer_operator': 'contains', 'answer_value': 'lakh',
            'user_ids': [(6, 0, self.user_b.ids)]})
        insta = self.env['zivoit.meta.routing.rule'].create({
            'name': 'Instagram', 'sequence': 2, 'account_id': self.account.id, 'platform': 'ig',
            'user_ids': [(6, 0, self.user_a.ids)]})
        log1 = self.ingest(meta_lead('C1', email='c1@example.com', budget='10 Lakhs'))
        self.assertEqual(log1.rule_id, vip)
        self.assertEqual(log1.lead_id.user_id, self.user_b)
        log2 = self.ingest(meta_lead('C2', platform='ig', email='c2@example.com', budget='small'))
        self.assertEqual(log2.rule_id, insta)
        log3 = self.ingest(meta_lead('C3', email='c3@example.com', budget='small'))
        self.assertFalse(log3.rule_id)
        self.assertEqual(log3.lead_id.user_id, self.user_a, 'fallback on connection default')

    def test_03_capi_events_on_stage_won_lost(self):
        stage_qualified = self.env['crm.stage'].create({'name': 'Qualified (test)', 'sequence': 50})
        won_stage = self.env['crm.stage'].search([('is_won', '=', True)], limit=1)
        self.account.write({
            'capi_enabled': True, 'capi_dataset_id': 'DS1', 'capi_access_token': 'CAPI-TOKEN',
            'capi_mapping_ids': [(0, 0, {'trigger': 'stage', 'stage_id': stage_qualified.id, 'event_name': 'QualifiedLead'}),
                                 (0, 0, {'trigger': 'won', 'event_name': 'Converted'}),
                                 (0, 0, {'trigger': 'lost', 'event_name': 'Disqualified'})],
        })
        log = self.ingest(meta_lead('900100200', email='capi@example.com'))
        lead = log.lead_id
        Event = self.env['zivoit.meta.capi.event']
        lead.stage_id = stage_qualified
        lead.stage_id = stage_qualified   # no second event when stage unchanged
        self.assertEqual(Event.search([('lead_id', '=', lead.id)]).mapped('event_name'), ['QualifiedLead'])

        sent = []

        def send_conversion_events(client, dataset_id, token, events, test_event_code=None):
            sent.append((dataset_id, token, events))
            return {'events_received': len(events)}

        with self.mock_client(send_conversion_events=send_conversion_events):
            Event._cron_send()
            lead.stage_id = won_stage
            Event._cron_send()
        self.assertEqual([s[2][0]['event_name'] for s in sent], ['QualifiedLead', 'Converted'])
        payload = sent[0][2][0]
        self.assertEqual(sent[0][0], 'DS1')
        self.assertEqual(sent[0][1], 'CAPI-TOKEN')
        self.assertEqual(payload['user_data']['lead_id'], 900100200)
        self.assertEqual(payload['user_data']['em'], [sha256_normalized('capi@example.com')])
        self.assertEqual(payload['action_source'], 'system_generated')
        self.assertEqual(payload['custom_data']['event_source'], 'crm')
        self.assertEqual(lead.meta_capi_last_event, 'Converted')
        self.assertTrue(all(e.state == 'sent' for e in Event.search([('lead_id', '=', lead.id)])))

        lead2 = self.ingest(meta_lead('900100201', email='lost@example.com')).lead_id
        lead2.action_set_lost()
        self.assertEqual(Event.search([('lead_id', '=', lead2.id)]).event_name, 'Disqualified')
        json.dumps(payload)  # serialisable

    def test_04_capi_ignored_for_non_meta_leads(self):
        self.account.write({'capi_enabled': True, 'capi_dataset_id': 'DS1',
                            'capi_mapping_ids': [(0, 0, {'trigger': 'won', 'event_name': 'Converted'})]})
        lead = self.env['crm.lead'].create({'name': 'Website lead', 'type': 'opportunity'})
        lead.action_set_won()
        self.assertFalse(self.env['zivoit.meta.capi.event'].search([('lead_id', '=', lead.id)]))
