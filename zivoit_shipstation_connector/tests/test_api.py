import base64
from datetime import datetime, timedelta, timezone

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from odoo.tests import tagged

from ..api import (
    ShipStationError, ShipStationRateLimit, ShipStationTimeout, ShipStationV2, SignatureError, verify_signature)
from ..api.client import redact
from .common import ShipStationCommon


def b64url(number):
    raw = number.to_bytes((number.bit_length() + 7) // 8, 'big')
    return base64.urlsafe_b64encode(raw).rstrip(b'=').decode()


def make_key():
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    numbers = private.public_key().public_numbers()
    return private, {'kty': 'RSA', 'kid': 'key-1', 'n': b64url(numbers.n), 'e': b64url(numbers.e)}


def sign(private, body, timestamp):
    return base64.b64encode(private.sign(timestamp.encode() + b'.' + body, padding.PKCS1v15(), hashes.SHA256())).decode()


@tagged('post_install', '-at_install', 'zivoit_shipstation')
class TestApi(ShipStationCommon):

    def client(self, **kwargs):
        return ShipStationV2(api_key='good-key', **kwargs)

    def test_rate_limit_waits_then_succeeds(self):
        self.fake.fail_next.append(('/v2/carriers', (429, {'X-Rate-Limit-Reset': '3'}, {})))
        self.assertTrue(self.client(max_wait=5).ping())
        self.assertEqual(self.fake.count('GET', '/v2/carriers'), 2)

    def test_rate_limit_too_long(self):
        self.fake.fail_next.append(('/v2/carriers', (429, {'X-Rate-Limit-Reset': '40'}, {})))
        with self.assertRaises(ShipStationRateLimit) as caught:
            self.client(max_wait=5).ping()
        self.assertEqual(caught.exception.retry_after, 40)

    def test_errors_are_readable(self):
        with self.assertRaises(ShipStationError) as caught:
            ShipStationV2(api_key='bad').ping()
        self.assertEqual(caught.exception.message, 'Invalid API key')
        self.assertFalse(caught.exception.retryable)
        self.fake.fail_next.append(('/v2/carriers', (503, {}, {})))
        with self.assertRaises(ShipStationError) as caught:
            self.client().ping()
        self.assertTrue(caught.exception.retryable)
        self.fake.fail_next.append(('/v2/carriers', 'timeout'))
        with self.assertRaises(ShipStationTimeout):
            self.client().ping()

    def test_credentials_stay_on_shipstation(self):
        client = self.client()
        for url in ('https://evil.example.com/x', 'http://api.shipstation.com/x', 'https://shipstation.com.evil.io/x',
                    'https://notshipstation.com/x', 'file:///etc/passwd'):
            with self.assertRaises(ShipStationError):
                client.download(url)
        self.assertFalse(self.fake.calls)
        self.assertTrue(client.download('https://api.shipstation.com/files/a.pdf').startswith(b'%PDF'))
        self.assertEqual(client.download('data:application/pdf;base64,' + base64.b64encode(b'abc').decode()), b'abc')

    def test_signature(self):
        private, jwk = make_key()
        now = datetime.now(timezone.utc)
        stamp = now.strftime('%Y-%m-%dT%H:%M:%SZ')
        body = b'{"resource_type": "API_TRACK"}'
        verify_signature(jwk, sign(private, body, stamp), stamp, body)
        with self.assertRaises(SignatureError):
            verify_signature(jwk, sign(private, body, stamp), stamp, body + b' ')
        old = (now - timedelta(minutes=10)).strftime('%Y-%m-%dT%H:%M:%SZ')
        with self.assertRaises(SignatureError):
            verify_signature(jwk, sign(private, body, old), old, body)
        for bad in (None, {}, {'kty': 'EC'}):
            with self.assertRaises(SignatureError):
                verify_signature(bad, sign(private, body, stamp), stamp, body)
        with self.assertRaises(SignatureError):
            verify_signature(jwk, 'not base64!', stamp, body)

    def test_redaction(self):
        text = redact({'labelData': 'JVBERi0', 'cost': 3, 'nested': [{'formData': 'abc'}]})
        self.assertNotIn('JVBERi0', text)
        self.assertNotIn('abc', text)
        self.assertIn('"cost": 3', text)
