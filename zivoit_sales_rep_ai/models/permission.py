from odoo import api, fields, models, _
from odoo.exceptions import ValidationError
from odoo.tools import email_normalize

CHANNELS = [
    ('email', 'Email'),
    ('ai_call', 'Call by the AI agent'),
    ('human_call', 'Call by a person'),
    ('linkedin', 'LinkedIn'),
]


class SalesRepPermission(models.Model):
    """Append-only: the newest entry for a contact and channel decides."""
    _name = 'sales.rep.permission'
    _description = 'Contact permission'
    _order = 'id desc'
    _rec_name = 'contact'

    contact = fields.Char(compute='_compute_contact')
    lead_id = fields.Many2one('crm.lead', ondelete='set null')
    company_id = fields.Many2one('res.company', required=True, default=lambda s: s.env.company)
    email = fields.Char()
    email_key = fields.Char(compute='_compute_email_key', store=True, index=True)
    phone = fields.Char(help="With country code, for example +919876543210")
    phone_key = fields.Char(compute='_compute_phone_key', store=True, index=True)
    channel = fields.Selection(CHANNELS + [('all', 'All channels')], required=True)
    status = fields.Selection([('allowed', 'Allowed'), ('denied', 'Do not contact')], required=True)
    basis = fields.Selection([
        ('asked', 'They contacted us or asked for it'),
        ('consent', 'They gave consent'),
        ('optout', 'They asked us to stop'),
        ('internal', 'Our own decision'),
    ], required=True)
    evidence = fields.Char(help="Where and how this was recorded")
    valid_until = fields.Date()

    @api.depends('email', 'phone')
    def _compute_contact(self):
        for rec in self:
            rec.contact = rec.email or rec.phone or _("Unknown")

    @api.depends('email')
    def _compute_email_key(self):
        for rec in self:
            rec.email_key = email_normalize(rec.email) or False

    @api.depends('phone')
    def _compute_phone_key(self):
        for rec in self:
            rec.phone_key = self._phone_key(rec.phone)

    @api.model
    def _phone_key(self, phone):
        digits = ''.join(c for c in phone or '' if c.isdigit())
        return digits[-10:] if len(digits) >= 8 else False

    @api.constrains('email', 'phone', 'status', 'basis', 'evidence')
    def _check_complete(self):
        for rec in self:
            if not (rec.email_key or rec.phone_key):
                raise ValidationError(_("Give a valid email address or phone number."))
            if rec.status == 'allowed' and rec.basis not in ('asked', 'consent'):
                raise ValidationError(_("Contact is allowed only when the person asked for it or consented."))
            if rec.status == 'allowed' and not (rec.evidence or '').strip():
                raise ValidationError(_("Note where the permission came from."))

    @api.model
    def _lookup(self, company, channel, email=None, phone=None):
        """Newest valid entry for this contact. A phone opt-out also stops email, and the reverse."""
        keys = []
        if email_normalize(email or ''):
            keys.append(('email_key', '=', email_normalize(email)))
        if self._phone_key(phone):
            keys.append(('phone_key', '=', self._phone_key(phone)))
        if not keys:
            return self.browse()
        domain = [('company_id', '=', company.id), ('channel', 'in', [channel, 'all'])]
        domain += (['|'] if len(keys) == 2 else []) + keys
        today = fields.Date.context_today(self)
        for rec in self.sudo().search(domain, order='id desc', limit=20):
            if rec.status == 'denied' or not rec.valid_until or rec.valid_until >= today:
                return rec
        return self.browse()

    @api.model
    def _log(self, company, channel, status, basis, evidence, email=None, phone=None, lead=None):
        if not (email_normalize(email or '') or self._phone_key(phone)):
            return self.browse()
        return self.sudo().create({
            'company_id': company.id, 'channel': channel, 'status': status, 'basis': basis,
            'evidence': evidence, 'email': email, 'phone': phone, 'lead_id': lead.id if lead else False})


class SalesRepCountryRule(models.Model):
    _name = 'sales.rep.country.rule'
    _description = 'Country contact rule'
    _order = 'channel, id'

    name = fields.Char(required=True)
    country_ids = fields.Many2many('res.country', required=True)
    channel = fields.Selection(CHANNELS, required=True)
    needs_permission = fields.Boolean('Needs recorded permission')
    note = fields.Char('What to check')
    source_url = fields.Char('Source')
    confirmed = fields.Boolean('Confirmed by our lawyer')

    @api.model
    def _find(self, country, channel):
        return self.sudo().search([('country_ids', 'in', country.ids), ('channel', '=', channel)],
                                  order='needs_permission desc, id', limit=1) if country else self.browse()
