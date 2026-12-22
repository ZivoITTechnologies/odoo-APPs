import re
from datetime import datetime

import pytz

from odoo import api, fields, models, _
from odoo.tools import email_normalize

MONEY = re.compile(
    r"(?:₹|\$|€|£|\b(?:rs\.?|inr|usd|eur|gbp|aed))\s?\d[\d,.]*|"
    r"\b\d[\d,.]*\s?(?:k\b|lakhs?|crores?|rupees|dollars|euros|pounds|usd|inr|eur|gbp|aed)", re.I)
PROMISE = re.compile(
    r"\b(guarantee[ds]?|risk[- ]free|100\s?%|discount\w*|free of charge|fixed price|lowest price|best price|money back)", re.I)


class SalesRepGate(models.AbstractModel):
    _name = 'sales.rep.gate'
    _description = 'Rules checked before anyone is contacted'

    @api.model
    def _check(self, agent, channel, lead, text=''):
        """Return a list of (level, message), where level is 'block' or 'warn'."""
        found = []
        block = lambda message: found.append(('block', message))
        warn = lambda message: found.append(('warn', message))
        email, phone, country = lead.email_from, lead.phone, lead.country_id
        Permission = self.env['sales.rep.permission']

        # 1. Can we reach them at all?
        if channel == 'email' and not email_normalize(email or ''):
            block(_("The lead has no valid email address."))
        if channel in ('ai_call', 'human_call') and not phone:
            block(_("The lead has no phone number."))

        # 2. Did they say stop, or say yes?
        permission = Permission._lookup(agent.company_id, channel, email, phone)
        if permission.status == 'denied':
            block(_("This contact asked not to be contacted (%s).", permission.evidence or _("no note")))
        elif channel == 'email' and email_normalize(email or '') and self.env['mail.blacklist'].sudo().search_count(
                [('email', '=', email_normalize(email)), ('active', '=', True)]):
            block(_("This email address is on Odoo's blacklist."))
        allowed = permission.status == 'allowed'

        # 3. What does their country require?
        if channel == 'ai_call' and not allowed:
            block(_("The AI agent may only call people who asked for a call or gave consent. A person can call instead."))
        elif channel != 'linkedin' and not allowed:
            if not country:
                block(_("Set the lead's country first, so the right contact rule applies."))
            else:
                rule = self.env['sales.rep.country.rule']._find(country, channel)
                if not rule:
                    block(_("There is no %(channel)s rule for %(country)s yet. Add one under Rules.",
                            channel=channel.replace('_', ' '), country=country.name))
                elif rule.needs_permission:
                    block(_("%(country)s needs recorded permission first. %(note)s", country=country.name, note=rule.note or ''))
                else:
                    if rule.note:
                        warn(rule.note)
                    if not rule.confirmed:
                        warn(_("Your lawyer has not confirmed the rule for %s.", country.name))

        # 4. Is it a reasonable hour, and are we under today's limit?
        if channel in ('ai_call', 'human_call') and not self._calling_hours(agent, country):
            (block if channel == 'ai_call' else warn)(_("It is outside calling hours where the client is."))
        if channel == 'email':
            sent = self.env['sales.rep.outreach'].sudo().search_count([
                ('company_id', '=', agent.company_id.id), ('channel', '=', 'email'), ('kind', '!=', 'reply'),
                ('sent_at', '>=', fields.Datetime.now().replace(hour=0, minute=0, second=0))])
            if not allowed and sent >= agent.daily_email_limit:
                block(_("Today's limit of %s outreach emails is reached.", agent.daily_email_limit))

        # 5. Does the text promise anything it should not?
        for problem in self._check_text(agent, text):
            block(problem)
        return found

    @api.model
    def _check_text(self, agent, text):
        problems = []
        domain = [('company_id', 'in', [agent.company_id.id, False])]
        notes = ' '.join(self.env['sales.rep.service'].sudo().search(domain).mapped(lambda s: s.price_note or ''))
        clean = lambda value: re.sub(r"[\s,]+", '', value.lower()).rstrip('.')
        approved = {clean(m.group()) for m in MONEY.finditer(notes)}
        for amount in {m.group().strip() for m in MONEY.finditer(text or '')}:
            if clean(amount) not in approved:
                problems.append(_("It mentions a price that is not on the approved list: %s", amount))
        for promise in {m.group() for m in PROMISE.finditer(text or '')}:
            if promise.lower() not in notes.lower():
                problems.append(_("It makes a commitment only a person can make: %s", promise))
        for proof in self.env['sales.rep.proof'].sudo().search(domain + [('client_name', '!=', False)]):
            if not (proof.can_name_client and proof.approved) and re.search(
                    rf"\b{re.escape(proof.client_name)}\b", text or '', re.I):
                problems.append(_("It names %s, who has not agreed to be named.", proof.client_name))
        return problems

    @api.model
    def _calling_hours(self, agent, country):
        """Inside calling hours in every time zone of the client's country."""
        zones = pytz.country_timezones.get(country.code or '', []) if country else []
        zones = zones or [agent._tz().zone]
        if len(zones) > 12:  # US and Russia list many historic zones; compare the mainland extremes
            zones = {'US': ['America/New_York', 'America/Los_Angeles']}.get(country.code, zones)
        for zone in zones:
            now = datetime.now(pytz.timezone(zone))
            if now.weekday() >= 6 or not agent.call_start <= now.hour + now.minute / 60 < agent.call_end:
                return False
        return True

    @api.model
    def _summary(self, checks):
        return '\n'.join(('✕ ' if level == 'block' else '! ') + message for level, message in checks) or _("✓ All rules passed")
