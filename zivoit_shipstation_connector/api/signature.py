"""RSA-SHA256 verification of ShipStation V2 webhooks.

ShipStation signs ``<timestamp>.<raw body>`` and publishes its public keys as a
standard JSON Web Key Set.
"""
import base64
from datetime import datetime, timezone

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

HEADER_KEY_ID = 'x-shipengine-rsa-sha256-key-id'
HEADER_SIGNATURE = 'x-shipengine-rsa-sha256-signature'
HEADER_TIMESTAMP = 'x-shipengine-timestamp'
MAX_AGE_SECONDS = 300


class SignatureError(Exception):
    """The webhook could not be proven to come from ShipStation."""


def _b64url_to_int(value):
    padded = value + '=' * (-len(value) % 4)
    return int.from_bytes(base64.urlsafe_b64decode(padded), 'big')


def find_key(jwks, key_id):
    for key in (jwks or {}).get('keys', []):
        if key.get('kid') == key_id:
            return key
    return None


def check_timestamp(timestamp, now=None):
    try:
        sent_at = datetime.fromisoformat((timestamp or '').replace('Z', '+00:00'))
    except ValueError as err:
        raise SignatureError("Invalid webhook timestamp") from err
    if sent_at.tzinfo is None:
        sent_at = sent_at.replace(tzinfo=timezone.utc)
    now = now or datetime.now(timezone.utc)
    if abs((now - sent_at).total_seconds()) > MAX_AGE_SECONDS:
        raise SignatureError("Webhook timestamp is too old")


def verify_signature(jwk, signature, timestamp, raw_body, now=None):
    """Raise :class:`SignatureError` unless the signature is genuine and recent."""
    check_timestamp(timestamp, now=now)
    if not jwk or jwk.get('kty', 'RSA') != 'RSA':
        raise SignatureError("Unknown signing key")
    try:
        public_key = rsa.RSAPublicNumbers(
            _b64url_to_int(jwk['e']), _b64url_to_int(jwk['n']),
        ).public_key()
        public_key.verify(
            base64.b64decode(signature or ''),
            timestamp.encode() + b'.' + raw_body,
            padding.PKCS1v15(),
            hashes.SHA256(),
        )
    except (InvalidSignature, KeyError, ValueError) as err:
        raise SignatureError("Webhook signature mismatch") from err
