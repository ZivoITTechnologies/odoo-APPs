# -*- coding: utf-8 -*-
import logging

from odoo import fields, models

_logger = logging.getLogger(__name__)


class DeelWebhookEvent(models.Model):
    _name = 'deel.webhook.event'
    _description = 'Deel Webhook Event'
    _order = 'id desc'
    _rec_name = 'event_type'

    backend_id = fields.Many2one('deel.backend', required=True, ondelete='cascade')
    company_id = fields.Many2one(related='backend_id.company_id', store=True)
    event_type = fields.Char(index=True)
    event_id = fields.Char(index=True)
    received_at = fields.Datetime(default=fields.Datetime.now)
    signature_valid = fields.Boolean()
    state = fields.Selection([
        ('received', 'Received'), ('processed', 'Processed'),
        ('ignored', 'Ignored'), ('failed', 'Failed')], default='received', required=True)
    payload = fields.Text()
    error = fields.Text()

    def action_process(self):
        for event in self:
            backend = event.backend_id.sudo().with_company(event.backend_id.company_id)
            try:
                with self.env.cr.savepoint():
                    result = backend._process_webhook_event(event)
                event.write({'state': result, 'error': False})
            except Exception as exc:  # pylint: disable=broad-except
                _logger.exception('Deel webhook %s failed', event.id)
                event.write({'state': 'failed', 'error': str(exc)})
        return True
