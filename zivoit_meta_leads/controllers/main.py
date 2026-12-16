# -*- coding: utf-8 -*-
import json
import logging

from odoo import http
from odoo.http import request

from ..models.meta_api import verify_signature

_logger = logging.getLogger(__name__)


class ZivoitMetaWebhook(http.Controller):

    @http.route('/zivoit/meta/webhook', type='http', auth='public', methods=['GET'], csrf=False, save_session=False)
    def meta_webhook_verify(self, **kwargs):
        """Meta subscription handshake (hub.challenge)."""
        mode = kwargs.get('hub.mode')
        token = kwargs.get('hub.verify_token')
        challenge = kwargs.get('hub.challenge', '')
        if mode == 'subscribe' and token:
            account = request.env['zivoit.meta.account'].sudo().search([('verify_token', '=', token)], limit=1)
            if account:
                account.message_post(body='Meta webhook verified successfully.')
                return request.make_response(challenge, headers=[('Content-Type', 'text/plain')])
        _logger.warning('Meta webhook verification refused (mode=%s)', mode)
        return request.make_response('Forbidden', status=403)

    @http.route('/zivoit/meta/webhook', type='http', auth='public', methods=['POST'], csrf=False, save_session=False)
    def meta_webhook_receive(self, **kwargs):
        body = request.httprequest.get_data() or b''
        signature = request.httprequest.headers.get('X-Hub-Signature-256', '')
        try:
            payload = json.loads(body.decode() or '{}')
        except ValueError:
            return request.make_response('Bad Request', status=400)
        if payload.get('object') not in (None, 'page'):
            return request.make_response('IGNORED', status=200)

        env = request.env(su=True)
        Account = env['zivoit.meta.account']
        page_ids = [str(e.get('id')) for e in payload.get('entry') or [] if e.get('id')]
        candidates = env['zivoit.meta.page'].search([('page_id', 'in', page_ids)]).account_id
        candidates = candidates.filtered(lambda a: a.active and a.sync_mode in ('webhook', 'both'))
        if not candidates:
            candidates = Account.search([('sync_mode', 'in', ('webhook', 'both'))])
        valid = candidates.filtered(lambda a: verify_signature(a.app_secret, body, signature))
        if not valid:
            _logger.warning('Meta webhook rejected: invalid X-Hub-Signature-256 for pages %s', page_ids)
            return request.make_response('Invalid signature', status=403)

        logs = env['zivoit.meta.lead.log']._ingest_webhook_entries(valid, payload)
        instant = logs.filtered(lambda l: l.account_id.process_instantly)
        if instant:
            instant._process()
        if logs - instant or logs.filtered(lambda l: l.state == 'pending'):
            cron = env.ref('zivoit_meta_leads.ir_cron_meta_process_queue', raise_if_not_found=False)
            if cron:
                cron._trigger()
        return request.make_response('EVENT_RECEIVED', headers=[('Content-Type', 'text/plain')])
