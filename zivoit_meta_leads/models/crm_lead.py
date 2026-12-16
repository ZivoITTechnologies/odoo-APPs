# -*- coding: utf-8 -*-
from odoo import _, api, fields, models


class CrmLead(models.Model):
    _inherit = 'crm.lead'

    meta_leadgen_id = fields.Char('Meta Lead ID', index='btree_not_null', copy=False, readonly=True)
    meta_account_id = fields.Many2one('zivoit.meta.account', 'Meta Connection', copy=False, readonly=True,
                                      index='btree_not_null')
    meta_log_id = fields.Many2one('zivoit.meta.lead.log', 'Meta Event', copy=False, readonly=True)
    meta_form_id = fields.Many2one('zivoit.meta.form', 'Meta Lead Form', copy=False, readonly=True)
    meta_page_id = fields.Many2one('zivoit.meta.page', 'Meta Page', copy=False, readonly=True)
    meta_platform = fields.Selection([('fb', 'Facebook'), ('ig', 'Instagram'), ('other', 'Other')],
                                     'Meta Platform', copy=False, readonly=True)
    meta_is_organic = fields.Boolean('Organic Lead', copy=False, readonly=True)
    meta_campaign_name = fields.Char('Meta Campaign', copy=False, readonly=True)
    meta_adset_name = fields.Char('Meta Ad Set', copy=False, readonly=True)
    meta_ad_name = fields.Char('Meta Ad', copy=False, readonly=True)
    meta_ad_id = fields.Char('Meta Ad ID', copy=False, readonly=True)
    meta_created_time = fields.Datetime('Submitted on Meta', copy=False, readonly=True)
    meta_response_seconds = fields.Integer(
        'Speed to Lead (s)', copy=False, readonly=True,
        help='Seconds between the form submission on Meta and the creation of the lead in Odoo.')
    meta_answers_html = fields.Html('Meta Form Answers', copy=False, readonly=True, sanitize=True)
    meta_consents = fields.Char('Consents', copy=False, readonly=True)
    meta_capi_last_event = fields.Char('Last CAPI Event', copy=False, readonly=True)
    meta_event_count = fields.Integer(compute='_compute_meta_event_count')

    def _compute_meta_event_count(self):
        data = {}
        if self.ids:
            data = dict(self.env['zivoit.meta.lead.log'].sudo()._read_group(
                [('lead_id', 'in', self.ids)], ['lead_id'], ['__count']))
        for lead in self:
            lead.meta_event_count = data.get(lead, 0)

    def action_open_meta_events(self):
        self.ensure_one()
        action = self.env['ir.actions.act_window']._for_xml_id('zivoit_meta_leads.action_meta_lead_log')
        action['domain'] = [('lead_id', '=', self.id)]
        return action

    # ------------------------------------------------- Conversions API hook
    def _meta_status(self):
        return {lead.id: {'stage': lead.stage_id.id, 'won': lead.stage_id.is_won,
                          'lost': not lead.active and lead.probability == 0} for lead in self}

    def write(self, vals):
        watch = {'stage_id', 'active', 'probability'} & set(vals)
        meta_leads = self.filtered('meta_account_id') if watch else self.browse()
        before = meta_leads._meta_status() if meta_leads else {}
        res = super().write(vals)
        if meta_leads:
            meta_leads._meta_queue_capi_events(before)
        return res

    def _meta_queue_capi_events(self, before):
        Event = self.env['zivoit.meta.capi.event'].sudo()
        created = Event
        after = self._meta_status()
        for lead in self:
            account = lead.meta_account_id.sudo()
            if not account.capi_enabled or not account.capi_mapping_ids:
                continue
            old, new = before.get(lead.id, {}), after[lead.id]
            for mapping in account.capi_mapping_ids:
                fire = (
                    (mapping.trigger == 'stage' and mapping.stage_id and new['stage'] != old.get('stage')
                     and new['stage'] == mapping.stage_id.id)
                    or (mapping.trigger == 'won' and new['won'] and not old.get('won'))
                    or (mapping.trigger == 'lost' and new['lost'] and not old.get('lost'))
                )
                if fire:
                    created |= Event.create({'account_id': account.id, 'lead_id': lead.id,
                                             'event_name': mapping.event_name})
        if created:
            cron = self.env.ref('zivoit_meta_leads.ir_cron_meta_capi_send', raise_if_not_found=False)
            if cron:
                cron.sudo()._trigger()
        return created
