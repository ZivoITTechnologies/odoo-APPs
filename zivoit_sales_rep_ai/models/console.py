import json
import re
from datetime import datetime, time, timedelta

import pytz

from odoo import api, fields, models, _
from odoo.exceptions import AccessError

from .knowledge import tokens

INTENTS = [
    # (intent, pattern) in order of priority
    ('shorten', r"\b(shorter|shorten|too long|trim)\b"),
    ('why', r"\bwhy\b"),
    ('approve', r"\b(approve|send (it|them|all|that))\b"),
    ('draft_linkedin', r"\blinked ?in\b.*\b(for|to)\b|\b(draft|write|prepare)\b.*\blinked ?in\b"),
    ('brief_call', r"\b(call brief|prepare .*call|brief for|call notes)\b"),
    ('draft_email', r"\b(draft|write|prepare|email)\b.*\b(email|mail|to|for)\b"),
    ('approvals', r"\b(waiting|pending|approval|approvals|to approve|drafts?)\b"),
    ('approached', r"\b(approach\w*|contacted|reached out|outreach|did you (email|write|message)|sent)\b"),
    ('replies', r"\b(repl\w+|respon\w+|answered back)\b"),
    ('meetings', r"\b(meetings?|calendar|appointments?|schedule[d]?|booked)\b"),
    ('capacity', r"\b(capacity|who is free|available|can we start|start date|earliest|bandwidth)\b"),
    ('signals', r"\b(signals?|tenders?|opportunit(y|ies) (found|identified)|job posts?)\b"),
    ('unanswered', r"\b(could ?n.?t answer|unanswered|did ?n.?t know|gaps?)\b"),
    ('best', r"\b(best|strongest|hottest|top|priority|first)\b.*\b(leads?|one)?\b"),
    ('leads', r"\b(leads?|enquir\w+|inquir\w+|prospects?|identified)\b"),
    ('brief', r"\b(brief|summary|update|status|what.?s (new|up|happening)|how are we|good morning|report)\b"),
]


class SalesRepConsole(models.AbstractModel):
    """What the CEO or a salesperson can ask. Every figure comes from records the
    user is allowed to see; an AI model may only pick which question was meant."""
    _name = 'sales.rep.console'
    _description = 'Talk to the sales rep'

    @api.model
    def _guard(self):
        if not self.env.user.has_group('zivoit_sales_rep_ai.group_user'):
            raise AccessError(_("You need Sales Rep AI access."))
        return self.env['sales.rep.agent']._get_agent()

    @api.model
    def get_state(self):
        agent = self._guard()
        manager = self.env.user.has_group('zivoit_sales_rep_ai.group_manager')
        if not agent:
            return {'agent': False, 'manager': manager}
        since = self._day_start(0)
        Lead, Outreach = self.env['crm.lead'], self.env['sales.rep.outreach']
        waiting = Outreach.search(self._mine() + [('state', 'in', ('to_approve', 'failed'))], limit=20)
        ready = Outreach.search(self._mine() + [('state', '=', 'ready')], limit=20)
        week = self._day_start(7)
        replies = Lead.search(self._mine() + [('sr_inbound', '=', True), ('create_date', '>=', week)])
        answered = replies.filtered('sr_first_reply_at')
        steps = [
            {'label': _("Load your services and answers"), 'done': bool(agent.service_count and agent.faq_count),
             'action': 'zivoit_sales_rep_ai.action_import'},
            {'label': _("Approve past projects the agent may mention"), 'done': bool(agent.proof_count),
             'action': 'zivoit_sales_rep_ai.action_proof'},
            {'label': _("Set hourly rates for proposals"), 'done': bool(agent.service_count) and not agent.rate_missing_count,
             'action': 'zivoit_sales_rep_ai.action_service'},
            {'label': _("Put the agent on your website"), 'done': agent.widget_enabled,
             'action': 'zivoit_sales_rep_ai.action_agent'},
        ]
        return {
            'agent': {'name': agent.name, 'business': agent.business_name, 'language': agent.language},
            'user': self.env.user.name.split(' ')[0], 'manager': manager,
            'tiles': [
                {'key': 'leads', 'label': _("New leads today"), 'ask': _("What new leads came in today?"),
                 'value': Lead.search_count(self._mine() + [('create_date', '>=', since)])},
                {'key': 'approve', 'label': _("Waiting for you"), 'ask': _("What is waiting for my approval?"),
                 'value': Outreach.search_count(self._mine() + [('state', 'in', ('to_approve', 'failed'))])},
                {'key': 'replies', 'label': _("Replies this week"), 'ask': _("Who replied this week?"),
                 'value': Outreach.search_count(self._mine() + [('replied_at', '>=', week)])},
                {'key': 'speed', 'label': _("Answered in 5 min"), 'ask': False,
                 'value': f"{sum(1 for l in answered if l.sr_reply_minutes <= 5)}/{len(replies)}"},
            ],
            'waiting': [self._outreach_card(o) for o in waiting],
            'ready': [self._outreach_card(o) for o in ready],
            'setup': steps if manager and not all(s['done'] for s in steps) else [],
        }

    # ------------------------------------------------------------------
    @api.model
    def ask(self, text, context=None):
        agent = self._guard()
        if not agent:
            return {'say': _("I'm not set up yet. Open Settings to create your sales rep."), 'cards': []}
        context = context or {}
        text = agent._hear((text or '').strip()[:500])
        intent = next((name for name, pattern in INTENTS if re.search(pattern, text, re.I)), None)
        if not intent:
            intent = self._model_intent(agent, text)
        reply = getattr(self, f'_do_{intent}')(agent, text, context) if intent else self._fallback(agent, text)
        reply.setdefault('cards', [])
        reply.setdefault('context', context)
        reply['heard'] = text
        reply['speak'] = agent._speak(reply['say'])
        return reply

    @api.model
    def _model_intent(self, agent, text):
        names = [name for name, _pattern in INTENTS if name != 'approve']
        reply = self.env['sales.rep.llm']._complete(agent, (
            "Classify a sales manager's request. Reply only with JSON like {\"intent\": \"leads\"}. "
            f"Allowed intents: {', '.join(names)}, none."), text, max_tokens=30)
        try:
            intent = json.loads(re.search(r"\{.*\}", reply or '', re.S).group())['intent']
        except (AttributeError, ValueError, KeyError, TypeError):
            return None
        return intent if intent in names else None

    def _fallback(self, agent, text):
        answer = self.env['sales.rep.knowledge']._answer(agent, text)
        if answer['known']:
            return {'say': answer['text']}
        return {'say': _("I didn't understand that. You can ask about new leads, whom I approached, replies, meetings, "
                         "approvals or when a team can start.")}

    # ------------------------------------------------------------------
    # Scope and wording helpers
    # ------------------------------------------------------------------
    def _mine(self):
        return [('company_id', 'in', [self.env.company.id, False])]

    def _day_start(self, days_ago):
        tz = pytz.timezone(self.env.user.tz or 'UTC')
        day = datetime.now(tz).date() - timedelta(days=days_ago)
        return tz.localize(datetime.combine(day, time())).astimezone(pytz.utc).replace(tzinfo=None)

    def _period(self, text):
        """(start, end, label)."""
        low = text.lower()
        if 'yesterday' in low:
            return self._day_start(1), self._day_start(0), _("yesterday")
        if 'month' in low:
            return self._day_start(30), None, _("in the last 30 days")
        if 'week' in low:
            return self._day_start(7), None, _("in the last 7 days")
        return self._day_start(0), None, _("today")

    def _between(self, field, start, end):
        return [(field, '>=', start)] + ([(field, '<', end)] if end else [])

    def _who(self, lead):
        return lead.partner_name or lead.contact_name or lead.name

    def _lead_card(self, lead):
        return {'type': 'lead', 'id': lead.id, 'model': 'crm.lead', 'title': self._who(lead),
                'subtitle': lead.sr_service_id.name or lead.name, 'note': lead._sr_reason_sentence()[:1].upper() + lead._sr_reason_sentence()[1:],
                'score': lead.sr_score}

    def _outreach_card(self, outreach):
        return {'type': 'outreach', 'id': outreach.id, 'model': 'sales.rep.outreach',
                'title': self._who(outreach.lead_id), 'channel': outreach.channel,
                'subtitle': outreach.subject, 'body': outreach.body, 'state': outreach.state, 'why': outreach.why or '',
                'blocked': outreach.gate_blocked, 'gate': outreach.gate_note or ''}

    def _find_lead(self, text):
        """The open lead whose name the user said."""
        said = set(tokens(text))
        best, best_score = self.env['crm.lead'], 0
        for lead in self.env['crm.lead'].search(self._mine() + [('won_status', '=', 'pending')], limit=300, order='id desc'):
            for name in filter(None, [lead.partner_name, lead.contact_name, lead.city]):
                words = set(tokens(name))
                score = len(words & said) / len(words) if words else 0
                if score > best_score:
                    best, best_score = lead, score
            if best_score < .4 and len(set(tokens(lead.name)) & said) >= 2:
                best, best_score = lead, .4
        return best if best_score >= .4 else self.env['crm.lead']

    def _lead_from(self, text, context):
        lead = self._find_lead(text)
        if not lead and context.get('lead_id') and re.search(r"\b(it|that|this|them|him|her|one|they)\b", text, re.I):
            lead = self.env['crm.lead'].search([('id', '=', int(context['lead_id']))])
        return lead

    # ------------------------------------------------------------------
    # Answers
    # ------------------------------------------------------------------
    def _do_leads(self, agent, text, context):
        start, end, label = self._period(text)
        domain = self._mine() + self._between('create_date', start, end)
        leads = self.env['crm.lead'].search(domain, order='sr_score desc, id desc')
        if not leads:
            return {'say': _("No new leads %s.", label)}
        leads.filtered(lambda l: not l.sr_scored_at)._sr_score_now()
        leads = leads.sorted(lambda l: (-l.sr_score, -l.id))
        top = leads[0]
        say = _("One new lead %(when)s: %(who)s.", when=label, who=self._who(top)) if len(leads) == 1 else _(
            "%(count)s new leads %(when)s. The strongest is %(who)s.", count=len(leads), when=label, who=self._who(top))
        say += ' ' + _("Why: %s.", top._sr_reason_sentence())
        return {'say': say, 'cards': [self._lead_card(l) for l in leads[:6]], 'context': dict(context, lead_id=top.id)}

    def _do_best(self, agent, text, context):
        lead = self.env['crm.lead'].search(self._mine() + [('won_status', '=', 'pending'), ('sr_score', '>', 0)],
                                           order='sr_score desc, id desc', limit=3)
        if not lead:
            return {'say': _("I have no scored open leads yet.")}
        return {'say': _("%(who)s, with a fit score of %(score)s. Why: %(why)s.", who=self._who(lead[0]),
                         score=lead[0].sr_score, why=lead[0]._sr_reason_sentence()),
                'cards': [self._lead_card(l) for l in lead], 'context': dict(context, lead_id=lead[0].id)}

    def _do_why(self, agent, text, context):
        lead = self._lead_from(text, context)
        if not lead:
            return {'say': _("Which lead do you mean? Say the company or contact name.")}
        if not lead.sr_scored_at:
            lead._sr_score_now()
        return {'say': _("I scored %(who)s %(score)s because: %(why)s.", who=self._who(lead), score=lead.sr_score,
                         why=lead._sr_reason_sentence()),
                'cards': [self._lead_card(lead)], 'context': dict(context, lead_id=lead.id)}

    def _do_approached(self, agent, text, context):
        start, end, label = self._period(text)
        sent = self.env['sales.rep.outreach'].search(self._mine() + self._between('sent_at', start, end))
        if not sent:
            waiting = self.env['sales.rep.outreach'].search_count(self._mine() + [('state', '=', 'to_approve')])
            tail = ' ' + _("%s messages are waiting for approval.", waiting) if waiting else ''
            return {'say': _("I contacted nobody %s.", label) + tail}
        names = list(dict.fromkeys(self._who(o.lead_id) for o in sent))
        by_channel = [(_("%s emails"), 'email'), (_("%s LinkedIn notes"), 'linkedin'), (_("%s calls"), 'human_call')]
        counts = ', '.join(form % n for form, n in ((f, len(sent.filtered(lambda o, c=c: o.channel == c))) for f, c in by_channel) if n)
        replied = len(sent.filtered(lambda o: o.state == 'replied'))
        shown = ', '.join(names[:5]) + (_(" and %s more", len(names) - 5) if len(names) > 5 else '')
        return {'say': _("%(when)s we contacted %(names)s: %(counts)s. %(replied)s replied.", when=label.capitalize(),
                         names=shown, counts=counts, replied=replied),
                'cards': [self._outreach_card(o) for o in sent[:6]]}

    def _do_replies(self, agent, text, context):
        start, end, label = self._period(text)
        replied = self.env['sales.rep.outreach'].search(self._mine() + self._between('replied_at', start, end))
        if not replied:
            return {'say': _("No replies %s.", label)}
        names = list(dict.fromkeys(self._who(o.lead_id) for o in replied))
        return {'say': _("%(count)s replied %(when)s: %(names)s.", count=len(names), when=label, names=', '.join(names[:6])),
                'cards': [self._lead_card(l) for l in replied.lead_id[:6]]}

    def _do_approvals(self, agent, text, context):
        waiting = self.env['sales.rep.outreach'].search(self._mine() + [('state', 'in', ('to_approve', 'failed'))])
        if not waiting:
            return {'say': _("Nothing is waiting for approval.")}
        blocked = len(waiting.filtered('gate_blocked'))
        say = _("One message is waiting.") if len(waiting) == 1 else _("%s messages are waiting.", len(waiting))
        if blocked:
            say += ' ' + _("%s cannot go out until a rule is met.", blocked)
        return {'say': say, 'cards': [self._outreach_card(o) for o in waiting[:6]]}

    def _do_approve(self, agent, text, context):
        reply = self._do_approvals(agent, text, context)
        if reply.get('cards'):
            reply['say'] = _("Please read it and press Approve. I don't send on a spoken word, in case I mishear.")
        return reply

    def _draft_for(self, text, context, channel, done):
        lead = self._lead_from(text, context)
        if not lead:
            return {'say': _("Which lead? Say the company or contact name.")}
        if channel == 'email' and not lead.sr_service_id:
            lead._sr_score_now()
            if not lead.sr_service_id:
                return {'say': _("Choose the service %s needs first, so I can be specific.", self._who(lead)),
                        'cards': [self._lead_card(lead)]}
        outreach = self.env['sales.rep.outreach']._draft(lead, channel)
        outreach.action_submit()
        say = done
        if outreach.gate_blocked:
            say += ' ' + _("It cannot go out yet. The reason is on the card.")
        return {'say': say, 'cards': [self._outreach_card(outreach)],
                'context': dict(context, lead_id=lead.id, outreach_id=outreach.id)}

    def _do_draft_email(self, agent, text, context):
        return self._draft_for(text, context, 'email', _("Here is the draft. Read it and approve it if it's right."))

    def _do_draft_linkedin(self, agent, text, context):
        return self._draft_for(text, context, 'linkedin', _("Here is a LinkedIn note. After approval, you send it yourself."))

    def _do_brief_call(self, agent, text, context):
        return self._draft_for(text, context, 'human_call', _("Here is the call brief."))

    def _do_shorten(self, agent, text, context):
        outreach = self.env['sales.rep.outreach'].search([('id', '=', int(context.get('outreach_id') or 0))])
        if not outreach or outreach.channel != 'email' or outreach.state not in ('draft', 'to_approve'):
            return {'say': _("Ask me to draft an email first, then I can shorten it.")}
        outreach.action_shorten()
        outreach.action_submit()
        return {'say': _("Done. This is the shorter version."), 'cards': [self._outreach_card(outreach)], 'context': context}

    def _do_meetings(self, agent, text, context):
        events = self.env['calendar.event'].search([
            ('opportunity_id', '!=', False), ('start', '>=', fields.Datetime.now()),
            ('start', '<', fields.Datetime.now() + timedelta(days=7)),
            ('partner_ids', 'in', (agent.user_id.partner_id | self.env.user.partner_id).ids)], order='start')
        if not events:
            return {'say': _("No client meetings are booked for the next 7 days.")}
        lines = ['; '.join(f"{self._who(e.opportunity_id)}, {agent._slot_label(e.start)}" for e in events[:4])]
        return {'say': _("%(count)s client meetings in the next 7 days: %(list)s.", count=len(events), list=lines[0]),
                'cards': [self._lead_card(e.opportunity_id) for e in events[:4]]}

    def _do_capacity(self, agent, text, context):
        service = self.env['sales.rep.service']._match(text, self.env.company, minimum=1)
        services = service or self.env['sales.rep.service'].search(self._mine() + [('staff_ids', '!=', False)], limit=3)
        if not services:
            return {'say': _("No delivery team is set on any service yet, so I can't tell.")}
        return {'say': ' '.join(s._capacity()['text'] for s in services)}

    def _do_signals(self, agent, text, context):
        signals = self.env['sales.rep.signal'].search(self._mine() + [('state', '=', 'new')], limit=6)
        if not signals:
            feeds = self.env['sales.rep.feed'].search_count(self._mine())
            return {'say': _("No new signals.") if feeds else _("No signal sources are set up yet. Add one under Signals.")}
        total = self.env['sales.rep.signal'].search_count(self._mine() + [('state', '=', 'new')])
        return {'say': _("%(count)s new signals. The latest: %(name)s.", count=total, name=signals[0].name),
                'cards': [{'type': 'record', 'id': s.id, 'model': 'sales.rep.signal', 'title': s.name,
                           'subtitle': s.service_id.name or '', 'note': (s.summary or '')[:160]} for s in signals]}

    def _do_unanswered(self, agent, text, context):
        messages = self.env['sales.rep.message'].search([
            ('author', '=', 'agent'), ('known', '=', False), ('conversation_id.company_id', '=', self.env.company.id)],
            order='id desc', limit=5)
        if not messages:
            return {'say': _("I had an approved answer for every client question so far.")}
        cards = []
        for message in messages:
            asked = self.env['sales.rep.message'].search([
                ('conversation_id', '=', message.conversation_id.id), ('author', '=', 'visitor'), ('id', '<', message.id)],
                order='id desc', limit=1)
            cards.append({'type': 'record', 'id': message.conversation_id.id, 'model': 'sales.rep.conversation',
                          'title': asked.body or _("Question"), 'subtitle': _("No approved answer"), 'note': ''})
        return {'say': _("These recent questions had no approved answer. Add one under Knowledge and I'll use it next time."), 'cards': cards}

    def _do_brief(self, agent, text, context):
        leads = self._do_leads(agent, _("today"), context)
        waiting = self.env['sales.rep.outreach'].search_count(self._mine() + [('state', '=', 'to_approve')])
        replies = self.env['sales.rep.outreach'].search_count(self._mine() + [('replied_at', '>=', self._day_start(1))])
        parts = [leads['say'],
                 _("%s people replied since yesterday.", replies) if replies else '',
                 _("%s messages need your approval.", waiting) if waiting else _("Nothing needs your approval."),
                 self._do_meetings(agent, '', context)['say']]
        return dict(leads, say=' '.join(filter(None, parts)))
