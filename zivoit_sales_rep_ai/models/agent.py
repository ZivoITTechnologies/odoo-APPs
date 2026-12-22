import re
import secrets
from datetime import datetime, time, timedelta

import pytz

from odoo import api, fields, models, _
from odoo.exceptions import ValidationError


class SalesRepAgent(models.Model):
    _name = 'sales.rep.agent'
    _description = 'AI Sales Rep'
    _inherit = ['mail.thread']

    name = fields.Char('Agent name', required=True, default='Zivi',
                       help="The name the agent uses when it introduces itself.")
    active = fields.Boolean(default=True)
    company_id = fields.Many2one('res.company', required=True, default=lambda s: s.env.company)
    business_name = fields.Char('Business name to say', required=True,
                                default=lambda s: s.env.company.name)
    user_id = fields.Many2one('res.users', 'Meetings go to', required=True,
                              default=lambda s: s.env.user, tracking=True)
    language = fields.Selection([
        ('en-IN', 'English (India)'), ('en-US', 'English (US)'),
        ('en-GB', 'English (UK)'), ('hi-IN', 'Hindi (India) voice'),
    ], default='en-IN', required=True, string='Voice')

    # Front desk
    widget_enabled = fields.Boolean('Show on website')
    auto_reply_inbound = fields.Boolean(
        'Reply to new enquiries by itself', tracking=True,
        help="Sends one acknowledgement to people who contacted you first. First contact with "
             "anyone else always needs a person's approval.")
    work_start = fields.Float('Meetings from', default=10.0)
    work_end = fields.Float('Meetings until', default=17.0)
    meeting_duration = fields.Float(default=0.5)

    # Outreach
    email_from = fields.Char('Send from', help="Use a separate domain for outreach to protect your main one.")
    daily_email_limit = fields.Integer(default=30, tracking=True)
    followup_days = fields.Integer('Follow up after (days)', default=4)
    followup_max = fields.Integer('Follow-ups per lead', default=2)
    call_start = fields.Float('Calls from', default=9.0)
    call_end = fields.Float('Calls until', default=18.0)

    # AI model
    ai_provider = fields.Selection([
        ('none', 'Built-in answers only'),
        ('anthropic', 'Claude (Anthropic)'),
        ('openai', 'OpenAI-compatible'),
    ], default='none', required=True)
    ai_model = fields.Char('Model name')
    ai_base_url = fields.Char('API address', groups='base.group_system')
    ai_api_key = fields.Char('AI key', groups='base.group_system', copy=False)

    # Phone
    voice_provider = fields.Selection([
        ('none', 'No phone line'), ('bolna', 'Bolna'), ('retell', 'Retell AI'),
    ], default='none', required=True)
    voice_agent_ref = fields.Char('Voice agent ID')
    voice_number = fields.Char('Calling number', help="With country code, for example +914012345678")
    voice_api_key = fields.Char('Voice key', groups='base.group_system', copy=False)
    voice_token = fields.Char(groups='base.group_system', copy=False,
                              default=lambda s: secrets.token_urlsafe(24))
    auto_callback = fields.Boolean('Make requested call-backs by itself', tracking=True)
    voice_urls = fields.Text(compute='_compute_voice_urls', groups='base.group_system')
    voice_prompt = fields.Text('Instructions for the voice platform', compute='_compute_voice_prompt')
    pronunciation_ids = fields.One2many('sales.rep.pronunciation', 'agent_id')

    # Setup progress
    service_count = fields.Integer(compute='_compute_setup')
    faq_count = fields.Integer(compute='_compute_setup')
    proof_count = fields.Integer(compute='_compute_setup')
    rate_missing_count = fields.Integer(compute='_compute_setup')

    @api.constrains('company_id', 'active')
    def _check_one_per_company(self):
        for agent in self.filtered('active'):
            if self.search_count([('company_id', '=', agent.company_id.id), ('id', '!=', agent.id)]):
                raise ValidationError(_("%s already has an active sales rep.", agent.company_id.name))

    @api.constrains('work_start', 'work_end', 'call_start', 'call_end', 'meeting_duration', 'daily_email_limit')
    def _check_numbers(self):
        for agent in self:
            if not (0 <= agent.work_start < agent.work_end <= 24 and 0 <= agent.call_start < agent.call_end <= 24):
                raise ValidationError(_("The end hour must be later than the start hour."))
            if agent.meeting_duration <= 0 or agent.meeting_duration > agent.work_end - agent.work_start:
                raise ValidationError(_("The meeting length must fit inside the meeting hours."))
            if agent.daily_email_limit < 0:
                raise ValidationError(_("The daily email limit cannot be negative."))

    def _compute_setup(self):
        for agent in self:
            domain = [('company_id', 'in', [agent.company_id.id, False])]
            services = self.env['sales.rep.service'].search(domain)
            agent.service_count = len(services)
            agent.rate_missing_count = len(services.filtered(lambda s: not s.hourly_rate))
            agent.faq_count = self.env['sales.rep.faq'].search_count(domain + [('approved', '=', True)])
            agent.proof_count = self.env['sales.rep.proof'].search_count(domain + [('approved', '=', True)])

    def _compute_voice_urls(self):
        base = self.get_base_url()
        for agent in self:
            root = f"{base}/sales_rep/voice/{agent.sudo().voice_token}"
            agent.voice_urls = _(
                "Answer a question (send: question):\n%(root)s/answer\n\n"
                "Offer meeting times (nothing to send):\n%(root)s/slots\n\n"
                "Book a meeting (send: slot, name, email, phone, company):\n%(root)s/book\n\n"
                "When a call ends (webhook):\n%(root)s/ended", root=root)

    def _compute_voice_prompt(self):
        for agent in self:
            services = self.env['sales.rep.service'].search([('company_id', 'in', [agent.company_id.id, False])])
            agent.voice_prompt = "\n".join([
                agent._disclosure(),
                "",
                "Rules you must follow:",
                "- Always say you are an AI assistant at the start of the call, and again if asked.",
                "- For any question about the company, call the 'answer' function and say only what it returns.",
                "- Never state a price, discount, delivery date or client name that the function did not return.",
                "- If the caller asks for a person, take their name and number and say someone will call back.",
                "- If the caller asks not to be contacted, apologise, confirm it and end the call.",
                "",
                "Services offered:",
                *[f"- {s.name}: {s.summary or ''}" for s in services],
                "",
                "Find out: company name, what they use today, what they need, how many people will use it, "
                "and when they want it. Then offer a meeting with 'slots' and 'book'.",
            ])

    def action_new_voice_token(self):
        self.ensure_one()
        self.sudo().voice_token = secrets.token_urlsafe(24)

    def action_test_ai(self):
        self.ensure_one()
        reply = self.env['sales.rep.llm']._complete(
            self, "You are a connection test.", "Reply with the single word: ready", raise_error=True)
        return {'type': 'ir.actions.client', 'tag': 'display_notification', 'params': {
            'type': 'success', 'message': _("The AI model answered: %s", (reply or '')[:80])}}

    # ------------------------------------------------------------------
    # Shared helpers
    # ------------------------------------------------------------------
    @api.model
    def _get_agent(self, company=None):
        company = company or self.env.company
        return self.sudo().search([('company_id', '=', company.id)], limit=1)

    def _disclosure(self):
        """The AI notice is always built here so no setting can remove it."""
        self.ensure_one()
        return _("Hello, this is %(name)s, the AI assistant at %(business)s. How can I help?",
                 name=self.name, business=self.business_name)

    def _hear(self, text):
        """Correct names that speech recognition gets wrong."""
        self.ensure_one()
        for line in self.pronunciation_ids:
            for heard in (line.heard_as or '').split(','):
                if heard.strip():
                    text = re.sub(rf"\b{re.escape(heard.strip())}\b", lambda m, w=line.word: w, text, flags=re.I)
        return text

    def _speak(self, text):
        self.ensure_one()
        for line in self.pronunciation_ids.filtered('say_as'):
            text = re.sub(rf"\b{re.escape(line.word)}\b", lambda m, w=line.say_as: w, text, flags=re.I)
        return text

    def _tz(self):
        return pytz.timezone(self.user_id.tz or self.company_id.partner_id.tz or 'Asia/Kolkata')

    def _free_slots(self, count=3, days=7):
        """Next free meeting times of the meeting owner, as naive UTC datetimes."""
        self.ensure_one()
        tz = self._tz()
        now = datetime.now(tz)
        step = timedelta(hours=self.meeting_duration)
        end_utc = (now + timedelta(days=days + 1)).astimezone(pytz.utc).replace(tzinfo=None)
        events = self.env['calendar.event'].sudo().search([
            ('partner_ids', 'in', self.user_id.partner_id.ids),
            ('start', '<', end_utc), ('stop', '>', fields.Datetime.now()), ('show_as', '=', 'busy')])
        busy = [(e.start, e.stop) for e in events if not e.allday]
        busy_days = set()
        for event in events.filtered('allday'):
            day = event.start_date
            while day <= event.stop_date:
                busy_days.add(day)
                day += timedelta(days=1)
        slots = []
        for offset in range(days + 1):
            day = (now + timedelta(days=offset)).date()
            if day.weekday() >= 5 or day in busy_days:
                continue
            midnight = datetime.combine(day, time())
            cursor = tz.localize(midnight + timedelta(hours=self.work_start))
            stop = tz.localize(midnight + timedelta(hours=self.work_end))
            taken_today = 0
            while cursor + step <= stop and taken_today < 2:
                start = cursor.astimezone(pytz.utc).replace(tzinfo=None)
                if cursor > now + timedelta(hours=2) and not any(b < start + step and e > start for b, e in busy):
                    slots.append(start)
                    taken_today += 1
                    cursor += timedelta(hours=3)
                    if len(slots) >= count:
                        return slots
                else:
                    cursor += step
        return slots

    def _slot_label(self, start):
        local = pytz.utc.localize(start).astimezone(self._tz())
        hour = local.strftime('%I:%M %p').lstrip('0')
        return f"{local.strftime('%a')} {local.day} {local.strftime('%b')}, {hour} {local.tzname()}"

    def _book(self, lead, start):
        """Book the meeting if the time is still free. Returns the event, or an empty record."""
        self.ensure_one()
        # Serialise bookings for this agent so two visitors cannot take one slot.
        self.env.cr.execute("SELECT id FROM sales_rep_agent WHERE id = %s FOR UPDATE", [self.id])
        Event = self.env['calendar.event'].sudo()
        stop = start + timedelta(hours=self.meeting_duration)
        clash = Event.search_count([
            ('partner_ids', 'in', self.user_id.partner_id.ids), ('show_as', '=', 'busy'),
            ('start', '<', stop), ('stop', '>', start)])
        if clash or start < fields.Datetime.now():
            return Event
        lead = lead.sudo()
        if not lead.partner_id:
            lead._handle_partner_assignment(create_missing=True)
        partners = self.user_id.partner_id | lead.partner_id
        if lead.type == 'lead':
            lead.convert_opportunity(lead.partner_id)
        return Event.with_user(self.user_id).sudo().create({
            'name': _("%(business)s: call with %(who)s", business=self.business_name,
                      who=lead.contact_name or lead.partner_name or lead.name),
            'start': start, 'stop': stop,
            'user_id': self.user_id.id,
            'partner_ids': [(6, 0, partners.ids)],
            'opportunity_id': lead.id,
            'description': lead.sr_need or '',
        })


class SalesRepPronunciation(models.Model):
    _name = 'sales.rep.pronunciation'
    _description = 'Pronunciation'

    agent_id = fields.Many2one('sales.rep.agent', required=True, ondelete='cascade')
    word = fields.Char('Correct word', required=True)
    heard_as = fields.Char('Often heard as', help="Separate several with commas")
    say_as = fields.Char('Say it like')
