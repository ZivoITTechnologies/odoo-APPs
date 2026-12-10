# Part of ZivoIT Cloud Vault. See LICENSE file for full copyright and licensing details.
"""Minimal AWS Signature Version 4 implementation (header and query auth).

Dependency free, so S3-compatible storage works without boto3.
"""
import datetime
import hashlib
import hmac
from urllib.parse import quote, unquote, urlsplit

EMPTY_SHA256 = hashlib.sha256(b'').hexdigest()
UNSIGNED = 'UNSIGNED-PAYLOAD'


def _hmac(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode(), hashlib.sha256).digest()


def _signing_key(secret: str, date: str, region: str, service: str) -> bytes:
    k = _hmac(('AWS4' + secret).encode(), date)
    k = _hmac(k, region)
    k = _hmac(k, service)
    return _hmac(k, 'aws4_request')


def uri_encode(value: str, safe: str = '-_.~') -> str:
    return quote(value, safe=safe)


def canonical_query(params) -> str:
    items = sorted((uri_encode(str(k)), uri_encode(str(v))) for k, v in params)
    return '&'.join(f'{k}={v}' for k, v in items)


def _canonical_uri(path: str) -> str:
    # S3: encode each segment once, keep the slashes
    return uri_encode(unquote(path or '/'), safe='-_.~/')


def sign_headers(method, url, params, headers, payload_hash, access_key, secret_key,
                 region, service='s3', now=None):
    """Return a new headers dict including ``Authorization``.

    ``url`` must not contain a query string: pass ``params`` (list of pairs).
    ``headers`` must not contain ``Host``; it is derived from the url.
    """
    now = now or datetime.datetime.now(datetime.UTC)
    amz_date = now.strftime('%Y%m%dT%H%M%SZ')
    date = now.strftime('%Y%m%d')
    split = urlsplit(url)
    out = {k: v for k, v in headers.items()}
    out['x-amz-date'] = amz_date
    out['x-amz-content-sha256'] = payload_hash
    lower = {k.lower().strip(): ' '.join(str(v).strip().split()) for k, v in out.items()}
    lower['host'] = split.netloc
    signed = sorted(lower)
    canonical_headers = ''.join(f'{k}:{lower[k]}\n' for k in signed)
    signed_headers = ';'.join(signed)
    canonical_request = '\n'.join([
        method.upper(),
        _canonical_uri(split.path),
        canonical_query(params or []),
        canonical_headers,
        signed_headers,
        payload_hash,
    ])
    scope = f'{date}/{region}/{service}/aws4_request'
    string_to_sign = '\n'.join([
        'AWS4-HMAC-SHA256', amz_date, scope,
        hashlib.sha256(canonical_request.encode()).hexdigest(),
    ])
    signature = hmac.new(_signing_key(secret_key, date, region, service),
                         string_to_sign.encode(), hashlib.sha256).hexdigest()
    out['Authorization'] = (
        f'AWS4-HMAC-SHA256 Credential={access_key}/{scope}, '
        f'SignedHeaders={signed_headers}, Signature={signature}'
    )
    return out


def presign_url(method, url, access_key, secret_key, region, expires=900,
                extra_params=None, service='s3', now=None):
    """Return a pre-signed URL (query string authentication)."""
    now = now or datetime.datetime.now(datetime.UTC)
    amz_date = now.strftime('%Y%m%dT%H%M%SZ')
    date = now.strftime('%Y%m%d')
    split = urlsplit(url)
    scope = f'{date}/{region}/{service}/aws4_request'
    params = [
        ('X-Amz-Algorithm', 'AWS4-HMAC-SHA256'),
        ('X-Amz-Credential', f'{access_key}/{scope}'),
        ('X-Amz-Date', amz_date),
        ('X-Amz-Expires', str(int(expires))),
        ('X-Amz-SignedHeaders', 'host'),
    ] + list(extra_params or [])
    query = canonical_query(params)
    canonical_request = '\n'.join([
        method.upper(), _canonical_uri(split.path), query,
        f'host:{split.netloc}\n', 'host', UNSIGNED,
    ])
    string_to_sign = '\n'.join([
        'AWS4-HMAC-SHA256', amz_date, scope,
        hashlib.sha256(canonical_request.encode()).hexdigest(),
    ])
    signature = hmac.new(_signing_key(secret_key, date, region, service),
                         string_to_sign.encode(), hashlib.sha256).hexdigest()
    return f'{split.scheme}://{split.netloc}{_canonical_uri(split.path)}?{query}&X-Amz-Signature={signature}'
