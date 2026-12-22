import json
from datetime import timedelta
from unittest.mock import MagicMock, patch

from odoo import fields
from odoo.addons.mail.tests.common import MailCommon
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import HttpCase, tagged

from .common import SalesRepCommon

GATE = 'odoo.addons.zivoit_sales_rep_ai.models.gate.SalesRepGate._calling_hours'
LLM = 'odoo.addons.zivoit_sales_rep_ai.models.llm.SalesRepLlm._complete'


@tagged('post_install', '-at_install')
class TestSalesRep(SalesRepCommon, MailCommon):

    def _blocks(self, lead, channel, text=''):
        return [m for level, m in self.env['sales.rep.gate']._check(self.agent, channel, lead, text) if level == 'block']

    # ---------------------------------------------------------- rules gate
    def test_gate_country_and_permission(self):
        self.assertFalse(self._blocks(self._lead(), 'email'))
        german = self._lead(country_id=self.de.id, email_from='a@firma.example', phone=False)
        self.assertTrue(self._blocks(german, 'email'), "EU email needs permission")
        self.env['sales.rep.permission']._log(self.env.company, 'email', 'allowed', 'consent', 'Form 12', email='a@firma.example')
        self.assertFalse(self._blocks(german, 'email'))
        self.assertTrue(self._blocks(self._lead(country_id=False), 'email'), "country unknown")
        self.assertTrue(self._blocks(self._lead(country_id=self.env.ref('base.ae').id), 'email'), "no rule for the country")

    def test_gate_ai_call_needs_request(self):
        lead = self._lead()
        with patch(GATE, return_value=True):
            self.assertTrue(self._blocks(lead, 'ai_call'))
            self.assertFalse(self._blocks(lead, 'human_call'))
            log = self.env['sales.rep.permission']._log
            log(self.env.company, 'ai_call', 'allowed', 'asked', 'Chat', phone='+12015550123')
            self.assertFalse(self._blocks(lead, 'ai_call'))
            old = self.env['sales.rep.permission'].search([('channel', '=', 'ai_call')], limit=1)
            old.sudo().valid_until = fields.Date.today() - timedelta(days=1)
            self.assertTrue(self._blocks(lead, 'ai_call'), "expired permission")
        with patch(GATE, return_value=False):
            log(self.env.company, 'ai_call', 'allowed', 'asked', 'Chat', phone='+12015550123')
            self.assertTrue(self._blocks(lead, 'ai_call'), "outside hours")

    def test_opt_out_stops_every_channel(self):
        lead = self._lead()
        draft = self.env['sales.rep.outreach']._draft(lead, 'email')
        lead._sr_opt_out('Asked')
        self.assertEqual(draft.state, 'cancelled')
        for channel in ('email', 'human_call', 'linkedin', 'ai_call'):
            self.assertTrue(self._blocks(lead, channel), channel)
        twin = self._lead(email_from='DANA@acme.example', phone=False)
        self.assertTrue(self._blocks(twin, 'email'), "same address on another lead")

    def test_permissions_are_append_only(self):
        entry = self.env['sales.rep.permission'].with_user(self.owner).create({
            'email': 'x@y.example', 'channel': 'email', 'status': 'denied', 'basis': 'optout'})
        with self.assertRaises(AccessError):
            entry.write({'status': 'allowed'})
        with self.assertRaises(AccessError):
            entry.unlink()
        with self.assertRaises(ValidationError):
            self.env['sales.rep.permission'].create({'email': 'x@y.example', 'channel': 'email', 'status': 'allowed', 'basis': 'asked'})

    def test_gate_text(self):
        lead = self._lead()
        for bad in ('Only $4,999 for you', 'It costs Rs 50000', 'around 5 lakhs', 'We guarantee results', 'A 10% discount',
                    'Like our work for Dynolt Technologies'):
            self.assertTrue(self._blocks(lead, 'email', bad), bad)
        self.odoo.price_note = 'Projects start at $5,000'
        self.assertFalse(self._blocks(lead, 'email', 'Projects start at $5,000'))
        self.assertTrue(self._blocks(lead, 'email', 'Projects start at $5'))

    def test_daily_limit(self):
        self.agent.daily_email_limit = 0
        self.assertTrue(self._blocks(self._lead(), 'email'))

    # ---------------------------------------------------------- outreach
    def test_approval_flow(self):
        lead = self._lead(sr_signal='You posted a job for an Odoo developer')
        outreach = self.env['sales.rep.outreach'].with_user(self.owner)._draft(lead.with_user(self.owner), 'email')
        self.assertIn('job for an Odoo developer', outreach.body)
        outreach.action_submit()
        with self.assertRaises(AccessError):
            outreach.with_user(self.rep).sudo(False).action_approve()
        with self.assertRaises(AccessError):
            outreach.write({'state': 'sent'})
        with self.mock_mail_gateway():
            outreach.action_approve()
        self.assertEqual(outreach.state, 'sent', outreach.failure)
        self.assertEqual(outreach.approved_by, self.owner)
        self.assertEqual(len(self._mails), 1)
        self.assertIn('/sales_rep/stop/', self._mails[0]['body'])
        self.assertIn('List-Unsubscribe', str(self._mails[0]['headers']))
        with self.assertRaises(UserError):
            outreach.write({'body': 'changed'})

    def test_edit_cancels_approval(self):
        lead = self._lead(contact_name='Sam')
        note = self.env['sales.rep.outreach'].with_user(self.owner)._draft(lead.with_user(self.owner), 'linkedin')
        note.action_approve()
        self.assertEqual(note.state, 'ready')
        note.write({'body': 'Something else'})
        self.assertEqual(note.state, 'draft')
        self.assertFalse(note.approved_by)

    def test_blocked_message_cannot_be_approved(self):
        outreach = self.env['sales.rep.outreach'].with_user(self.owner)._draft(self._lead().with_user(self.owner), 'email')
        outreach.write({'body': 'We guarantee a go-live for $999'})
        self.assertTrue(outreach.gate_blocked)
        with self.mock_mail_gateway(), self.assertRaises(UserError):
            outreach.action_approve()
        self.assertFalse(self._mails)

    def test_unapproved_project_is_never_used(self):
        proof = self.env['sales.rep.proof'].search([('client_name', '=', 'Dynolt Technologies')])
        self.assertFalse(proof.approved or proof.can_name_client)
        lead = self._lead()
        self.assertFalse(self.env['sales.rep.outreach']._compose(self.agent, lead, 'email', 'first')['proof_id'])
        proof.approved = True
        vals = self.env['sales.rep.outreach']._compose(self.agent, lead, 'email', 'first')
        self.assertEqual(vals['proof_id'], proof.id)
        self.assertNotIn('Dynolt', vals['body'])
        self.assertIn('one client', vals['body'])

    def test_reply_and_stop_by_email(self):
        lead = self._lead()
        outreach = self.env['sales.rep.outreach']._draft(lead, 'email')
        outreach.sudo().write({'state': 'sent', 'sent_at': fields.Datetime.now()})
        lead.message_update({'email_from': 'Dana <dana@acme.example>', 'body': '<p>Interesting, call me.</p><p>On Mon, Zivi wrote:<br/>Stop emails from us</p>'})
        self.assertEqual(outreach.state, 'replied')
        self.assertFalse(self._blocks(lead, 'email'))
        lead.message_update({'email_from': 'dana@acme.example', 'body': 'Please unsubscribe me'})
        self.assertTrue(self._blocks(lead, 'email'))

    def test_followups_need_approval_and_stop(self):
        lead = self._lead()
        first = self.env['sales.rep.outreach']._draft(lead, 'email')
        first.sudo().write({'state': 'sent', 'sent_at': fields.Datetime.now() - timedelta(days=5)})
        self.env['sales.rep.outreach']._cron_followups()
        self.env['sales.rep.outreach']._cron_followups()
        follow = lead.sr_outreach_ids.filtered(lambda o: o.kind == 'followup')
        self.assertEqual(len(follow), 1)
        self.assertEqual(follow.state, 'to_approve')

    def test_instant_reply_only_to_inbound(self):
        self.agent.auto_reply_inbound = True
        cold = self._lead(email_from='cold@acme.example')
        warm = self._lead(email_from='warm@acme.example')
        warm._sr_mark_inbound('Website form')
        with self.mock_mail_gateway():
            self.env['crm.lead']._sr_cron_new_leads()
            self.env['crm.lead']._sr_cron_new_leads()
        to_leads = [m for m in self._mails if 'acme.example' in str(m['email_to'])]
        self.assertEqual(len(to_leads), 1)
        self.assertIn('AI assistant', to_leads[0]['body'])
        self.assertTrue(warm.sr_first_reply_at)
        self.assertFalse(cold.sr_first_reply_at)
        self.assertGreater(warm.sr_score, cold.sr_score)

    # ---------------------------------------------------------- front desk
    def _chat(self):
        return self.env['sales.rep.conversation'].create({'agent_id': self.agent.id, 'company_id': self.env.company.id})

    def test_full_conversation_books_meeting(self):
        chat = self._chat()
        self.assertIn('AI assistant', chat._start()['text'])
        reply = chat._receive('We need Odoo for our company')
        self.assertIn('What do you use today', reply['text'])
        reply = chat._receive('Are you an official Odoo partner?')
        self.assertIn('Ready level', reply['text'])
        self.assertIn('What do you use today', reply['text'], "returns to its question")
        chat._receive('Tally and Excel')
        self.assertIn('number', chat._receive('quite a few')['text'])
        for text in ('about 40', 'sales and stock', 'yes', 'April'):
            reply = chat._receive(text)
        self.assertIn('name', reply['text'])
        chat._receive("I'm Ravi Kumar from Deccan Traders")
        self.assertEqual(chat.step, 'email')
        self.assertIn("doesn't look like", chat._receive('ravi')['text'])
        chat._receive('ravi@deccan.example')
        lead = chat.lead_id
        self.assertEqual((lead.contact_name, lead.partner_name), ('Ravi Kumar', 'Deccan Traders'))
        self.assertEqual(len(lead.sr_answer_ids), 5)
        reply = chat._receive('+91 98480 12345')
        self.assertEqual(chat.step, 'slot')
        with self.mock_mail_gateway():
            reply = chat._receive('the first one')
        self.assertIn('Booked', reply['text'])
        event = self.env['calendar.event'].search([('opportunity_id', '=', lead.id)])
        self.assertEqual(len(event), 1)
        self.assertNotIn(event.start, self.agent._free_slots(count=20))
        self.assertGreaterEqual(lead.sr_score, 70)
        with patch(GATE, return_value=True):
            self.assertTrue(self._blocks(lead, 'ai_call'), "gave a number but did not ask the AI to call")

    def test_callback_request_is_recorded(self):
        chat = self._chat()
        chat._receive('Please call me')
        for text in ('Asha', 'asha@x.example', '+91 98480 55555'):
            chat._receive(text)
        self.assertTrue(chat.lead_id.sr_callback_requested)
        with patch(GATE, return_value=True):
            self.assertFalse(self._blocks(chat.lead_id, 'ai_call'))

    def test_admits_being_ai(self):
        self.assertIn('AI', self._chat()._receive('are you a real person?')['text'])

    def test_slot_taken_twice(self):
        slot = self.agent._free_slots()[0]
        with self.mock_mail_gateway():
            self.assertTrue(self.agent._book(self._lead(), slot))
            self.assertFalse(self.agent._book(self._lead(email_from='b@b.example'), slot))

    def test_hears_company_name(self):
        self.assertEqual(self.agent._hear('tell me about zero it please'), 'tell me about ZivoIT please')
        self.assertIn('Zee-vo', self.agent._speak('ZivoIT can help'))

    # ---------------------------------------------------------- AI model checks
    def test_model_cannot_add_facts(self):
        self.agent.sudo().write({'ai_provider': 'anthropic', 'ai_model': 'm', 'ai_api_key': 'k'})
        ask = lambda: self.env['sales.rep.knowledge']._answer(self.agent, 'How big is your team?')['text']
        with patch(LLM, return_value='We are 23 people in India.'):
            self.assertEqual(ask(), 'We are 23 people in India.')
        for bad in ('We are 230 people in India.', 'We are 23 people, the best team.', 'We are 23 people and work with Google.'):
            with patch(LLM, return_value=bad):
                self.assertEqual(ask(), 'We have a team of 23 people in India.', bad)

    # ---------------------------------------------------------- proposal
    def test_proposal(self):
        lead = self._lead()
        with self.assertRaises(UserError):
            lead.action_sr_proposal()
        for question, value in zip(self.odoo.question_ids, ('Tally', '40', 'Sales', 'Yes', 'April')):
            self.env['sales.rep.answer'].create({'lead_id': lead.id, 'question_id': question.id, 'value': value})
        with self.assertRaises(UserError):
            lead.action_sr_proposal()
        self.odoo.hourly_rate = 25
        self.assertEqual(lead._sr_effort()[:2], (180.0, 340.0))
        order = self.env['sale.order'].browse(lead.action_sr_proposal()['res_id'])
        self.assertEqual(order.state, 'draft')
        self.assertEqual(order.order_line.product_uom_qty, 340)
        self.assertEqual(order.amount_untaxed, 8500)
        self.assertEqual(order.opportunity_id, lead)

    def test_capacity(self):
        self.assertFalse(self.odoo._capacity()['known'])
        self.odoo.staff_ids = self.owner | self.rep
        project = self.env['project.project'].create({'name': 'P'})
        self.env['project.task'].create({'name': 'T', 'project_id': project.id, 'user_ids': [(6, 0, [self.rep.id])], 'allocated_hours': 120})
        capacity = self.odoo._capacity()
        self.assertEqual(capacity['hours'], 120)
        self.assertGreaterEqual((capacity['start'] - fields.Date.today()).days, 13)

    # ---------------------------------------------------------- console
    def test_console_questions(self):
        console = self.env['sales.rep.console'].with_user(self.owner)
        lead = self._lead(partner_name='Kaveri Foods', sr_signal='New tender for ERP')
        lead._sr_score_now()
        reply = console.ask('What new leads came in today?')
        self.assertIn('Kaveri Foods', str(reply['cards']))
        self.assertIn('New tender for ERP', console.ask('why did you pick Kaveri Foods?')['say'])
        draft = console.ask('draft an email to Kaveri Foods', reply['context'])
        self.assertEqual(draft['cards'][0]['state'], 'to_approve')
        long_body = draft['cards'][0]['body']
        short = console.ask('make it shorter', draft['context'])
        self.assertLess(len(short['cards'][0]['body']), len(long_body))
        with self.mock_mail_gateway():
            self.assertIn('press Approve', console.ask('approve it')['say'])
        self.assertFalse(self._mails, "a spoken word never sends")
        self.assertIn('contacted nobody', console.ask('whom did you approach today?')['say'])
        for text in ('brief me', 'who replied this week', 'meetings', 'when can we start', 'any tenders',
                     'which questions could you not answer', 'best lead', 'write a linkedin note to Kaveri Foods',
                     'prepare a call brief for Kaveri Foods', 'purple elephants', ''):
            self.assertTrue(console.ask(text)['say'], text)
        self.assertTrue(console.get_state()['tiles'])

    def test_console_respects_access(self):
        self._lead(partner_name='Secret Corp')
        reply = self.env['sales.rep.console'].with_user(self.rep).ask('new leads today')
        self.assertNotIn('Secret Corp', str(reply))
        with self.assertRaises(AccessError):
            self.agent.with_user(self.owner).read(['ai_api_key'])

    # ---------------------------------------------------------- phone
    def test_place_call(self):
        self.agent.sudo().write({'voice_provider': 'bolna', 'voice_agent_ref': 'abc', 'voice_api_key': 'k'})
        lead = self._lead()
        with patch(GATE, return_value=True), patch('requests.post') as post, self.assertRaises(UserError):
            lead.action_sr_ai_call()
        post.assert_not_called()
        self.env['sales.rep.permission']._log(self.env.company, 'ai_call', 'allowed', 'asked', 'Chat', phone=lead.phone)
        response = MagicMock(json=lambda: {'execution_id': 'e1', 'status': 'queued'})
        with patch(GATE, return_value=True), patch('requests.post', return_value=response) as post:
            lead.action_sr_ai_call()
        self.assertEqual(post.call_args.args[0], 'https://api.bolna.ai/call')
        self.assertEqual(post.call_args.kwargs['json']['recipient_phone_number'], '+12015550123')
        self.assertIn('AI assistant', post.call_args.kwargs['json']['user_data']['opening'])
        self.assertEqual(lead.sr_conversation_ids.external_id, 'e1')

    # ---------------------------------------------------------- signals
    def test_feed(self):
        rss = b'''<?xml version="1.0"?><!DOCTYPE r [<!ENTITY x SYSTEM "file:///etc/passwd">]><rss><channel>
        <item><title>Tender: ERP implementation for city works</title><link>https://t.example/1</link><description>&lt;b&gt;ERP system&lt;/b&gt; &x;</description><pubDate>Mon, 21 Dec 2026 10:00:00 GMT</pubDate></item>
        <item><title>Road repair</title><link>https://t.example/2</link></item>
        <item><title>ERP system bad link</title><link>javascript:alert(1)</link></item></channel></rss>'''
        feed = self.env['sales.rep.feed'].create({'name': 'T', 'url': 'https://t.example/rss'})
        with patch.object(type(feed), '_fetch', return_value=rss):
            self.assertEqual(feed._run(), 1)
            self.assertEqual(feed._run(), 0, "no duplicates")
        signal = self.env['sales.rep.signal'].search([('feed_id', '=', feed.id)])
        self.assertNotIn('root:', signal.summary)
        self.assertEqual(signal.service_id, self.odoo)
        signal.action_create_lead()
        self.assertTrue(signal.lead_id.sr_score)
        with self.assertRaises(UserError):
            feed._fetch('http://127.0.0.1:8069/')


@tagged('post_install', '-at_install')
class TestSalesRepHttp(HttpCase, SalesRepCommon):

    def _rpc(self, url, **params):
        return self.url_open(url, data=json.dumps({'jsonrpc': '2.0', 'params': params}),
                             headers={'Content-Type': 'application/json'}).json()['result']

    def test_website_chat(self):
        page = self.url_open('/').text
        self.assertIn('id="zsr_widget"', page)
        started = self._rpc('/sales_rep/chat/start')
        self.assertIn('AI assistant', started['text'])
        reply = self._rpc('/sales_rep/chat/message', token=started['token'], text='Where are you based?')
        self.assertIn('Hyderabad', reply['text'])
        self.assertIn('error', self._rpc('/sales_rep/chat/message', token='wrong', text='hi'))
        self.agent.widget_enabled = False
        self.assertIn('error', self._rpc('/sales_rep/chat/start'))

    def test_stop_link_needs_a_press(self):
        lead = self._lead()
        outreach = self.env['sales.rep.outreach']._draft(lead, 'email')
        url = f'/sales_rep/stop/{outreach.sudo().token}'
        lookup = lambda: self.env['sales.rep.permission']._lookup(self.env.company, 'email', lead.email_from).status
        self.assertEqual(self.url_open(url).status_code, 200)
        self.assertNotEqual(lookup(), 'denied', "opening the link alone must not opt out")
        self.assertEqual(self.url_open(url, data={'List-Unsubscribe': 'One-Click'}).status_code, 200)
        self.assertEqual(lookup(), 'denied')

    def test_voice_endpoints(self):
        self.agent.sudo().voice_provider = 'retell'
        root = f'/sales_rep/voice/{self.agent.sudo().voice_token}'
        post = lambda path, data: self.url_open(path, data=json.dumps(data), headers={'Content-Type': 'application/json'})
        self.assertEqual(post('/sales_rep/voice/nope/answer', {}).status_code, 404)
        self.assertIn('Hyderabad', post(f'{root}/answer', {'args': {'question': 'Where are you based?'}}).json()['result'])
        slots = post(f'{root}/slots', {}).json()['result']
        booked = post(f'{root}/book', {'args': {'slot': slots[0]['slot'], 'email': 'c@call.example', 'name': 'Caller', 'phone': '+919848011111'}})
        self.assertIn('Booked', booked.json()['result'])
        self.assertIn('not free', post(f'{root}/book', {'args': {'slot': '2020-01-01 03:00:00', 'email': 'c@c.example'}}).json()['result'])
        call = {'event': 'call_ended', 'call': {'call_id': 'c1', 'direction': 'inbound', 'from_number': '+919848022222',
                                                'transcript': 'Agent: Hello\nUser: We want Odoo\nUser: thanks'}}
        post(f'{root}/ended', call)
        post(f'{root}/ended', call)
        saved = self.env['sales.rep.conversation'].search([('external_id', '=', 'c1')])
        self.assertEqual(len(saved), 1)
        self.assertEqual(saved.lead_id.sr_service_id, self.odoo)
        self.assertEqual(self.env['crm.lead'].search_count([('phone', 'like', '22222')]), 1)
