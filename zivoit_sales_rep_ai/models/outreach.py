import re
import secrets
from datetime import timedelta
from urllib.parse import quote

from markupsafe import Markup

from odoo import api, fields, models, _
from odoo.exceptions import AccessError, UserError
from odoo.tools import email_normalize, plaintext2html


class SalesRepOutreach(models.Model):
    _name = 'sales.rep.outreach'
    _description = 'Outreach message'
    _inherit = ['mail.thread']
    _order = 'id desc'
    _rec_name = 'subject'

    lead_id = fields.Many2one('crm.lead', required=True, ondelete='cascade', index=True)
    company_id = fields.Many2one('res.company', required=True, default=lambda s: s.env.company)
    partner_name = fields.Char(related='lead_id.partner_name', string='Client')
    channel = fields.Selection([('email', 'Email'), ('linkedin', 'LinkedIn'), ('human_call', 'Call brief')], required=True)
    kind = fields.Selection([('first', 'First contact'), ('followup', 'Follow-up'), ('reply', 'Reply to enquiry')],
                            default='first', required=True)
    subject = fields.Char(required=True)
    body = fields.Text(required=True)
    why = fields.Char('Why this lead')
    proof_id = fields.Many2one('sales.rep.proof', 'Proof used')
    state = fields.Selection([
        ('draft', 'Draft'), ('to_approve', 'Waiting for approval'), ('ready', 'Ready for a person'),
        ('sent', 'Sent'), ('replied', 'Replied'), ('failed', 'Failed'), ('cancelled', 'Cancelled'),
    ], default='draft', required=True, tracking=True, index=True, copy=False)
    gate_note = fields.Text('Rules check', compute='_compute_gate')
    gate_blocked = fields.Boolean(compute='_compute_gate')
    approved_by = fields.Many2one('res.users', readonly=True, copy=False)
    sent_at = fields.Datetime(readonly=True, copy=False)
    replied_at = fields.Datetime(readonly=True, copy=False)
    failure = fields.Char(readonly=True, copy=False)
    token = fields.Char(copy=False, groups='base.group_system', default=lambda s: secrets.token_urlsafe(24))

    @api.depends('state', 'body', 'subject', 'channel', 'lead_id.email_from', 'lead_id.phone', 'lead_id.country_id')
    def _compute_gate(self):
        for rec in self:
            rec.gate_note, rec.gate_blocked = '', False
            if rec.state in ('draft', 'to_approve', 'ready', 'failed') and rec.lead_id:
                checks = rec._checks()
                rec.gate_note = self.env['sales.rep.gate']._summary(checks)
                rec.gate_blocked = any(level == 'block' for level, _message in checks)

    def _agent(self):
        self.ensure_one()
        agent = self.env['sales.rep.agent']._get_agent(self.company_id)
        if not agent:
            raise UserError(_("Set up your sales rep first, under Sales Rep AI > Settings."))
        return agent

    def _checks(self):
        self.ensure_one()
        agent = self.env['sales.rep.agent']._get_agent(self.company_id)
        if not agent:
            return [('block', _("No active sales rep is set up for this company."))]
        # A call brief is read by a colleague, so only the contact rules apply to it.
        text = '' if self.channel == 'human_call' else f"{self.subject}\n{self.body}"
        return self.env['sales.rep.gate']._check(agent, self.channel, self.lead_id.sudo(), text)

    @api.model_create_multi
    def create(self, vals_list):
        if not self.env.su:
            for vals in vals_list:
                vals['state'] = 'draft'
                for key in ('approved_by', 'sent_at', 'replied_at'):
                    vals.pop(key, None)
        return super().create(vals_list)

    def write(self, vals):
        if not self.env.su and {'state', 'approved_by', 'sent_at', 'replied_at'} & set(vals):
            raise AccessError(_("Use the buttons to move a message forward."))
        if {'subject', 'body', 'lead_id', 'channel'} & set(vals):
            if any(rec.state in ('sent', 'replied') for rec in self):
                raise UserError(_("A sent message cannot be changed."))
            # An approval covers only the words that were approved.
            approved = self.filtered(lambda r: r.state in ('to_approve', 'ready', 'failed', 'cancelled'))
            if approved and 'state' not in vals:
                super(SalesRepOutreach, approved.sudo()).write({'state': 'draft', 'approved_by': False})
        return super().write(vals)

    # ------------------------------------------------------------------
    # Writing
    # ------------------------------------------------------------------
    @api.model
    def _draft(self, lead, channel, kind='first', short=False):
        lead.ensure_one()
        agent = lead._sr_agent()
        existing = lead.sr_outreach_ids.filtered(
            lambda o: o.channel == channel and o.state in ('draft', 'to_approve', 'ready'))
        if existing and kind == 'first':
            return existing[0]
        if not lead.sr_scored_at:
            lead._sr_score_now()
        vals = self._compose(agent, lead, channel, kind, short)
        return self.create(dict(vals, lead_id=lead.id, channel=channel, kind=kind,
                                company_id=agent.company_id.id, why=lead._sr_reason_sentence()))

    @api.model
    def _compose(self, agent, lead, channel, kind, short=False):
        service = lead.sr_service_id.sudo()
        company = lead.partner_name or _("your company")
        hello = _("Hi %s,", (lead.contact_name or '').split(' ')[0]) if lead.contact_name else _("Hello,")
        text = ' '.join(filter(None, [lead.name, lead.sr_signal, lead.sr_need, lead.partner_name]))
        proof = self.env['sales.rep.proof']._best(agent.company_id, service, text)
        signature = f"{(lead.user_id or agent.user_id).name}\n{agent.business_name}"
        if channel == 'human_call':
            return self._compose_brief(agent, lead, service, proof)
        if channel == 'email' and not service:
            raise UserError(_("Choose the service this lead needs, so the message can be specific."))
        signal = (lead.sr_signal or '').strip().rstrip('.')
        if re.match(r"(you|your)\b", signal, re.I):
            noticed = _("I noticed that %s.", signal[0].lower() + signal[1:])
        else:
            noticed = _("I came across this: \"%s\".", signal) if signal else ''
        problem = _("Teams at this stage often struggle with %s.", service.problem.rstrip('.')) if service.problem else ''
        # First sentence of the approved description; colons introduce detail that is too long here.
        what = re.split(r"(?<=[.!?])\s", (service.description or service.summary or '').strip())[0].split(':')[0].rstrip('.') + '.'
        we_do = _("I work with %(us)s. %(what)s", us=agent.business_name, what=what) if service else ''
        ask = _("Would a %s-minute call next week be useful?", round(agent.meeting_duration * 60))
        if channel == 'linkedin':
            body = ' '.join(filter(None, [hello, noticed, _("We help companies with %s. Open to connecting?", service.name)
                                          if service else _("I'd like to connect.")]))
            return {'subject': _("LinkedIn note to %s", lead.contact_name or company), 'body': body[:300], 'proof_id': False}
        if kind == 'followup':
            body = [hello, _("I wrote last week about %s and wanted to check whether it reached the right person.", service.name),
                    ask, signature]
            return {'subject': _("Following up: %(service)s for %(company)s", service=service.name, company=company),
                    'body': '\n\n'.join(filter(None, body)), 'proof_id': False}
        opening = ' '.join(filter(None, [noticed, '' if short else problem]))
        body = [hello, opening, we_do, '' if short or not proof else proof._sentence(), ask, signature]
        vals = {'subject': _("%(service)s for %(company)s", service=service.name, company=company),
                'body': '\n\n'.join(filter(None, body)), 'proof_id': proof.id if proof and not short else False}
        return self._polish(agent, vals, short)

    @api.model
    def _polish(self, agent, vals, short):
        """Let the AI model improve the wording, and keep it only if it added no facts."""
        if agent.ai_provider == 'none':
            return vals
        reply = self.env['sales.rep.llm']._complete(agent, (
            "You edit short business emails. Rewrite DRAFT so it reads like one person writing to another: plain, "
            f"specific, {'under 60' if short else 'under 110'} words, one question at the end. Keep the greeting and the "
            "signature exactly. Use only facts in DRAFT; add no numbers, names, prices or promises. Return only the email."),
            f"DRAFT:\n{vals['body']}", max_tokens=500)
        if reply and vals['body'].split('\n')[0] in reply and not self.env['sales.rep.knowledge']._adds_facts(reply, vals['body']):
            return dict(vals, body=reply)
        return vals

    @api.model
    def _compose_brief(self, agent, lead, service, proof):
        lines = [
            _("WHO"), f"{lead.contact_name or _('Name not known')}, {lead.function or _('role not known')}, {lead.partner_name or ''}",
            '', _("WHY NOW"), lead.sr_signal or lead._sr_reason_sentence(),
            '', _("OPEN WITH"),
            _("\"Hello, this is <your name> from %s. Is this a good moment for one short question?\"", agent.business_name),
            '', _("ASK")]
        done = lead.sr_answer_ids.question_id
        lines += [f"- {q.name}" for q in service.question_ids if q not in done][:5] or [_("- What are you using today, and what is missing?")]
        lines += ['', _("PROOF YOU MAY USE"), proof._sentence() if proof else _("No approved project matches. Do not improvise one."),
                  '', _("START DATE"), service._capacity()['text'] if service else _("Choose a service first."),
                  '', _("DO NOT"), _("Quote a price, promise a date or offer a discount on this call.")]
        return {'subject': _("Call brief: %s", lead.partner_name or lead.contact_name or lead.name),
                'body': '\n'.join(lines), 'proof_id': proof.id if proof else False}

    def action_shorten(self):
        self.ensure_one()
        if self.channel != 'email' or self.state not in ('draft', 'to_approve'):
            raise UserError(_("Only an unsent email can be shortened."))
        vals = self._compose(self._agent(), self.lead_id, 'email', self.kind, short=True)
        self.write({'body': vals['body'], 'proof_id': vals['proof_id']})

    # ------------------------------------------------------------------
    # Approval and sending
    # ------------------------------------------------------------------
    def _raise_if_blocked(self):
        for rec in self:
            blocks = [message for level, message in rec._checks() if level == 'block']
            if blocks:
                raise UserError(_("This cannot go out yet:\n- %s", '\n- '.join(blocks)))

    def action_submit(self):
        self.check_access('write')
        for rec in self.filtered(lambda r: r.state in ('draft', 'failed')):
            rec.sudo().write({'state': 'to_approve'})

    def action_approve(self):
        """Approve, then send email at once or hand the message to a person."""
        if not self.env.user.has_group('zivoit_sales_rep_ai.group_manager'):
            raise AccessError(_("Only a Sales Rep AI manager can approve messages."))
        self.check_access('write')
        for rec in self:
            if rec.state not in ('draft', 'to_approve', 'failed'):
                raise UserError(_("This message is already %s.", dict(self._fields['state'].selection)[rec.state].lower()))
            rec._raise_if_blocked()
            rec.sudo().write({'approved_by': self.env.uid, 'failure': False})
            if rec.channel == 'email':
                rec._send_email()
            else:
                rec.sudo().write({'state': 'ready'})

    def action_cancel(self):
        self.check_access('write')
        self.filtered(lambda r: r.state not in ('sent', 'replied')).sudo().write({'state': 'cancelled'})

    def action_reset(self):
        self.check_access('write')
        self.filtered(lambda r: r.state in ('cancelled', 'failed', 'ready')).sudo().write({'state': 'draft', 'approved_by': False})

    def action_open_linkedin(self):
        """Open LinkedIn for the person who will send the note. Nothing is automated there."""
        self.ensure_one()
        terms = ' '.join(filter(None, [self.lead_id.contact_name, self.lead_id.partner_name]))
        return {'type': 'ir.actions.act_url', 'target': 'new',
                'url': 'https://www.linkedin.com/search/results/people/?keywords=' + quote(terms)}

    def action_mark_done(self):
        """A person confirms that they sent the note or made the call."""
        self.check_access('write')
        for rec in self:
            if rec.state != 'ready' or rec.channel == 'email':
                raise UserError(_("Approve the message first."))
            rec._raise_if_blocked()
            rec._mark_sent()
            rec.lead_id.message_post(body=_("%(what)s done by %(who)s.", who=self.env.user.name,
                                            what=dict(rec._fields['channel'].selection)[rec.channel]))

    def _mark_sent(self):
        now = fields.Datetime.now()
        self.sudo().write({'state': 'sent', 'sent_at': now})
        for lead in self.lead_id.sudo().filtered(lambda l: not l.sr_first_reply_at):
            lead.sr_first_reply_at = now

    def _send_email(self):
        self.ensure_one()
        rec = self.sudo()
        agent, lead = rec._agent(), rec.lead_id
        sender = next((s for s in (agent.email_from, agent.user_id.email_formatted, agent.company_id.email_formatted)
                       if email_normalize(s or '')), None)
        if not sender:
            rec.write({'state': 'failed', 'failure': _("No sender address. Set 'Send from' in the sales rep settings.")})
            return False
        url = f"{rec.get_base_url()}/sales_rep/stop/{rec.token}"
        address = agent.company_id.partner_id._display_address(without_company=True).replace('\n', ', ').strip(', ')
        footer = Markup('<p style="color:#6b7280;font-size:12px;margin-top:24px">%s, %s<br/><a href="%s">%s</a></p>') % (
            agent.business_name, address, url, _("Stop emails from us"))
        mail = self.env['mail.mail'].sudo().create({
            'subject': rec.subject, 'body_html': plaintext2html(rec.body) + footer,
            'body': plaintext2html(rec.body) + footer,
            'email_from': sender,
            'email_to': lead.email_from, 'model': 'crm.lead', 'res_id': lead.id, 'message_type': 'email_outgoing',
            'auto_delete': False,
            'headers': repr({'List-Unsubscribe': f'<{url}>', 'List-Unsubscribe-Post': 'List-Unsubscribe=One-Click'}),
        })
        mail.send(raise_exception=False)
        if mail.state == 'sent':
            rec._mark_sent()
        else:
            rec.write({'state': 'failed', 'failure': _(
                "The mail server did not accept it. Check the outgoing mail server in Odoo's settings. (%s)",
                mail.failure_reason or _("no details"))[:250]})
        return mail.state == 'sent'

    @api.model
    def _instant_reply(self, lead, agent):
        """Acknowledge an enquiry. Allowed without approval because they wrote to us first."""
        if any(o.kind == 'reply' for o in lead.sr_outreach_ids):
            return False
        service = lead.sr_service_id
        slots = [agent._slot_label(s) for s in agent._free_slots()]
        questions = [f"- {q.name}" for q in service.question_ids[:3]]
        body = [
            _("Hi %s,", lead.contact_name.split(' ')[0]) if lead.contact_name else _("Hello,"),
            _("Thank you for contacting %s. I'm the AI assistant here, and a colleague will also read your message.", agent.business_name),
            _("To prepare, it would help to know:\n%s", '\n'.join(questions)) if questions else '',
            _("These times are free for a call:\n%s\n\nReply with the one that suits you.", '\n'.join(f'- {s}' for s in slots)) if slots else '',
            f"{agent.name}, {_('AI assistant')}\n{agent.business_name}"]
        rec = self.sudo().create({
            'lead_id': lead.id, 'company_id': agent.company_id.id, 'channel': 'email', 'kind': 'reply',
            'subject': _("Re: %s", lead.name), 'body': '\n\n'.join(filter(None, body)), 'why': _("They contacted us first")})
        allowed = self.env['sales.rep.permission']._lookup(agent.company_id, 'email', lead.email_from, lead.phone)
        if allowed.status != 'allowed' or any(level == 'block' for level, _message in rec._checks()):
            rec.write({'state': 'to_approve'})
            return False
        return rec._send_email()

    @api.model
    def _cron_followups(self):
        """Draft follow-ups for silent leads. A person still approves each one."""
        for agent in self.env['sales.rep.agent'].search([]):
            before = fields.Datetime.now() - timedelta(days=agent.followup_days)
            leads = self.search([
                ('company_id', '=', agent.company_id.id), ('state', '=', 'sent'), ('channel', '=', 'email'),
                ('kind', '!=', 'reply'), ('sent_at', '<=', before)]).lead_id
            for lead in leads.filtered(lambda l: l.active and l.won_status == 'pending'):
                emails = lead.sr_outreach_ids.filtered(lambda o: o.channel == 'email' and o.kind != 'reply')
                if any(o.state in ('replied', 'draft', 'to_approve', 'cancelled') for o in emails):
                    continue
                if max(emails.filtered('sent_at').mapped('sent_at')) > before:
                    continue
                if len(emails.filtered(lambda o: o.kind == 'followup')) >= agent.followup_max:
                    continue
                if self.env['sales.rep.permission']._lookup(agent.company_id, 'email', lead.email_from, lead.phone).status == 'denied':
                    continue
                self._draft(lead, 'email', kind='followup').action_submit()
