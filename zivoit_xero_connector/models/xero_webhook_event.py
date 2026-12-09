# -*- coding: utf-8 -*-
import logging

from odoo import api, fields, models

_logger = logging.getLogger(__name__)


class XeroWebhookEvent(models.Model):
    """Queue of Xero webhook notifications, processed asynchronously by a cron
    (Xero requires the endpoint to answer within 5 seconds)."""
    _name = 'xero.webhook.event'
    _description = 'Xero Webhook Event'
    _order = 'id desc'
    _rec_name = 'resource_id'

    instance_id = fields.Many2one('xero.instance', required=True, ondelete='cascade', index=True)
    company_id = fields.Many2one(related='instance_id.company_id', store=True)
    tenant_id = fields.Char()
    event_category = fields.Selection([('CONTACT', 'Contact'), ('INVOICE', 'Invoice'),
                                       ('CREDITNOTE', 'Credit Note'), ('OTHER', 'Other')],
                                      required=True, default='OTHER')
    event_type = fields.Char()
    resource_id = fields.Char(required=True)
    event_date = fields.Char()
    state = fields.Selection([('pending', 'Pending'), ('done', 'Processed'), ('error', 'Error'),
                              ('ignored', 'Ignored')], default='pending', required=True, index=True)
    message = fields.Text()

    @api.model
    def _register_events(self, instance, events):
        vals = []
        for ev in events or []:
            if ev.get('tenantId') and instance.tenant_id and ev['tenantId'] != instance.tenant_id:
                continue
            category = ev.get('eventCategory') or 'OTHER'
            if category not in ('CONTACT', 'INVOICE', 'CREDITNOTE'):
                category = 'OTHER'
            vals.append({
                'instance_id': instance.id,
                'tenant_id': ev.get('tenantId'),
                'event_category': category,
                'event_type': ev.get('eventType'),
                'resource_id': ev.get('resourceId') or '-',
                'event_date': ev.get('eventDateUtc'),
                'state': 'pending' if category != 'OTHER' else 'ignored',
            })
        return self.create(vals) if vals else self

    def action_process(self):
        for event in self.filtered(lambda e: e.state in ('pending', 'error')):
            inst = event.instance_id.with_company(event.instance_id.company_id)
            try:
                with self.env.cr.savepoint():
                    if event.event_category == 'CONTACT':
                        inst._import_contacts(xero_ids=[event.resource_id])
                    elif event.event_category == 'INVOICE':
                        inst._import_invoices(xero_ids=[event.resource_id])
                    elif event.event_category == 'CREDITNOTE':
                        inst._import_credit_notes(xero_ids=[event.resource_id])
                event.write({'state': 'done', 'message': False})
            except Exception as exc:
                _logger.warning('Xero webhook event %s failed: %s', event.id, exc)
                event.write({'state': 'error', 'message': str(exc)})
        return True

    @api.model
    def _cron_process_events(self):
        events = self.search([('state', '=', 'pending'),
                              ('instance_id.state', '=', 'connected')], limit=200, order='id')
        events.action_process()

    @api.autovacuum
    def _gc_old_events(self):
        limit = fields.Datetime.subtract(fields.Datetime.now(), days=30)
        self.search([('create_date', '<', limit), ('state', 'in', ('done', 'ignored'))]).unlink()
