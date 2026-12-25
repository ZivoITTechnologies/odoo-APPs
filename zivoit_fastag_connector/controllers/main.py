import json
import logging

from odoo import http
from odoo.http import request

_logger = logging.getLogger(__name__)
MAX_BODY = 2 * 1024 * 1024


class FastagWebhook(http.Controller):

    @http.route('/zivoit_fastag/webhook/<string:token>', type='http', auth='public', methods=['POST'],
                csrf=False, save_session=False)
    def receive(self, token, **_kwargs):
        """Entry point for issuers that push each toll deduction."""
        account = request.env['zivoit.fastag.account'].sudo().search([
            ('webhook_token', '=', token), ('webhook_enabled', '=', True)], limit=1) if token else None
        if not account:
            return self._answer({'error': 'Unknown webhook address.'}, 404)
        if (request.httprequest.content_length or 0) > MAX_BODY:
            return self._answer({'error': 'The message is too large.'}, 413)
        body = request.httprequest.get_data()
        signature = request.httprequest.headers.get(account.webhook_header or 'X-Signature')
        if not account._webhook_signature_valid(body, signature):
            return self._answer({'error': 'The signature is not valid.'}, 401)
        try:
            payload = json.loads(body)
        except ValueError:
            return self._answer({'error': 'The message is not valid JSON.'}, 400)
        if not isinstance(payload, (dict, list)):
            return self._answer({'error': 'Send a JSON object or a list.'}, 400)
        account = account.with_company(account.company_id)
        log = account._process_webhook(payload)
        status = 422 if log.state == 'failed' else 200
        return self._answer({
            'status': log.state, 'created': log.created, 'already_imported': log.known,
            'skipped': log.skipped, 'errors': log.errors, 'message': log.message}, status)

    def _answer(self, values, status=200):
        return request.make_json_response(values, status=status)
