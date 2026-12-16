# -*- coding: utf-8 -*-
from odoo import _, api, fields, models

# Meta standard question keys -> suggested CRM targets
STANDARD_KEYS = {
    'full_name': ('field', 'contact_name'),
    'name': ('field', 'contact_name'),
    'first_name': ('first_name', None),
    'last_name': ('last_name', None),
    'email': ('field', 'email_from'),
    'work_email': ('field', 'email_from'),
    'phone_number': ('field', 'phone'),
    'phone': ('field', 'phone'),
    'work_phone_number': ('field', 'phone'),
    'company_name': ('field', 'partner_name'),
    'company': ('field', 'partner_name'),
    'job_title': ('field', 'function'),
    'street_address': ('field', 'street'),
    'city': ('field', 'city'),
    'zip_code': ('field', 'zip'),
    'post_code': ('field', 'zip'),
    'zip': ('field', 'zip'),
    'state': ('field', 'state_id'),
    'province': ('field', 'state_id'),
    'country': ('field', 'country_id'),
    'website': ('field', 'website'),
}


class ZivoitMetaForm(models.Model):
    _name = 'zivoit.meta.form'
    _description = 'Meta Lead Form'
    _order = 'page_id, name'

    name = fields.Char(required=True)
    form_id = fields.Char('Form ID', required=True, index=True)
    account_id = fields.Many2one('zivoit.meta.account', required=True, ondelete='cascade', index=True)
    page_id = fields.Many2one('zivoit.meta.page', ondelete='set null', index=True,
                              domain="[('account_id', '=', account_id)]")
    company_id = fields.Many2one(related='account_id.company_id', store=True)
    active = fields.Boolean(default=True)
    sync_enabled = fields.Boolean('Import Leads', default=True)
    status = fields.Char(default='ACTIVE')
    locale = fields.Char()
    meta_leads_count = fields.Integer('Leads on Meta', readonly=True)

    # per-form CRM overrides
    team_id = fields.Many2one('crm.team', 'Sales Team')
    user_id = fields.Many2one('res.users', 'Salesperson', domain="[('share', '=', False)]")
    tag_ids = fields.Many2many('crm.tag', 'zivoit_meta_form_tag_rel', string='Tags')
    lead_type = fields.Selection([('lead', 'Lead'), ('opportunity', 'Opportunity')],
                                 help='Leave empty to use the connection default.')

    mapping_ids = fields.One2many('zivoit.meta.field.mapping', 'form_id', 'Field Mapping')
    log_ids = fields.One2many('zivoit.meta.lead.log', 'form_id')
    lead_count = fields.Integer('Leads in Odoo', compute='_compute_lead_count')
    last_poll_ts = fields.Integer('Last Polled Lead (epoch)', copy=False)
    last_lead_at = fields.Datetime(readonly=True, copy=False)
    last_error = fields.Char(readonly=True, copy=False)

    _form_account_unique = models.Constraint('UNIQUE(account_id, form_id)',
                                             'This form already exists for the connection.')

    def _compute_lead_count(self):
        data = {}
        if self.ids:
            data = dict(self.env['zivoit.meta.lead.log']._read_group(
                [('form_id', 'in', self.ids), ('state', 'in', ('done', 'merged'))], ['form_id'], ['__count']))
        for rec in self:
            rec.lead_count = data.get(rec, 0)

    @api.depends('name', 'page_id.name')
    def _compute_display_name(self):
        for rec in self:
            rec.display_name = rec.name if not rec.page_id else '%s (%s)' % (rec.name, rec.page_id.name)

    # ------------------------------------------------------------ mapping
    def _sync_questions(self, questions):
        """Create a mapping line for every new question of the form, pre-filled with a smart target."""
        Mapping = self.env['zivoit.meta.field.mapping'].sudo()
        Fields = self.env['ir.model.fields'].sudo()
        for form in self:
            existing = set(form.mapping_ids.mapped('meta_key'))
            for seq, q in enumerate(questions):
                key = q.get('key') or q.get('id')
                if not key or key in existing:
                    continue
                vals = {'form_id': form.id, 'sequence': seq + 1, 'meta_key': key,
                        'meta_label': q.get('label') or key, 'question_type': q.get('type')}
                vals.update(Mapping._suggest_target(key, q.get('type'), Fields))
                Mapping.create(vals)
                existing.add(key)

    def _ensure_mapping_from_answers(self, answers):
        """Learn questions on the fly from incoming leads (e.g. forms created after the last sync)."""
        self.ensure_one()
        missing = [{'key': k, 'label': k} for k in answers if k not in self.mapping_ids.mapped('meta_key')]
        if missing:
            self._sync_questions(missing)

    def action_reset_mapping(self):
        for form in self:
            Fields = self.env['ir.model.fields'].sudo()
            for line in form.mapping_ids:
                line.write(line._suggest_target(line.meta_key, line.question_type, Fields))

    def action_open_logs(self):
        self.ensure_one()
        action = self.env['ir.actions.act_window']._for_xml_id('zivoit_meta_leads.action_meta_lead_log')
        action['domain'] = [('form_id', '=', self.id)]
        return action

    def action_open_simulator(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window', 'name': _('Send Test Lead'),
            'res_model': 'zivoit.meta.simulate.wizard', 'view_mode': 'form', 'target': 'new',
            'context': {'default_account_id': self.account_id.id, 'default_form_id': self.id},
        }
