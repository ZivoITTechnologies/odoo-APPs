# -*- coding: utf-8 -*-
import json
from unittest.mock import patch

import requests

from odoo.exceptions import UserError
from odoo.tests import tagged

from .common import VertexCommon

MODULE = 'odoo.addons.zivoit_vertex_tax.models.vertex_config.requests'


class FakeResponse:
    def __init__(self, status_code=200, payload=None, text=''):
        self.status_code = status_code
        self._payload = payload
        self.text = text or (json.dumps(payload) if payload is not None else '')
        self.reason = 'ERR' if status_code >= 400 else 'OK'

    def json(self):
        if self._payload is None:
            raise ValueError('no json')
        return self._payload


def supplies_response(line_taxes):
    return {'data': {
        'totalTax': round(sum(line_taxes), 2),
        'lineItems': [{
            'lineItemNumber': i, 'totalTax': tax,
            'taxes': [{'calculatedTax': tax, 'effectiveRate': 0.0825, 'taxResult': 'TAXABLE',
                       'taxType': 'SALES', 'taxable': 100.0,
                       'jurisdiction': {'value': 'TEXAS', 'jurisdictionType': 'STATE',
                                        'jurisdictionId': 35763},
                       'imposition': {'value': 'Sales and Use Tax'}}],
        } for i, tax in enumerate(line_taxes, start=1)],
    }}


@tagged('post_install', '-at_install', 'vertex')
class TestVertexApi(VertexCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.config.write({
            'use_simulator': False,
            'deployment': 'cloud_verx',
            'auth_url': 'https://auth.vertexcloud.com/oauth/token',
            'base_url': 'https://calcconnect.vertexsmb.com/vertex-ws',
            'client_id': 'cid',
            'client_secret': 'secret',
        })

    def _token_ok(self, *args, **kwargs):
        return FakeResponse(200, {'access_token': 'TOKEN-1', 'expires_in': 1200,
                                  'token_type': 'Bearer'})

    def test_token_request_verx_and_caching(self):
        order = self._create_order(self.customer_ca, [(self.prod_general, 1, 100.0)])
        with patch(MODULE + '.post', side_effect=self._token_ok) as mock_post, \
                patch(MODULE + '.request', return_value=FakeResponse(200, supplies_response([8.25]))) as mock_req:
            order.action_vertex_compute()
            order.action_vertex_compute()
        self.assertEqual(mock_post.call_count, 1, "Token must be cached between calls")
        body = mock_post.call_args.kwargs['json']
        self.assertEqual(body['grant_type'], 'client_credentials')
        self.assertEqual(body['audience'], 'verx://migration-api')
        method, url = mock_req.call_args.args
        self.assertEqual(method, 'POST')
        self.assertEqual(url, 'https://calcconnect.vertexsmb.com/vertex-ws/v2/supplies')
        self.assertEqual(mock_req.call_args.kwargs['headers']['Authorization'], 'Bearer TOKEN-1')
        self.assertAlmostEqual(order.amount_tax, 8.25)
        self.assertEqual(order.order_line.tax_ids.name, 'Vertex 8.25%')
        self.assertEqual(order.vertex_tax_line_ids.jurisdiction, 'TEXAS')

    def test_onprem_uses_form_encoding(self):
        self.config.write({'deployment': 'onprem',
                           'auth_url': 'https://srv:8095/oseries-auth/oauth/token'})
        with patch(MODULE + '.post', side_effect=self._token_ok) as mock_post:
            self.config._get_token(force=True)
        self.assertIn('data', mock_post.call_args.kwargs)
        self.assertNotIn('audience', mock_post.call_args.kwargs['data'])

    def test_retry_on_401(self):
        order = self._create_order(self.customer_ca, [(self.prod_general, 1, 100.0)])
        responses = [FakeResponse(401, {'error': 'expired'}), FakeResponse(200, supplies_response([8.25]))]
        with patch(MODULE + '.post', side_effect=self._token_ok) as mock_post, \
                patch(MODULE + '.request', side_effect=responses) as mock_req:
            order.action_vertex_compute()
        self.assertEqual(mock_req.call_count, 2)
        self.assertEqual(mock_post.call_count, 2)
        self.assertEqual(order.vertex_status, 'done')

    def test_auth_failure(self):
        with patch(MODULE + '.post', return_value=FakeResponse(401, {'error': 'invalid_client'})):
            action = self.config.action_test_connection()
        self.assertEqual(self.config.state, 'error')
        self.assertEqual(action['params']['type'], 'danger')
        self.assertIn('invalid_client', self.config.last_test_message)
        log = self.env['vertex.log'].search([('operation', '=', 'auth')], limit=1)
        self.assertEqual(log.state, 'error')
        self.assertNotIn('secret', log.request_body or '')

    def test_api_error_blocks_posting(self):
        move = self._create_invoice(self.customer_ca)
        error = {'errors': [{'detail': 'Invalid destination address'}]}
        with patch(MODULE + '.post', side_effect=self._token_ok), \
                patch(MODULE + '.request', return_value=FakeResponse(400, error)):
            with self.assertRaisesRegex(UserError, 'Invalid destination address'):
                move.action_post()
        self.assertEqual(move.state, 'draft')

    def test_api_error_warn_mode(self):
        self.config.error_mode = 'warn'
        move = self._create_invoice(self.customer_ca)
        with patch(MODULE + '.post', side_effect=self._token_ok), \
                patch(MODULE + '.request', return_value=FakeResponse(500, None, 'Server Error')):
            move.action_post()
        self.assertEqual(move.state, 'posted')
        self.assertFalse(move.vertex_committed)
        self.assertEqual(move.vertex_status, 'error')

    def test_network_error(self):
        order = self._create_order(self.customer_ca)
        with patch(MODULE + '.post', side_effect=self._token_ok), \
                patch(MODULE + '.request', side_effect=requests.exceptions.ConnectTimeout('timeout')):
            with self.assertRaisesRegex(UserError, 'Could not reach Vertex'):
                order.action_vertex_compute()
        log = self.env['vertex.log'].search([('res_id', '=', order.id), ('res_model', '=', 'sale.order')])
        self.assertEqual(log.state, 'error')

    def test_delete_transaction_endpoint(self):
        move = self._create_invoice(self.customer_ca, lines=[(self.prod_general, 1, 100.0)])
        with patch(MODULE + '.post', side_effect=self._token_ok), \
                patch(MODULE + '.request', return_value=FakeResponse(200, supplies_response([8.25]))):
            move.action_post()
        with patch(MODULE + '.post', side_effect=self._token_ok), \
                patch(MODULE + '.request', return_value=FakeResponse(200, {'data': {}})) as mock_req:
            move.button_draft()
        method, url = mock_req.call_args.args
        self.assertEqual(method, 'DELETE')
        self.assertTrue(url.endswith('/v2/transactions/%s' % move.vertex_transaction_id or move.name))
        self.assertFalse(move.vertex_committed)

    def test_credentials_change_clears_token(self):
        self.config.sudo().write({'access_token': 'abc'})
        self.config.client_secret = 'new'
        self.assertFalse(self.config.sudo().access_token)

    def test_missing_credentials(self):
        self.config.write({'client_id': False})
        with self.assertRaisesRegex(UserError, 'missing the Client ID'):
            self.config._get_token(force=True)
