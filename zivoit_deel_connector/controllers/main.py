# -*- coding: utf-8 -*-
import json
import logging

from odoo import http
from odoo.http import request

from ..models.deel_api import verify_signature

_logger = logging.getLogger(__name__)


class DeelWebhookController(http.Controller):

    @http.route('/deel/webhook/<string:token>', type='http', auth='public', methods=['POST'],
                csrf=False, save_session=False)
    def deel_webhook(self, token, **kwargs):
        backend = request.env['deel.backend'].sudo().search(
            [('webhook_token', '=', token), ('webhook_enabled', '=', True)], limit=1)
        if not backend:
            return request.make_json_response({'status': 'unknown endpoint'}, status=404)

        raw_body = request.httprequest.get_data() or b''
        signature = request.httprequest.headers.get('x-deel-signature', '')
        signing_key = backend.webhook_signing_key
        signature_valid = verify_signature(signing_key, raw_body, signature) if signing_key else False
        if signing_key and not signature_valid:
            _logger.warning('Deel webhook rejected: invalid signature for backend %s', backend.id)
            return request.make_json_response({'status': 'invalid signature'}, status=401)

        try:
            payload = json.loads(raw_body.decode('utf-8') or '{}')
        except (ValueError, UnicodeDecodeError):
            return request.make_json_response({'status': 'invalid json'}, status=400)

        data = payload.get('data') if isinstance(payload.get('data'), dict) else payload
        meta = data.get('meta') or {}
        event_type = (meta.get('event_type') or data.get('event_type') or payload.get('event_type')
                      or payload.get('type') or 'unknown')
        event_id = meta.get('event_id') or meta.get('id') or payload.get('id')

        Event = request.env['deel.webhook.event'].sudo()
        if event_id and Event.search_count([('backend_id', '=', backend.id), ('event_id', '=', event_id)]):
            return request.make_json_response({'status': 'duplicate'})

        event = Event.create({
            'backend_id': backend.id,
            'event_type': event_type,
            'event_id': event_id,
            'signature_valid': signature_valid,
            'payload': json.dumps(payload, indent=1)[:100000],
        })
        event.action_process()
        return request.make_json_response({'status': event.state, 'event': event.id})
