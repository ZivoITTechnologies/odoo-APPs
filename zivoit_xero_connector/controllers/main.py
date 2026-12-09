# -*- coding: utf-8 -*-
import hmac
import json
import logging

from werkzeug.exceptions import NotFound

from odoo import http, _
from odoo.http import request

from ..models import xero_client as xc

_logger = logging.getLogger(__name__)


class XeroController(http.Controller):

    @http.route('/xero/oauth/callback', type='http', auth='user', methods=['GET'], website=False)
    def xero_oauth_callback(self, code=None, state=None, error=None, **kw):
        instance = self._instance_from_state(state)
        if not instance:
            return request.render('zivoit_xero_connector.xero_oauth_result', {
                'ok': False, 'message': _('Invalid or expired authorisation request. '
                                          'Please click "Connect to Xero" again.')})
        if error or not code:
            instance.write({'state': 'error', 'last_error': error or _('Authorisation cancelled.')})
            return self._back_to(instance)
        try:
            instance._oauth_finish(code)
        except xc.XeroApiError as exc:
            _logger.warning('Xero OAuth failed: %s', exc)
            instance.write({'state': 'error', 'last_error': str(exc)})
        return self._back_to(instance)

    def _instance_from_state(self, state):
        if not state or '-' not in state:
            return None
        inst_id = state.split('-', 1)[0]
        if not inst_id.isdigit():
            return None
        if not request.env.user.has_group('zivoit_xero_connector.group_xero_manager'):
            return None
        instance = request.env['xero.instance'].browse(int(inst_id)).exists()
        # Constant-time comparison of the CSRF state token
        if not instance or not instance.sudo().oauth_state or \
                not hmac.compare_digest(instance.sudo().oauth_state, state):
            return None
        return instance

    def _back_to(self, instance):
        action = request.env.ref('zivoit_xero_connector.action_xero_instance')
        return request.redirect('/odoo/action-%s/%s' % (action.id, instance.id))

    @http.route('/xero/webhook/<int:instance_id>', type='http', auth='public', methods=['POST'],
                csrf=False, save_session=False)
    def xero_webhook(self, instance_id, **kw):
        instance = request.env['xero.instance'].sudo().browse(instance_id).exists()
        if not instance or not instance.webhook_key:
            raise NotFound()
        raw = request.httprequest.get_data()
        signature = request.httprequest.headers.get('x-xero-signature')
        if not xc.verify_webhook_signature(raw, signature, instance.webhook_key):
            # Xero "Intent to receive" validation expects 401 for bad signatures
            return request.make_response('', status=401)
        try:
            payload = json.loads(raw or b'{}')
        except ValueError:
            return request.make_response('', status=401)
        instance.env['xero.webhook.event'].sudo()._register_events(instance, payload.get('events'))
        cron = request.env.ref('zivoit_xero_connector.ir_cron_xero_webhook_events', raise_if_not_found=False)
        if cron and payload.get('events'):
            cron.sudo()._trigger()
        return request.make_response('', status=200)
