# -*- coding: utf-8 -*-
from datetime import timedelta

from odoo import fields
from odoo.tests import tagged

from odoo.addons.zivoit_meta_leads.models.meta_api import MetaApiError

from .common import MetaCommon, meta_lead


@tagged('post_install', '-at_install', 'zivoit_meta')
class TestMetaProcessing(MetaCommon):

    def test_01_lead_created_with_mapping_and_attribution(self):
        log = self.ingest(meta_lead(full_name='Ravi Kumar', email='Ravi.Kumar@Example.com',
                                    phone_number='+91 98765 11111', city='Hyderabad', budget='5-10 Lakhs'))
        self.assertEqual(log.state, 'done', log.error)
        lead = log.lead_id
        self.assertEqual(lead.contact_name, 'Ravi Kumar')
        self.assertEqual(lead.email_from, 'ravi.kumar@example.com')
        self.assertEqual(lead.city, 'Hyderabad')
        self.assertEqual(lead.name, 'Kitchen Quote - Ravi Kumar')
        self.assertEqual(lead.type, 'opportunity')
        self.assertEqual(lead.team_id, self.team)
        self.assertEqual(lead.user_id, self.user_a)
        self.assertEqual(lead.meta_campaign_name, 'Winter Campaign')
        self.assertEqual(lead.campaign_id.name, 'Winter Campaign')
        self.assertEqual(lead.source_id, self.env.ref('utm.utm_source_facebook'))
        self.assertEqual(lead.medium_id, self.env.ref('zivoit_meta_leads.utm_medium_paid_social'))
        self.assertEqual(lead.meta_platform, 'fb')
        self.assertIn('5-10 Lakhs', str(lead.description))          # unmapped -> answers table
        self.assertIn('What is your budget?', str(lead.meta_answers_html))
        self.assertTrue(lead.partner_id, 'contact must be created')
        self.assertTrue(lead.meta_response_seconds > 0)
        self.assertTrue(lead.activity_ids, 'follow-up activity scheduled')
        self.assertEqual(lead.meta_event_count, 1)
        self.assertEqual(self.form.lead_count, 1)

    def test_02_same_leadgen_id_is_never_duplicated(self):
        self.ingest(meta_lead('A1'))
        log2, created = self.Log._ingest(self.account, meta_lead('A1'), source='webhook')
        self.assertFalse(created)
        self.assertEqual(self.Log.search_count([('leadgen_id', '=', 'A1')]), 1)

    def test_03_first_last_name_and_country(self):
        self.form._sync_questions([{'key': 'first_name'}, {'key': 'last_name'}, {'key': 'country'},
                                   {'key': 'state'}])
        log = self.ingest(meta_lead('A2', first_name='Anita', last_name='Rao', email='anita@example.com',
                                    country='IN', state='Telangana'))
        lead = log.lead_id
        self.assertEqual(lead.contact_name, 'Anita Rao')
        self.assertEqual(lead.country_id, self.env.ref('base.in'))
        self.assertEqual(lead.state_id.name, 'Telangana')

    def test_04_instagram_source(self):
        log = self.ingest(meta_lead('IG1', platform='ig', email='ig@example.com'))
        self.assertEqual(log.lead_id.source_id, self.env.ref('zivoit_meta_leads.utm_source_instagram'))
        self.assertEqual(log.platform, 'ig')

    def test_05_duplicate_merge(self):
        first = self.ingest(meta_lead('D1', full_name='Kiran', email='kiran@example.com'))
        second = self.ingest(meta_lead('D2', full_name='Kiran', email='KIRAN@example.com', city='Pune'))
        self.assertEqual(second.state, 'merged')
        self.assertEqual(second.lead_id, first.lead_id)
        self.assertEqual(first.lead_id.city, 'Pune', 'empty field completed by merge')
        self.assertEqual(self.env['crm.lead'].search_count([('email_normalized', '=', 'kiran@example.com')]), 1)

    def test_06_duplicate_by_phone_create_policy(self):
        self.account.duplicate_policy = 'create'
        first = self.ingest(meta_lead('P1', full_name='Sam', phone_number='+91 90000 12345'))
        second = self.ingest(meta_lead('P2', full_name='Sam B', phone_number='090000 12345'))
        self.assertEqual(second.state, 'done')
        self.assertNotEqual(second.lead_id, first.lead_id)
        self.assertIn(self.env.ref('zivoit_meta_leads.crm_tag_meta_duplicate'), second.lead_id.tag_ids)

    def test_07_duplicate_skip_policy_and_window(self):
        self.account.duplicate_policy = 'skip'
        first = self.ingest(meta_lead('S1', email='skip@example.com'))
        second = self.ingest(meta_lead('S2', email='skip@example.com'))
        self.assertEqual(second.state, 'duplicate')
        # outside the window -> new lead
        first.lead_id.flush_recordset()
        self.env.cr.execute("UPDATE crm_lead SET create_date = %s WHERE id = %s",
                            (fields.Datetime.now() - timedelta(days=200), first.lead_id.id))
        self.env['crm.lead'].invalidate_model(['create_date'])
        third = self.ingest(meta_lead('S3', email='skip@example.com'))
        self.assertEqual(third.state, 'done')

    def test_08_disabled_form_is_skipped(self):
        self.form.sync_enabled = False
        log = self.ingest(meta_lead('X1'))
        self.assertEqual(log.state, 'skipped')
        self.assertFalse(log.lead_id)

    def test_09_webhook_event_fetches_lead_then_retries(self):
        calls = []

        def get_lead(client, leadgen_id, token):
            calls.append(token)
            if len(calls) == 1:
                raise MetaApiError('Temporary outage', retryable=True)
            return meta_lead(leadgen_id, email='hook@example.com')

        log, created = self.Log._ingest(self.account, {'leadgen_id': 'W1', 'page_id': 'PAGE1', 'form_id': 'FORM1',
                                                       'created_time': 1700000000}, source='webhook')
        self.assertTrue(created)
        self.assertEqual(log.page_id, self.page)
        with self.mock_client(get_lead=get_lead):
            log._process()
            self.assertEqual(log.state, 'pending')
            self.assertEqual(log.attempts, 1)
            self.assertTrue(log.next_retry_at)
            log.next_retry_at = fields.Datetime.now() - timedelta(minutes=1)
            self.Log._cron_process_queue()
        self.assertEqual(log.state, 'done', log.error)
        self.assertEqual(calls, ['PAGE-TOKEN', 'PAGE-TOKEN'], 'page token must be used')

    def test_10_non_retryable_error_fails_immediately(self):
        def get_lead(client, leadgen_id, token):
            raise MetaApiError('Invalid OAuth access token', code=190, retryable=False)

        log, _c = self.Log._ingest(self.account, {'leadgen_id': 'W2', 'page_id': 'PAGE1'}, source='webhook')
        with self.mock_client(get_lead=get_lead):
            log._process()
        self.assertEqual(log.state, 'failed')
        self.assertIn('OAuth', log.error)

    def test_11_max_attempts(self):
        self.account.max_attempts = 2

        def get_lead(client, leadgen_id, token):
            raise MetaApiError('Timeout')

        log, _c = self.Log._ingest(self.account, {'leadgen_id': 'W3', 'page_id': 'PAGE1'}, source='webhook')
        with self.mock_client(get_lead=get_lead):
            log._process()
            log._process()
        self.assertEqual(log.state, 'failed')
        self.assertEqual(log.attempts, 2)

    def test_12_unknown_form_is_created_and_learnt(self):
        log = self.ingest(meta_lead('U1', form_id='NEWFORM', full_name='New', email='new@example.com',
                                    favourite_colour='Blue'))
        self.assertEqual(log.state, 'done', log.error)
        self.assertEqual(log.form_id.form_id, 'NEWFORM')
        self.assertIn('favourite_colour', log.form_id.mapping_ids.mapped('meta_key'))

    def test_13_custom_field_mapping(self):
        line = self.form.mapping_ids.filtered(lambda m: m.meta_key == 'budget')
        line.write({'target': 'field', 'field_id': self.env.ref('crm.field_crm_lead__expected_revenue').id})
        log = self.ingest(meta_lead('M1', full_name='Rev', email='rev@example.com', budget='Rs 750,000'))
        self.assertEqual(log.lead_id.expected_revenue, 750000.0)

    def test_14_polling_is_incremental(self):
        leads = [meta_lead('PL1', email='p1@example.com'), meta_lead('PL2', email='p2@example.com')]

        def list_form_leads(client, form_id, token, since_ts=None, until_ts=None, max_pages=50):
            self.assertEqual(token, 'PAGE-TOKEN')
            return iter(leads)

        with self.mock_client(list_form_leads=list_form_leads):
            self.assertEqual(self.account._poll_leads(), 2)
            self.assertEqual(self.account._poll_leads(), 0, 'second poll creates nothing')
        self.Log._cron_process_queue()
        self.assertEqual(self.Log.search_count([('leadgen_id', 'in', ['PL1', 'PL2']), ('state', '=', 'done')]), 2)
        self.assertTrue(self.form.last_poll_ts)
        self.assertTrue(self.account.last_poll_at)

    def test_15_simulator_and_backfill_wizards(self):
        wiz = self.env['zivoit.meta.simulate.wizard'].create({'account_id': self.account.id, 'form_id': self.form.id})
        action = wiz.action_send()
        lead = self.env['crm.lead'].browse(action['res_id'])
        self.assertEqual(lead.contact_name, 'Priya Sharma')
        self.assertTrue(lead.meta_log_id.is_test)

        def list_form_leads(client, form_id, token, since_ts=None, until_ts=None, max_pages=50):
            self.assertTrue(since_ts < until_ts)
            return iter([meta_lead('BF1', email='bf@example.com')])

        backfill = self.env['zivoit.meta.backfill.wizard'].create({'account_id': self.account.id})
        with self.mock_client(list_form_leads=list_form_leads):
            backfill.action_import()
        log = self.Log.search([('leadgen_id', '=', 'BF1')])
        self.assertEqual(log.source, 'backfill')
        self.assertEqual(log.state, 'done')
        self.assertFalse(log.lead_id.meta_response_seconds, 'backfill leads do not skew speed-to-lead')

    def test_16_connection_buttons(self):
        def me(client, token):
            return {'id': '1', 'name': 'Zivo System User'}

        def debug_token(client, token):
            return {'is_valid': True, 'expires_at': 0, 'scopes': ['leads_retrieval', 'pages_show_list']}

        def list_pages(client, token):
            return [{'id': 'PAGE1', 'name': 'Zivo Interiors', 'access_token': 'NEW-PAGE-TOKEN'},
                    {'id': 'PAGE2', 'name': 'Zivo Realty', 'access_token': 'P2'}]

        def list_forms(client, page_id, token):
            return [{'id': 'F-%s' % page_id, 'name': 'Form of %s' % page_id, 'status': 'ACTIVE',
                     'questions': [{'key': 'email', 'label': 'Email', 'type': 'EMAIL'}]}]

        def subscribe_page(client, page_id, token):
            return {'success': True}

        with self.mock_client(me=me, debug_token=debug_token, list_pages=list_pages, list_forms=list_forms,
                              subscribe_page=subscribe_page):
            self.account.action_test_connection()
            self.assertEqual(self.account.state, 'connected')
            self.assertTrue(self.account.token_never_expires)
            self.assertIn('leads_retrieval', self.account.token_scopes)
            self.account.action_fetch_pages()
            self.assertEqual(self.account.page_count, 2)
            self.assertEqual(self.page.page_access_token, 'NEW-PAGE-TOKEN')
            form2 = self.env['zivoit.meta.form'].search([('form_id', '=', 'F-PAGE2')])
            self.assertEqual(form2.mapping_ids.field_id.name, 'email_from')
            self.account.action_subscribe_pages()
            self.assertTrue(all(self.account.page_ids.mapped('subscribed')))

    def test_17_token_check_cron(self):
        soon = int((fields.Datetime.now() + timedelta(days=3)).timestamp())

        def debug_token(client, token):
            return {'is_valid': True, 'expires_at': soon, 'scopes': []}

        with self.mock_client(debug_token=debug_token):
            self.env['zivoit.meta.account']._cron_check_tokens()
        self.assertTrue(self.account.token_expires_at)
        self.assertTrue(self.account.activity_ids.filtered(lambda a: 'expires' in (a.summary or '')))

    def test_18_purge_and_dashboard(self):
        log = self.ingest(meta_lead('DB1', email='db@example.com'))
        log.raw_payload = '{"x": 1}'
        self.env.cr.execute("UPDATE zivoit_meta_lead_log SET create_date = %s WHERE id = %s",
                            (fields.Datetime.now() - timedelta(days=120), log.id))
        self.Log.invalidate_model()
        self.Log._cron_purge_payloads()
        self.assertFalse(log.raw_payload)
        self.assertFalse(log.lead_data)
        self.ingest(meta_lead('DB2', email='db2@example.com'))
        data = self.env['zivoit.meta.account'].get_dashboard_data(30)
        self.assertGreaterEqual(data['kpi']['created'], 1)
        self.assertEqual(len(data['series']), 30)
        self.assertTrue(data['forms'])
        self.assertTrue(data['recent'])
