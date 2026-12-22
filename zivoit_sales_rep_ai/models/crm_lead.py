import logging
import re
from datetime import timedelta

import requests
from markupsafe import Markup, escape

from odoo import api, fields, models, _
from odoo.exceptions import UserError
from odoo.tools import email_normalize, html2plaintext

_logger = logging.getLogger(__name__)

FREE_MAIL = {'gmail.com', 'yahoo.com', 'yahoo.in', 'yahoo.co.in', 'hotmail.com', 'outlook.com', 'live.com',
             'icloud.com', 'aol.com', 'rediffmail.com', 'proton.me', 'protonmail.com'}
STOP_WORDS = re.compile(
    r"\b(unsubscribe|opt[- ]?out|remove me|stop (emailing|contacting|calling|mailing)|do not (contact|email|call)|"
    r"don'?t (contact|email|call) (me|us))\b|^\s*stop\W*$", re.I | re.M)


class SalesRepAnswer(models.Model):
    _name = 'sales.rep.answer'
    _description = 'Discovery answer'
    _order = 'sequence, id'

    lead_id = fields.Many2one('crm.lead', required=True, ondelete='cascade', index=True)
    question_id = fields.Many2one('sales.rep.question', required=True, ondelete='cascade')
    sequence = fields.Integer(related='question_id.sequence', store=True)
    value = fields.Char('Answer', required=True)

    _one_answer = models.Constraint('UNIQUE(lead_id, question_id)', 'This question already has an answer.')


class CrmLead(models.Model):
    _inherit = 'crm.lead'

    sr_service_id = fields.Many2one('sales.rep.service', 'Service wanted', tracking=True)
    sr_inbound = fields.Boolean('Contacted us first', copy=False)
    sr_signal = fields.Char('Why now', help="The event that suggests they need this service, for example a job post")
    sr_need = fields.Text('Requirement note', copy=False)
    sr_answer_ids = fields.One2many('sales.rep.answer', 'lead_id', 'Discovery answers')
    sr_score = fields.Integer('Fit score', copy=False, index=True)
    sr_reasons = fields.Text('Why this score', copy=False)
    sr_scored_at = fields.Datetime(copy=False)
    sr_first_reply_at = fields.Datetime('First reply', copy=False)
    sr_reply_minutes = fields.Integer('Minutes to first reply', compute='_compute_sr_reply_minutes', store=True, aggregator='avg')
    sr_callback_requested = fields.Boolean('Asked for a call', copy=False)
    sr_outreach_ids = fields.One2many('sales.rep.outreach', 'lead_id')
    sr_outreach_count = fields.Integer(compute='_compute_sr_counts')
    sr_conversation_ids = fields.One2many('sales.rep.conversation', 'lead_id')
    sr_conversation_count = fields.Integer(compute='_compute_sr_counts')

    @api.depends('sr_first_reply_at')
    def _compute_sr_reply_minutes(self):
        for lead in self:
            lead.sr_reply_minutes = max(0, int((lead.sr_first_reply_at - (lead.create_date or lead.sr_first_reply_at)
                                                ).total_seconds() // 60)) if lead.sr_first_reply_at else 0

    def _compute_sr_counts(self):
        for lead in self:
            lead.sr_outreach_count = len(lead.sr_outreach_ids)
            lead.sr_conversation_count = len(lead.sr_conversation_ids)

    # ------------------------------------------------------------------
    # Enquiries that arrive by web form or email
    # ------------------------------------------------------------------
    @api.model_create_multi
    def create(self, vals_list):
        leads = super().create(vals_list)
        # The website contact form creates leads as the public visitor.
        if self.env.user._is_public() and not self.env.context.get('sr_from_chat'):
            leads.sudo()._sr_mark_inbound(_("Website form"))
        return leads

    @api.model
    def message_new(self, msg_dict, custom_values=None):
        lead = super().message_new(msg_dict, custom_values=custom_values)
        lead.sudo()._sr_mark_inbound(_("Email received: %s", msg_dict.get('subject') or ''))
        return lead

    def message_update(self, msg_dict, update_vals=None):
        result = super().message_update(msg_dict, update_vals=update_vals)
        for lead in self.sudo():
            sender = email_normalize(msg_dict.get('email_from') or msg_dict.get('from') or '')
            if not sender or sender != email_normalize(lead.email_from or ''):
                continue
            open_outreach = lead.sr_outreach_ids.filtered(lambda o: o.state == 'sent')
            open_outreach.write({'state': 'replied', 'replied_at': fields.Datetime.now()})
            text = re.split(r"\n\s*(?:>|On .{5,120}wrote:|-----)", html2plaintext(msg_dict.get('body') or ''))[0]
            if STOP_WORDS.search(text):
                lead._sr_opt_out(_("Asked by email reply"))
        return result

    def _sr_mark_inbound(self, evidence):
        for lead in self:
            company = lead.company_id or self.env.company
            text = ' '.join(filter(None, [lead.name, html2plaintext(lead.description or '')]))
            lead.sr_inbound = True
            if not lead.sr_service_id:
                lead.sr_service_id = self.env['sales.rep.service']._match(text, company)
            self.env['sales.rep.permission']._log(company, 'email', 'allowed', 'asked', evidence, email=lead.email_from, lead=lead)

    def _sr_opt_out(self, evidence):
        for lead in self:
            company = lead.company_id or self.env.company
            self.env['sales.rep.permission']._log(
                company, 'all', 'denied', 'optout', evidence, email=lead.email_from, phone=lead.phone, lead=lead)
            lead.sr_callback_requested = False
            lead.sr_outreach_ids.filtered(lambda o: o.state in ('draft', 'to_approve', 'ready')).write({'state': 'cancelled'})
            lead.message_post(body=_("Do not contact: %s", evidence))

    # ------------------------------------------------------------------
    # Scoring: every point has a reason a person can read
    # ------------------------------------------------------------------
    def _sr_score_now(self):
        for lead in self:
            text = ' '.join(filter(None, [lead.name, lead.sr_signal, lead.sr_need, html2plaintext(lead.description or '')]))
            company = lead.company_id or self.env.company
            service = lead.sr_service_id or self.env['sales.rep.service']._match(text, company)
            email = email_normalize(lead.email_from or '')
            required = service.question_ids.filtered('required')
            answered = len(required & lead.sr_answer_ids.question_id)
            points = [
                (25, lead.sr_inbound, _("contacted us first")),
                (20, service, _("needs %s", service.name)),
                (15, lead.sr_signal, _("recent signal: %s", lead.sr_signal)),
                (10, email and email.split('@')[-1] not in FREE_MAIL, _("uses a company email")),
                (5, lead.phone, _("gave a phone number")),
                (15 * answered // max(len(required), 1), answered,
                 _("answered %(done)s of %(all)s key questions", done=answered, all=len(required))),
                (10, lead.sr_callback_requested or lead.calendar_event_ids, _("asked for a call or meeting")),
            ]
            hits = [(value, label) for value, test, label in points if test and value]
            lead.write({
                'sr_service_id': service.id, 'sr_scored_at': fields.Datetime.now(),
                'sr_score': sum(value for value, _label in hits),
                'sr_reasons': '\n'.join(f"+{value}  {label}" for value, label in hits) or _("No signals yet"),
            })

    def action_sr_score(self):
        self._sr_score_now()

    def _sr_reason_sentence(self):
        self.ensure_one()
        reasons = [line.split('  ', 1)[1] for line in (self.sr_reasons or '').splitlines() if '  ' in line]
        return ', '.join(reasons[:3]) or _("no strong signals yet")

    # ------------------------------------------------------------------
    # Buttons
    # ------------------------------------------------------------------
    def _sr_agent(self):
        agent = self.env['sales.rep.agent']._get_agent(self.company_id or self.env.company)
        if not agent:
            raise UserError(_("Set up your sales rep first, under Sales Rep AI > Settings."))
        return agent

    def _sr_open(self, record, name=None):
        return {'type': 'ir.actions.act_window', 'res_model': record._name, 'res_id': record.id,
                'view_mode': 'form', 'name': name or record.display_name}

    def action_sr_draft_email(self):
        self.ensure_one()
        return self._sr_open(self.env['sales.rep.outreach']._draft(self, 'email'))

    def action_sr_draft_linkedin(self):
        self.ensure_one()
        return self._sr_open(self.env['sales.rep.outreach']._draft(self, 'linkedin'))

    def action_sr_call_brief(self):
        self.ensure_one()
        return self._sr_open(self.env['sales.rep.outreach']._draft(self, 'human_call'))

    def action_sr_do_not_contact(self):
        self.ensure_one()
        if not (email_normalize(self.email_from or '') or self.phone):
            raise UserError(_("The lead has no email or phone to block."))
        self._sr_opt_out(_("Set by %s", self.env.user.name))

    def action_sr_outreach(self):
        self.ensure_one()
        return {'type': 'ir.actions.act_window', 'name': _("Outreach"), 'res_model': 'sales.rep.outreach',
                'view_mode': 'list,form', 'domain': [('lead_id', '=', self.id)], 'context': {'create': False}}

    def action_sr_conversations(self):
        self.ensure_one()
        return {'type': 'ir.actions.act_window', 'name': _("Conversations"), 'res_model': 'sales.rep.conversation',
                'view_mode': 'list,form', 'domain': [('lead_id', '=', self.id)], 'context': {'create': False}}

    def action_sr_ai_call(self):
        """Ask the voice platform to call a lead who requested it."""
        self.ensure_one()
        agent = self._sr_agent()
        self._sr_place_call(agent)
        return {'type': 'ir.actions.client', 'tag': 'display_notification', 'params': {
            'type': 'success', 'message': _("%(agent)s is calling %(lead)s.", agent=agent.name, lead=self.display_name)}}

    def _sr_place_call(self, agent):
        self.ensure_one()
        agent = agent.sudo()
        blocks = [m for level, m in self.env['sales.rep.gate']._check(agent, 'ai_call', self) if level == 'block']
        if blocks:
            raise UserError('\n'.join(blocks))
        if agent.voice_provider == 'none' or not (agent.voice_api_key and agent.voice_agent_ref):
            raise UserError(_("Connect a voice platform in the sales rep settings first."))
        phone = self._phone_format(number=self.phone, country=self.country_id, force_format='E164') or ''
        # Without Odoo's optional phone library the number comes back as typed.
        phone = ('+' + re.sub(r'\D', '', phone)) if phone.strip().startswith('+') else ''
        if not re.fullmatch(r"\+\d{8,15}", phone):
            raise UserError(_("Write the phone number with its country code, or set the lead's country."))
        details = {'customer_name': self.contact_name or '', 'company': self.partner_name or '',
                   'service': self.sr_service_id.name or '', 'opening': agent._speak(agent._disclosure()), 'lead_id': str(self.id)}
        if agent.voice_provider == 'bolna':
            url = 'https://api.bolna.ai/call'
            payload = {'agent_id': agent.voice_agent_ref, 'recipient_phone_number': phone, 'user_data': details}
            if agent.voice_number:
                payload['from_phone_number'] = agent.voice_number
        else:
            if not agent.voice_number:
                raise UserError(_("Retell AI needs a calling number in the settings."))
            url = 'https://api.retellai.com/v2/create-phone-call'
            payload = {'from_number': agent.voice_number, 'to_number': phone, 'override_agent_id': agent.voice_agent_ref,
                       'retell_llm_dynamic_variables': details}
        try:
            response = requests.post(url, json=payload, timeout=20,
                                     headers={'Authorization': f'Bearer {agent.voice_api_key}'})
            response.raise_for_status()
            data = response.json()
        except (requests.RequestException, ValueError) as error:
            status = getattr(getattr(error, 'response', None), 'status_code', None)
            _logger.warning("Sales Rep AI: call request failed (%s, HTTP %s)", type(error).__name__, status)
            raise UserError(_("The voice platform did not accept the call (%s).", status or type(error).__name__)) from error
        self.env['sales.rep.conversation'].sudo().create({
            'agent_id': agent.id, 'company_id': agent.company_id.id, 'channel': 'phone', 'lead_id': self.id,
            'direction': 'out', 'external_id': data.get('execution_id') or data.get('call_id')})
        self.sudo().write({'sr_callback_requested': False,
                           'sr_first_reply_at': self.sr_first_reply_at or fields.Datetime.now()})
        self.message_post(body=_("%s placed the call this contact asked for.", agent.name))

    # ------------------------------------------------------------------
    # Proposal from discovery answers and the rate card
    # ------------------------------------------------------------------
    def _sr_effort(self):
        """(low, high, missing questions) in hours."""
        self.ensure_one()
        service = self.sr_service_id
        low, high, missing = service.base_hours_min, service.base_hours_max, []
        answers = {a.question_id: a.value for a in self.sr_answer_ids}
        for question in service.question_ids:
            value = answers.get(question)
            if value is None:
                if question.required:
                    missing.append(question.name)
                continue
            units = 0.0
            if question.kind == 'number':
                units = float(question._clean(value)[0] or 0)
            elif question.kind == 'yesno':
                units = 1.0 if value == 'Yes' else 0.0
            low += units * question.hours_low
            high += units * question.hours_high
        return low, max(low, high), missing

    def action_sr_proposal(self):
        self.ensure_one()
        service = self.sr_service_id
        if not service:
            raise UserError(_("Choose the service the client wants first."))
        low, high, missing = self._sr_effort()
        if missing:
            raise UserError(_("These answers are still needed:\n- %s", '\n- '.join(missing)))
        if not service.hourly_rate or not high:
            raise UserError(_("Set the hourly rate and effort for %s on its rate card first.", service.name))
        if not self.partner_id:
            self._handle_partner_assignment(create_missing=True)
        if not self.partner_id:
            raise UserError(_("Add the client's name or company to the lead first."))
        if self.type == 'lead':
            self.convert_opportunity(self.partner_id)
        company = self.company_id or self.env.company
        product = self.env.ref('zivoit_sales_rep_ai.product_service_hour', raise_if_not_found=False)
        if not product:
            product = self.env['product.product'].sudo().create({
                'name': _("Professional services"), 'type': 'service', 'list_price': 0.0,
                'uom_id': self.env.ref('uom.product_uom_hour').id, 'taxes_id': [(5, 0, 0)]})
            self.env['ir.model.data'].sudo().create({
                'module': 'zivoit_sales_rep_ai', 'name': 'product_service_hour', 'model': 'product.product',
                'res_id': product.id, 'noupdate': True})
        capacity = service._capacity()
        needs = Markup('').join(Markup('<li>%s <b>%s</b></li>') % (a.question_id.name, a.value) for a in self.sr_answer_ids)
        note = Markup('<h3>%s</h3><p>%s</p><ul>%s</ul>') % (_("What you told us"), self.sr_need or '', needs)
        proof = self.env['sales.rep.proof']._best(company, service, ' '.join([self.name or '', self.sr_need or '']))
        if proof:
            note += Markup('<h3>%s</h3><p>%s</p>') % (_("Relevant experience"), proof._sentence())
        order = self.env['sale.order'].with_company(company).create({
            'partner_id': self.partner_id.id, 'opportunity_id': self.id, 'company_id': company.id,
            'team_id': self.team_id.id, 'user_id': self.user_id.id or self.env.uid, 'note': note,
        })
        rate = service.currency_id._convert(service.hourly_rate, order.currency_id, company, fields.Date.context_today(self))
        self.env['sale.order.line'].create({
            'order_id': order.id, 'product_id': product.id,
            'name': f"{service.name}\n{service.summary or ''}", 'product_uom_qty': high, 'price_unit': rate})
        order.message_post(body=Markup('<b>%s</b><br/>%s<br/>%s') % (
            _("Draft by Sales Rep AI. Review before sending."),
            _("Estimated effort: %(low)s to %(high)s hours. The quotation uses the high figure.", low=round(low), high=round(high)),
            capacity['text']))
        action = self._sr_open(order, _("Proposal draft"))
        return action

    # ------------------------------------------------------------------
    # Scheduled work
    # ------------------------------------------------------------------
    @api.model
    def _sr_cron_new_leads(self):
        """Every few minutes: score new leads, answer enquiries, make requested calls."""
        for agent in self.env['sales.rep.agent'].search([]):
            scope = [('company_id', 'in', [agent.company_id.id, False]), ('won_status', '=', 'pending')]
            for lead in self.search(scope + [('sr_scored_at', '=', False)], limit=100, order='id desc'):
                lead._sr_score_now()
            recent = fields.Datetime.now() - timedelta(days=2)
            if agent.auto_reply_inbound:
                for lead in self.search(scope + [('sr_inbound', '=', True), ('sr_first_reply_at', '=', False),
                                                 ('email_normalized', '!=', False), ('create_date', '>=', recent)], limit=30):
                    self.env['sales.rep.outreach']._instant_reply(lead, agent)
            if agent.auto_callback and agent.voice_provider != 'none':
                for lead in self.search(scope + [('sr_callback_requested', '=', True)], limit=10):
                    try:
                        with self.env.cr.savepoint():
                            lead._sr_place_call(agent)
                    except UserError as error:
                        _logger.info("Sales Rep AI: call-back for lead %s waits: %s", lead.id, error)
