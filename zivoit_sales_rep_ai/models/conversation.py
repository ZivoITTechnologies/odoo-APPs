import json
import re
import secrets

from markupsafe import Markup

from odoo import api, fields, models, _
from odoo.tools import email_normalize

HUMAN = re.compile(r"\b(human|real person|a person|someone|agent|representative|sales ?(man|person|team)|call me|call back|callback|talk to (you|somebody))\b", re.I)
MEET = re.compile(r"\b(meeting|appointment|book|schedule|demo|slot|call me)\b", re.I)
SKIP = re.compile(r"^\s*(skip|not sure|don'?t know|no idea|later|pass|next)\W*$", re.I)
QUESTION = re.compile(r"\?\s*$|^\s*(what|which|who|when|where|why|how|do|does|did|can|could|are|is|will|would|have|has|tell me)\b", re.I)
YES = re.compile(r"\b(yes|yeah|yep|sure|ok|okay|please|go ahead|haan)\b", re.I)
NO = re.compile(r"\b(no|nope|not|don'?t|nahi)\b", re.I)
AI_ASK = re.compile(r"\b(are|r) (you|u) (an? )?(ai|bot|robot|human|real|machine)\b|\bam i (talking|speaking) (to|with)\b", re.I)
STOP = re.compile(r"\b(don'?t|do not|stop) (contact|call|email)(ing)?\b|\bunsubscribe\b", re.I)


class SalesRepConversation(models.Model):
    _name = 'sales.rep.conversation'
    _description = 'Front desk conversation'
    _order = 'id desc'

    name = fields.Char(compute='_compute_name')
    agent_id = fields.Many2one('sales.rep.agent', required=True, ondelete='cascade')
    company_id = fields.Many2one('res.company', required=True)
    channel = fields.Selection([('web', 'Website'), ('phone', 'Phone')], default='web', required=True)
    direction = fields.Selection([('in', 'Incoming'), ('out', 'Outgoing')], default='in', required=True)
    lead_id = fields.Many2one('crm.lead', ondelete='set null', index=True)
    message_ids = fields.One2many('sales.rep.message', 'conversation_id')
    message_count = fields.Integer(compute='_compute_name')
    unknown_count = fields.Integer('Questions it could not answer', copy=False)
    transcript = fields.Text()
    service_id = fields.Many2one('sales.rep.service')
    question_id = fields.Many2one('sales.rep.question', 'Waiting for')
    step = fields.Selection([
        ('open', 'Talking'), ('discovery', 'Asking questions'), ('name', 'Asking name'), ('email', 'Asking email'),
        ('phone', 'Asking phone'), ('slot', 'Offering times'), ('done', 'Finished'),
    ], default='open', required=True)
    data = fields.Json(default=dict)
    token = fields.Char(copy=False, index=True, groups='base.group_system', default=lambda s: secrets.token_urlsafe(32))
    visitor_key = fields.Char(index=True, groups='base.group_system')
    external_id = fields.Char(index=True, copy=False)

    _external_unique = models.UniqueIndex("(external_id) WHERE external_id IS NOT NULL")

    @api.depends('lead_id', 'message_ids')
    def _compute_name(self):
        for rec in self:
            who = rec.lead_id.partner_name or rec.lead_id.contact_name or _("Visitor")
            rec.name = f"{dict(self._fields['channel'].selection).get(rec.channel)}: {who}"
            rec.message_count = len(rec.message_ids)

    # ------------------------------------------------------------------
    # Talking
    # ------------------------------------------------------------------
    def _say(self, text, chips=None, known=True):
        self.ensure_one()
        self.env['sales.rep.message'].create({
            'conversation_id': self.id, 'author': 'agent', 'body': text, 'known': known})
        return {'text': text, 'speak': self.agent_id._speak(text), 'chips': chips or [], 'done': self.step == 'done'}

    def _start(self):
        self.ensure_one()
        services = self.env['sales.rep.service'].search([('company_id', 'in', [self.company_id.id, False])], limit=4)
        return self._say(self.agent_id._disclosure(), services.mapped('name') + [_("Talk to a person")])

    def _receive(self, text, spoken=False):
        """Handle one visitor message and return the reply."""
        self.ensure_one()
        agent = self.agent_id
        text = (text or '').strip()[:1000]
        if spoken:
            text = agent._hear(text)
        self.env['sales.rep.message'].create({'conversation_id': self.id, 'author': 'visitor', 'body': text})
        if not text:
            return self._say(_("Sorry, I didn't catch that. Could you say it again?"))
        if AI_ASK.search(text):
            return self._say(_("I'm an AI assistant for %s. I can answer questions and arrange a call with a person.",
                               agent.business_name), [_("Talk to a person")])
        if STOP.search(text):
            if self.lead_id:
                self.lead_id._sr_opt_out(_("Asked in website chat"))
            self.step = 'done'
            return self._say(_("Understood. We won't contact you."))

        if self.step in ('name', 'email', 'phone', 'slot'):
            if QUESTION.search(text) and self.step != 'slot' and '@' not in text:
                answer = self._answer(text)
                return self._say(f"{answer['text']} {self._prompt()}", known=answer['known'])
            return getattr(self, f'_step_{self.step}')(text)

        if HUMAN.search(text) or MEET.search(text):
            self.data = dict(self.data or {}, callback=bool(re.search(r"\bcall\b", text, re.I)))
            return self._ask_contact(_("Of course."))

        if self.step == 'discovery' and self.question_id and not QUESTION.search(text):
            return self._step_discovery(text)

        answer = self._answer(text)
        service = self.env['sales.rep.service']._match(text, self.company_id)
        if service and self.step == 'open':
            self.service_id = service
            if QUESTION.search(text) and re.search(r"\?|^\s*(what|which|how|who|when|why|where|do|does|can)\b", text, re.I):
                lead_in = answer['text']
            else:
                lead_in = _("We can help with %s.", service.name)
            return self._next_question(lead_in, known=answer['known'] or not QUESTION.search(text))
        if self.step == 'discovery':
            return self._say(f"{answer['text']} {self._prompt()}", self._question_chips(), known=answer['known'])
        chips = [] if answer['known'] else [_("Talk to a person")]
        if not answer['known'] and not QUESTION.search(text):
            services = self.env['sales.rep.service'].search([('company_id', 'in', [self.company_id.id, False])], limit=4)
            return self._say(_("Thanks. Which of these is closest to what you need?"), services.mapped('name') + chips)
        return self._say(answer['text'], chips, known=answer['known'])

    def _answer(self, text):
        answer = self.env['sales.rep.knowledge']._answer(self.agent_id, text, self.service_id)
        if not answer['known']:
            self.unknown_count += 1
        return answer

    def _question_chips(self):
        question = self.question_id
        if question.kind == 'yesno':
            return [_("Yes"), _("No")]
        if question.kind == 'choice':
            return [c.strip() for c in (question.choices or '').split(',') if c.strip()]
        return []

    def _prompt(self):
        return {
            'discovery': self.question_id.name or '',
            'name': _("What is your name and company?"),
            'email': _("What is your email address?"),
            'phone': _("What is your phone number, with the country code? You can also say skip."),
        }.get(self.step, '')

    def _next_question(self, lead_in='', known=True):
        answered = set((self.data or {}).get('answers', {}))
        question = self.service_id.question_ids.filtered(lambda q: str(q.id) not in answered)[:1]
        if question and len(answered) < 6:
            self.write({'step': 'discovery', 'question_id': question.id})
            return self._say(f"{lead_in} {question.name}".strip(), self._question_chips(), known=known)
        return self._ask_contact(_("Thank you, that helps."))

    def _step_discovery(self, text):
        question = self.question_id
        if SKIP.search(text):
            value = None
        else:
            value, error = question._clean(text)
            if error:
                return self._say(error, self._question_chips())
        data = dict(self.data or {})
        data['answers'] = dict(data.get('answers', {}), **{str(question.id): value or ''})
        self.data = data
        self._sync_lead()
        return self._next_question(_("Got it."))

    def _ask_contact(self, lead_in):
        if self.lead_id and self.lead_id.email_normalized:
            return self._offer_slots(lead_in)
        self.write({'step': 'name', 'question_id': False})
        return self._say(f"{lead_in} {self._prompt()}")

    def _step_name(self, text):
        text = re.sub(r"^\s*(hi|hello)?[,\s]*(my name is|i am|i'm|this is|it's)\s+", '', text, flags=re.I)
        parts = re.split(r"\s*(?:,|\bfrom\b|\bat\b|\bwith\b)\s*", text, maxsplit=1)
        data = dict(self.data or {}, name=parts[0].strip(' .')[:80])
        if len(parts) > 1 and parts[1].strip(' .'):
            data['company'] = parts[1].strip(' .')[:120]
        self.write({'data': data, 'step': 'email'})
        return self._say(_("Thanks, %(name)s. %(ask)s", name=data['name'].split(' ')[0], ask=self._prompt()))

    def _step_email(self, text):
        found = re.search(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", re.sub(r"\s+(at|dot)\s+", lambda m: '@' if m[1].lower() == 'at' else '.', text, flags=re.I))
        email = email_normalize(found.group()) if found else False
        if not email:
            return self._say(_("That doesn't look like an email address. Could you type it, for example name@company.com?"))
        self.write({'data': dict(self.data or {}, email=email), 'step': 'phone'})
        self._sync_lead()
        return self._say(self._prompt(), [_("Skip")])

    def _step_phone(self, text):
        if not SKIP.search(text) and not NO.fullmatch(text.strip(' .!')):
            digits = re.sub(r"[^\d+]", '', text)
            if len(digits.strip('+')) < 8:
                return self._say(_("Could you give the full number with the country code, or say skip?"), [_("Skip")])
            self.data = dict(self.data or {}, phone=digits)
            self._sync_lead()
            if (self.data or {}).get('callback'):
                self.lead_id.sr_callback_requested = True
                self.env['sales.rep.permission']._log(
                    self.company_id, 'ai_call', 'allowed', 'asked', _("Asked for a call in website chat"), phone=digits, lead=self.lead_id)
            self.env['sales.rep.permission']._log(
                self.company_id, 'human_call', 'allowed', 'asked', _("Gave the number in website chat"), phone=digits, lead=self.lead_id)
        return self._offer_slots(_("Thank you."))

    def _offer_slots(self, lead_in):
        slots = self.agent_id._free_slots()
        if not slots:
            self.step = 'done'
            return self._say(_("%s A colleague will write to you to agree a time.", lead_in))
        self.write({'step': 'slot', 'data': dict(self.data or {}, slots=[fields.Datetime.to_string(s) for s in slots])})
        return self._say(_("%s Which time suits you for a call?", lead_in),
                         [self.agent_id._slot_label(s) for s in slots] + [_("None of these")])

    def _step_slot(self, text):
        slots = [fields.Datetime.to_datetime(s) for s in (self.data or {}).get('slots', [])]
        labels = [self.agent_id._slot_label(s).lower() for s in slots]
        low = text.lower()
        chosen = [s for s, label in zip(slots, labels) if low.strip() == label]
        if not chosen:
            order = [r"\b(first|1st|one)\b", r"\b(second|2nd|two)\b", r"\b(third|3rd|three|last)\b"]
            chosen = [s for s, pattern in zip(slots, order) if re.search(pattern, low)]
        if not chosen:
            # Match a spoken day or hour, but only if exactly one time fits.
            fits = [s for s, label in zip(slots, labels)
                    if re.search(rf"\b{re.escape(label.split(' ')[0])}", low) or re.search(rf"\b{re.escape(label.split(', ')[1].split(':')[0])}\s*(am|pm|:)", low)]
            chosen = fits if len(fits) == 1 else []
        if len(chosen) != 1:
            if re.search(r"\bnone\b", low) or NO.search(text):
                self.step = 'done'
                return self._say(_("No problem. A colleague will write to you to find a better time."))
            return self._say(_("Which of these times should I book?"), [self.agent_id._slot_label(s) for s in slots] + [_("None of these")])
        event = self.agent_id._book(self.lead_id, chosen[0])
        if not event:
            return self._offer_slots(_("Sorry, that time was just taken."))
        self.step = 'done'
        self.lead_id._sr_score_now()
        self.lead_id.sr_first_reply_at = self.lead_id.sr_first_reply_at or fields.Datetime.now()
        return self._say(_("Booked: %(when)s with %(who)s. You'll get an invitation by email.",
                           when=self.agent_id._slot_label(chosen[0]), who=self.agent_id.user_id.name))

    # ------------------------------------------------------------------
    # CRM
    # ------------------------------------------------------------------
    def _sync_lead(self):
        """Create or update the lead once we can reach the person."""
        self.ensure_one()
        data = self.data or {}
        if not (data.get('email') or data.get('phone')) and not self.lead_id:
            return
        Lead = self.env['crm.lead'].sudo().with_context(sr_from_chat=True)
        service = self.service_id
        answers = data.get('answers', {})
        questions = self.env['sales.rep.question'].browse([int(k) for k in answers]).exists()
        need = '\n'.join(f"{q.name} {answers[str(q.id)]}" for q in questions if answers[str(q.id)])
        vals = {key: value for key, value in {
            'contact_name': data.get('name'), 'partner_name': data.get('company'),
            'email_from': data.get('email'), 'phone': data.get('phone'),
            'sr_service_id': service.id, 'sr_need': need, 'country_id': data.get('country_id')}.items() if value}
        if not self.lead_id:
            source = _("Website chat") if self.channel == 'web' else _("Phone call")
            who = data.get('company') or data.get('name') or data.get('email') or data.get('phone')
            self.lead_id = Lead.create(dict(
                vals, name=_("%(service)s: %(who)s", service=service.name or _("Enquiry"), who=who), type='lead',
                company_id=self.company_id.id, user_id=self.agent_id.user_id.id, sr_inbound=True,
                sr_first_reply_at=fields.Datetime.now()))
            if data.get('email'):
                self.env['sales.rep.permission']._log(self.company_id, 'email', 'allowed', 'asked', source,
                                                      email=data['email'], lead=self.lead_id)
        else:
            self.lead_id.sudo().write(vals)
        for question in questions:
            if answers[str(question.id)]:
                existing = self.lead_id.sr_answer_ids.filtered(lambda a, q=question: a.question_id == q)
                if existing:
                    existing.value = answers[str(question.id)]
                else:
                    self.env['sales.rep.answer'].sudo().create({
                        'lead_id': self.lead_id.id, 'question_id': question.id, 'value': answers[str(question.id)]})
        self.lead_id._sr_score_now()

    @api.model
    def _phone_ended(self, agent, payload):
        """Store a finished call sent by the voice platform. Safe to receive twice."""
        call = payload.get('call') if isinstance(payload.get('call'), dict) else payload
        event = payload.get('event')
        if event and event not in ('call_ended', 'call_analyzed'):
            return self.browse()
        if not event and call.get('status') not in (None, 'completed', 'call-disconnected', 'ended'):
            return self.browse()
        external = str(call.get('call_id') or call.get('execution_id') or call.get('id') or '')
        if not external:
            return self.browse()
        telephony = call.get('telephony_data') or {}
        outgoing = (call.get('direction') or telephony.get('call_type')) in ('outbound', 'outgoing')
        number = (call.get('to_number') or telephony.get('to_number')) if outgoing else (
            call.get('from_number') or telephony.get('from_number'))
        transcript = call.get('transcript') or ''
        if not isinstance(transcript, str):
            transcript = json.dumps(transcript)
        rec = self.sudo().search([('external_id', '=', external), ('agent_id', '=', agent.id)], limit=1)
        if not rec:
            if self.sudo().search_count([('external_id', '=', external)]):
                return self.browse()
            rec = self.sudo().create({'agent_id': agent.id, 'company_id': agent.company_id.id, 'channel': 'phone',
                                      'direction': 'out' if outgoing else 'in', 'external_id': external})
        first_time = not rec.transcript
        rec.transcript = transcript[:50000]
        caller_text = '\n'.join(line.split(':', 1)[1] for line in transcript.splitlines()
                                if re.match(r"\s*(user|caller|customer)\s*:", line, re.I))
        if not rec.service_id:
            rec.service_id = self.env['sales.rep.service']._match(caller_text, agent.company_id)
        if number and not rec.lead_id:
            key = self.env['sales.rep.permission']._phone_key(number)
            known = self.env['crm.lead'].sudo().search([
                ('phone', '!=', False), ('company_id', 'in', [agent.company_id.id, False]), ('won_status', '=', 'pending')],
                order='id desc', limit=500).filtered(lambda l: self.env['sales.rep.permission']._phone_key(l.phone) == key)[:1]
            if known:
                rec.lead_id = known
            else:
                rec.data = dict(rec.data or {}, phone=number)
                rec._sync_lead()
        if rec.lead_id and first_time:
            rec.lead_id.message_post(body=Markup('<b>%s</b><br/>%s') % (
                _("Call handled by %s", agent.name), Markup('<br/>').join(transcript[:5000].splitlines())))
        if rec.lead_id and STOP.search(caller_text):
            rec.lead_id._sr_opt_out(_("Asked on a phone call"))
        rec.step = 'done'
        return rec

    @api.model
    def _phone_book(self, agent, args):
        """Book a meeting for a caller. Returns the sentence the voice agent should say."""
        try:
            start = fields.Datetime.to_datetime(str(args.get('slot') or ''))
        except ValueError:
            start = None
        email = email_normalize(str(args.get('email') or ''))
        # Accept only times the agent itself would offer.
        if not start or start not in agent._free_slots(count=20):
            return _("That time is not free. Please offer another one.")
        if not email:
            return _("Ask for the caller's email address, so the invitation can be sent.")
        rec = self.sudo().create({
            'agent_id': agent.id, 'company_id': agent.company_id.id, 'channel': 'phone',
            'data': {'name': str(args.get('name') or '')[:80], 'company': str(args.get('company') or '')[:120],
                     'email': email, 'phone': str(args.get('phone') or '')[:30]},
            'service_id': self.env['sales.rep.service']._match(str(args.get('need') or ''), agent.company_id).id})
        rec._sync_lead()
        event = agent._book(rec.lead_id, start)
        rec.step = 'done'
        return _("Booked for %s.", agent._slot_label(start)) if event else _("That time was just taken. Please offer another one.")

    def action_open_lead(self):
        self.ensure_one()
        return {'type': 'ir.actions.act_window', 'res_model': 'crm.lead', 'res_id': self.lead_id.id, 'view_mode': 'form'}

    @api.autovacuum
    def _gc_empty(self):
        """Drop abandoned chats where nobody wrote anything."""
        old = fields.Datetime.subtract(fields.Datetime.now(), days=7)
        self.search([('create_date', '<', old), ('lead_id', '=', False), ('channel', '=', 'web')]).filtered(
            lambda c: not any(m.author == 'visitor' for m in c.message_ids)).unlink()


class SalesRepMessage(models.Model):
    _name = 'sales.rep.message'
    _description = 'Conversation message'
    _order = 'id'

    conversation_id = fields.Many2one('sales.rep.conversation', required=True, ondelete='cascade', index=True)
    author = fields.Selection([('agent', 'Agent'), ('visitor', 'Visitor')], required=True)
    body = fields.Text()
    known = fields.Boolean('Had an approved answer', default=True)
