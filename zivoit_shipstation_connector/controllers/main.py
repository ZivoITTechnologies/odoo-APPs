import json
import logging

from odoo import fields, http
from odoo.http import request
from odoo.tools import consteq

from ..api import ShipStationError, SignatureError, verify_signature
from ..api.signature import HEADER_KEY_ID, HEADER_SIGNATURE, HEADER_TIMESTAMP

_logger = logging.getLogger(__name__)

MAX_BODY = 1024 * 1024


class ShipStationController(http.Controller):

    @http.route('/shipstation/webhook/<string:token>', type='http', auth='public', methods=['POST'], csrf=False, save_session=False)
    def webhook(self, token, **_kwargs):
        """Entry point of ShipStation notifications.

        The content is never trusted: it only tells what to read again through the authenticated API.
        """
        account = request.env['zivoit.shipstation.account'].sudo().search([
            ('webhook_token', '=', token), ('state', '=', 'connected')], limit=1)
        if not account:
            return request.make_json_response({'status': 'not found'}, status=404)
        if (request.httprequest.content_length or 0) > MAX_BODY:
            return request.make_json_response({'status': 'too large'}, status=413)
        body = request.httprequest.get_data()
        if account.api_version == 'v2' and account.verify_signature:
            try:
                self._verify(account, body)
            except (SignatureError, ShipStationError) as err:
                _logger.warning("ShipStation webhook refused for account %s: %s", account.id, err)
                return request.make_json_response({'status': 'invalid signature'}, status=401)
        try:
            data = json.loads(body or b'{}')
        except ValueError:
            return request.make_json_response({'status': 'invalid content'}, status=400)
        account._process_webhook(data if isinstance(data, dict) else {})
        account.last_webhook = fields.Datetime.now()
        return request.make_json_response({'status': 'ok'})

    @staticmethod
    def _verify(account, body):
        headers = request.httprequest.headers
        key_id = headers.get(HEADER_KEY_ID)
        signature, timestamp = headers.get(HEADER_SIGNATURE), headers.get(HEADER_TIMESTAMP)
        if not (key_id and signature and timestamp):
            raise SignatureError("Missing signature headers")
        verify_signature(account._signing_key(key_id), signature, timestamp, body)

    @http.route('/shipstation/track/<string:token>', type='http', auth='public', methods=['GET'], sitemap=False)
    def track(self, token, **_kwargs):
        """Tracking page shared with the customer."""
        label = request.env['zivoit.shipstation.label'].sudo().search([('access_token', '=', token)], limit=1)
        if not label or not consteq(label.access_token, token) or label.state == 'voided':
            raise request.not_found()
        return request.render('zivoit_shipstation_connector.tracking_page', {
            'label': label, 'company': label.company_id, 'steps': label._get_progress(),
            'problem': label.tracking_status in ('exception', 'attempted'),
        })
