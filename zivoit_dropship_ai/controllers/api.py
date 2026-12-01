# -*- coding: utf-8 -*-
"""Supplier REST API.

Authentication: header ``X-Api-Key`` with the key generated on the supplier contact.
All endpoints accept and return JSON.

POST /zivo_dropship/api/v1/ack        {"po": "P00012", "decision": "accept"|"reject", "reason": "..."}
POST /zivo_dropship/api/v1/tracking   {"po": "P00012", "carrier": "delhivery", "tracking": "1234567890", "eta": "2026-12-10"}
POST /zivo_dropship/api/v1/status     {"tracking": "1234567890", "status": "delivered", "location": "Hyderabad"}
POST /zivo_dropship/api/v1/stock      {"lines": [{"sku": "DS-001", "qty": 25, "cost": 410.0, "lead_days": 2}]}
"""
import json

from odoo import fields, http
from odoo.http import request

from ..models.zivo_ds_shipment import CARRIERS


class ZivoDropshipApi(http.Controller):

    def _json(self, payload, status=200):
        return request.make_response(json.dumps(payload), headers=[('Content-Type', 'application/json')], status=status)

    def _auth(self):
        key = request.httprequest.headers.get('X-Api-Key', '')
        partner = request.env['res.partner'].sudo()._zivo_ds_find_by_api_key(key)
        return partner

    def _body(self):
        try:
            return json.loads(request.httprequest.get_data(as_text=True) or '{}')
        except ValueError:
            return None

    def _po(self, partner, name):
        return request.env['purchase.order'].sudo().search([
            ('name', '=', name), ('zivo_ds_is_dropship', '=', True),
            ('partner_id', 'child_of', partner.commercial_partner_id.id)], limit=1)

    @http.route('/zivo_dropship/api/v1/ack', type='http', auth='public', methods=['POST'], csrf=False)
    def api_ack(self, **kw):
        partner, body = self._auth(), self._body()
        if not partner:
            return self._json({'ok': False, 'error': 'invalid_api_key'}, 401)
        if body is None:
            return self._json({'ok': False, 'error': 'invalid_json'}, 400)
        po = self._po(partner, body.get('po'))
        if not po:
            return self._json({'ok': False, 'error': 'po_not_found'}, 404)
        if body.get('decision') == 'reject':
            po.action_zivo_ds_reject(str(body.get('reason', ''))[:200])
        else:
            po.action_zivo_ds_acknowledge()
        return self._json({'ok': True, 'po': po.name, 'ack_state': po.zivo_ds_ack_state})

    @http.route('/zivo_dropship/api/v1/tracking', type='http', auth='public', methods=['POST'], csrf=False)
    def api_tracking(self, **kw):
        partner, body = self._auth(), self._body()
        if not partner:
            return self._json({'ok': False, 'error': 'invalid_api_key'}, 401)
        if body is None:
            return self._json({'ok': False, 'error': 'invalid_json'}, 400)
        po = self._po(partner, body.get('po'))
        if not po:
            return self._json({'ok': False, 'error': 'po_not_found'}, 404)
        carrier = body.get('carrier') if body.get('carrier') in dict(CARRIERS) else 'other'
        eta = False
        if body.get('eta'):
            try:
                eta = fields.Date.to_date(body['eta'])
            except ValueError:
                eta = False
        shipment = po._zivo_ds_add_tracking(carrier, str(body.get('tracking', ''))[:40], eta, source='api')
        if not shipment:
            return self._json({'ok': False, 'error': 'no_dropship_transfer'}, 409)
        return self._json({'ok': True, 'shipment_id': shipment.id, 'valid': shipment.is_valid,
                           'message': shipment.validation_message})

    @http.route('/zivo_dropship/api/v1/status', type='http', auth='public', methods=['POST'], csrf=False)
    def api_status(self, **kw):
        partner, body = self._auth(), self._body()
        if not partner:
            return self._json({'ok': False, 'error': 'invalid_api_key'}, 401)
        if body is None:
            return self._json({'ok': False, 'error': 'invalid_json'}, 400)
        shipment = request.env['zivo.ds.shipment'].sudo().search([
            ('tracking_ref', '=', str(body.get('tracking', '')).upper()),
            ('supplier_id', 'child_of', partner.commercial_partner_id.id)], limit=1)
        if not shipment:
            return self._json({'ok': False, 'error': 'shipment_not_found'}, 404)
        status = body.get('status') if body.get('status') in ('in_transit', 'out_for_delivery', 'delivered',
                                                               'exception', 'returned', 'info') else 'info'
        shipment._zivo_add_event(status, str(body.get('description', ''))[:200], str(body.get('location', ''))[:100])
        return self._json({'ok': True, 'state': shipment.state})

    @http.route('/zivo_dropship/api/v1/stock', type='http', auth='public', methods=['POST'], csrf=False)
    def api_stock(self, **kw):
        partner, body = self._auth(), self._body()
        if not partner:
            return self._json({'ok': False, 'error': 'invalid_api_key'}, 401)
        if body is None or not isinstance(body.get('lines'), list):
            return self._json({'ok': False, 'error': 'invalid_json'}, 400)
        Product = request.env['product.product'].sudo()
        Feed = request.env['zivo.ds.feed.line'].sudo()
        done, missing = 0, []
        for line in body['lines'][:5000]:
            product = Product.search([('default_code', '=', str(line.get('sku', '')))], limit=1)
            if not product:
                missing.append(line.get('sku'))
                continue
            try:
                qty = float(line.get('qty', 0))
                cost = float(line['cost']) if line.get('cost') is not None else None
                lead = int(line['lead_days']) if line.get('lead_days') is not None else None
            except (TypeError, ValueError):
                missing.append(line.get('sku'))
                continue
            Feed._zivo_upsert(partner.commercial_partner_id, product, qty, cost=cost, lead_days=lead)
            done += 1
        return self._json({'ok': True, 'updated': done, 'unknown_skus': missing[:100]})
