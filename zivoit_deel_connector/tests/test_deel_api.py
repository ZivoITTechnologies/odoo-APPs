# -*- coding: utf-8 -*-
from unittest.mock import MagicMock, patch

from odoo.tests import BaseCase, tagged

from ..models.deel_api import DeelApiError, DeelClient, compute_signature, verify_signature


def fake_response(status=200, payload=None, headers=None):
    resp = MagicMock()
    resp.status_code = status
    resp.headers = headers or {}
    resp.reason = 'Reason %s' % status
    resp.content = b'x' if payload is not None else b''
    resp.json.return_value = payload
    resp.text = str(payload)
    return resp


@tagged('post_install', '-at_install', 'deel')
class TestDeelApi(BaseCase):

    def _client(self, responses):
        session = MagicMock()
        session.request.side_effect = responses
        return DeelClient('https://api.example.test/rest/v2', 'tok', max_retries=2, page_size=2,
                          session=session), session

    def test_signature(self):
        body = b'{"data": {"meta": {"event_type": "contract.created"}}}'
        sig = compute_signature('secret', body)
        self.assertEqual(len(sig), 64)
        self.assertTrue(verify_signature('secret', body, sig))
        self.assertFalse(verify_signature('secret', body + b' ', sig))
        self.assertFalse(verify_signature('other', body, sig))
        self.assertFalse(verify_signature('', body, sig))

    def test_token_required(self):
        with self.assertRaises(DeelApiError):
            DeelClient('https://x', '')

    def test_bearer_header_and_url(self):
        client, session = self._client([fake_response(200, {'data': {'name': 'Org'}})])
        self.assertEqual(client.get_organization(), {'name': 'Org'})
        method, url = session.request.call_args[0]
        self.assertEqual(method, 'GET')
        self.assertEqual(url, 'https://api.example.test/rest/v2/organizations')
        self.assertEqual(session.request.call_args[1]['headers']['Authorization'], 'Bearer tok')

    def test_cursor_pagination(self):
        client, session = self._client([
            fake_response(200, {'data': [{'id': 1}, {'id': 2}], 'page': {'cursor': 'abc'}}),
            fake_response(200, {'data': [{'id': 3}], 'page': {'cursor': None}}),
        ])
        ids = [c['id'] for c in client.list_contracts()]
        self.assertEqual(ids, [1, 2, 3])
        self.assertEqual(session.request.call_args_list[1][1]['params']['after_cursor'], 'abc')

    def test_offset_pagination(self):
        client, session = self._client([
            fake_response(200, {'data': [{'id': 1}, {'id': 2}], 'page': {'total_rows': 3}}),
            fake_response(200, {'data': [{'id': 3}], 'page': {'total_rows': 3}}),
        ])
        self.assertEqual([p['id'] for p in client.list_people()], [1, 2, 3])
        self.assertEqual(session.request.call_args_list[1][1]['params']['offset'], 2)

    def test_repeated_cursor_stops(self):
        client, _session = self._client([
            fake_response(200, {'data': [{'id': 1}, {'id': 2}], 'page': {'cursor': 'same'}}),
            fake_response(200, {'data': [{'id': 3}, {'id': 4}], 'page': {'cursor': 'same'}}),
        ])
        self.assertEqual(len(list(client.list_contracts())), 4)

    @patch('odoo.addons.zivoit_deel_connector.models.deel_api.time.sleep')
    def test_retry_on_rate_limit(self, sleep):
        client, session = self._client([
            fake_response(429, {'errors': [{'message': 'Too many'}]}, {'Retry-After': '1'}),
            fake_response(200, {'data': {'name': 'Org'}}),
        ])
        self.assertEqual(client.get_organization()['name'], 'Org')
        self.assertEqual(session.request.call_count, 2)
        sleep.assert_called_once_with(1.0)

    @patch('odoo.addons.zivoit_deel_connector.models.deel_api.time.sleep')
    def test_error_message(self, _sleep):
        client, _session = self._client([fake_response(401, {'errors': [{'message': 'Unauthorized'}]})])
        with self.assertRaises(DeelApiError) as err:
            client.get_organization()
        self.assertEqual(err.exception.status_code, 401)
        self.assertIn('Unauthorized', str(err.exception))

    def test_create_timesheet_payload(self):
        client, session = self._client([fake_response(201, {'data': {'id': 'ts_1', 'status': 'pending'}})])
        data = client.create_timesheet('ctr_1', 7.5, '2026-12-01', 'Work')
        self.assertEqual(data['id'], 'ts_1')
        sent = session.request.call_args[1]['data']
        self.assertIn('"contract_id": "ctr_1"', sent)
        self.assertIn('"quantity": 7.5', sent)
