# -*- coding: utf-8 -*-
import logging
from datetime import timedelta

from odoo import _, api, fields, models

from .meta_api import MetaApiError, sha256_normalized

_logger = logging.getLogger(__name__)


class ZivoitMetaCapiMapping(models.Model):
    _name = 'zivoit.meta.capi.mapping'
    _description = 'Conversions API Stage Event'
    _order = 'sequence, id'

    sequence = fields.Integer(default=10)
    account_id = fields.Many2one('zivoit.meta.account', required=True, ondelete='cascade', index=True)
    trigger = fields.Selection([
        ('stage', 'Lead enters stage'),
        ('won', 'Lead is won'),
        ('lost', 'Lead is lost'),
    ], default='stage', required=True)
    stage_id = fields.Many2one('crm.stage', 'Stage')
    event_name = fields.Char('Meta Event Name', required=True, default='QualifiedLead',
                             help='Name of the CRM stage event in Meta Events Manager, '
                                  'e.g. Lead, QualifiedLead, Converted.')


class ZivoitMetaCapiEvent(models.Model):
    _name = 'zivoit.meta.capi.event'
    _description = 'Conversions API Event'
    _order = 'id desc'

    account_id = fields.Many2one('zivoit.meta.account', required=True, ondelete='cascade', index=True)
    company_id = fields.Many2one(related='account_id.company_id', store=True)
    lead_id = fields.Many2one('crm.lead', ondelete='set null', index=True)
    event_name = fields.Char(required=True)
    event_time = fields.Datetime(required=True, default=fields.Datetime.now)
    state = fields.Selection([('pending', 'Pending'), ('sent', 'Sent'), ('failed', 'Failed')],
                             default='pending', required=True, index=True)
    attempts = fields.Integer()
    response = fields.Text(readonly=True)

    def _build_payload(self):
        self.ensure_one()
        lead = self.lead_id
        user_data = {'lead_id': int(lead.meta_leadgen_id) if (lead.meta_leadgen_id or '').isdigit()
                     else lead.meta_leadgen_id}
        if self.account_id.capi_send_user_data:
            email = sha256_normalized(lead.email_from)
            phone_digits = ''.join(c for c in (lead.phone or '') if c.isdigit())
            if email:
                user_data['em'] = [email]
            if phone_digits:
                user_data['ph'] = [sha256_normalized(phone_digits)]
        return {
            'event_name': self.event_name,
            'event_time': int(self.event_time.timestamp()),
            'action_source': 'system_generated',
            'user_data': user_data,
            'custom_data': {'event_source': 'crm', 'lead_event_source': 'Odoo CRM (ZivoIT)'},
        }

    def _send(self):
        for event in self:
            account = event.account_id.sudo()
            if not (account.capi_enabled and account.capi_dataset_id and
                    (account.capi_access_token or account.access_token)) or not event.lead_id:
                event.write({'state': 'failed', 'response': _('Conversions API is not configured.')})
                continue
            try:
                res = account._client().send_conversion_events(
                    account.capi_dataset_id, account.capi_access_token or account.access_token,
                    [event._build_payload()], test_event_code=account.capi_test_event_code or None)
            except MetaApiError as e:
                event.write({'attempts': event.attempts + 1, 'response': str(e),
                             'state': 'failed' if (event.attempts + 1 >= 5 or not e.retryable) else 'pending'})
                continue
            event.write({'state': 'sent', 'attempts': event.attempts + 1, 'response': str(res)})
            event.lead_id.sudo().write({'meta_capi_last_event': event.event_name})

    def action_retry(self):
        self.write({'state': 'pending'})
        self._send()

    @api.model
    def _cron_send(self, limit=200):
        events = self.search([('state', '=', 'pending'),
                              ('create_date', '>=', fields.Datetime.now() - timedelta(days=7))], limit=limit)
        events._send()
