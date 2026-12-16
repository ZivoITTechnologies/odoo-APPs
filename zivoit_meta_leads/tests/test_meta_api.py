# -*- coding: utf-8 -*-
import json
from unittest.mock import MagicMock, patch

from odoo.tests import tagged
from odoo.tests.common import BaseCase

from odoo.addons.zivoit_meta_leads.models.meta_api import (
    MetaApiError, MetaGraphClient, compute_signature, sha256_normalized, verify_signature)


def _response(status, payload):
    resp = MagicMock()
    resp.status_code = status
    resp.json.return_value = payload
    return resp


@tagged('post_install', '-at_install', 'zivoit_meta')
class TestMetaApi(BaseCase):

    def test_signature(self):
        body = b'{"object":"page"}'
        sig = compute_signature('secret', body)
        self.assertTrue(sig.startswith('sha256='))
        self.assertTrue(verify_signature('secret', body, sig))
        self.assertFalse(verify_signature('other', body, sig))
        self.assertFalse(verify_signature('secret', body, ''))
        self.assertFalse(verify_signature('', body, sig))

    def test_hash(self):
        self.assertEqual(sha256_normalized(' A@B.com '), sha256_normalized('a@b.com'))
        self.assertIsNone(sha256_normalized(''))

    def test_request_adds_token_and_proof(self):
        client = MetaGraphClient(app_id='1', app_secret='s')
        with patch('requests.request', return_value=_response(200, {'id': '1'})) as req:
            client.get('me', token='TOKEN')
        params = req.call_args.kwargs['params']
        self.assertEqual(params['access_token'], 'TOKEN')
        self.assertEqual(len(params['appsecret_proof']), 64)
        self.assertIn('/v24.0/me', req.call_args.args[1])

    def test_error_classification(self):
        client = MetaGraphClient(app_id='1', app_secret='s')
        with patch('requests.request', return_value=_response(400, {'error': {'message': 'Expired', 'code': 190}})):
            with self.assertRaises(MetaApiError) as cm:
                client.get('me', token='T')
        self.assertFalse(cm.exception.retryable)
        self.assertEqual(cm.exception.code, 190)
        with patch('requests.request', return_value=_response(500, {'error': {'message': 'Boom', 'code': 2}})):
            with self.assertRaises(MetaApiError) as cm:
                client.get('me', token='T')
        self.assertTrue(cm.exception.retryable)

    def test_pagination_and_filtering(self):
        client = MetaGraphClient(app_id='1', app_secret='s')
        pages = [_response(200, {'data': [{'id': 1}, {'id': 2}], 'paging': {'next': 'https://graph.facebook.com/next'}}),
                 _response(200, {'data': [{'id': 3}]})]
        with patch('requests.request', side_effect=pages) as req:
            items = list(client.list_form_leads('F', 'T', since_ts=100, until_ts=200))
        self.assertEqual([i['id'] for i in items], [1, 2, 3])
        filtering = json.loads(req.call_args_list[0].kwargs['params']['filtering'])
        self.assertEqual(filtering[0]['operator'], 'GREATER_THAN')
        self.assertEqual(filtering[1]['operator'], 'LESS_THAN')
        self.assertEqual(req.call_args_list[1].args[1], 'https://graph.facebook.com/next')

    def test_secrets_redacted(self):
        err = MetaApiError('failed url /me?access_token=EAAsecret123&appsecret_proof=abc&x=1')
        self.assertNotIn('EAAsecret123', str(err))
        self.assertNotIn('abc&', str(err))
        self.assertIn('access_token=***', str(err))
