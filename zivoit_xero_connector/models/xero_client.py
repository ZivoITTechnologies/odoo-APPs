# -*- coding: utf-8 -*-
"""Thin, dependency-free (requests only) client for the Xero Accounting API.

It knows nothing about the Odoo ORM: tokens are read from / written back to a
``token_store`` object that exposes ``get_tokens()`` and ``save_tokens(dict)``.
This keeps it easy to unit test.
"""
import base64
import hashlib
import hmac
import json
import logging
import re
import time
from datetime import datetime, timezone
from urllib.parse import urlencode

import requests

from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)

AUTHORIZE_URL = 'https://login.xero.com/identity/connect/authorize'
TOKEN_URL = 'https://identity.xero.com/connect/token'
REVOKE_URL = 'https://identity.xero.com/connect/revocation'
CONNECTIONS_URL = 'https://api.xero.com/connections'
API_BASE_URL = 'https://api.xero.com/api.xro/2.0/'

# Granular scopes: mandatory for Xero apps created on/after 2 March 2026.
GRANULAR_SCOPES = [
    'openid', 'profile', 'email', 'offline_access',
    'accounting.settings', 'accounting.contacts',
    'accounting.invoices', 'accounting.payments',
]
# Broad scopes: only accepted for apps created before 2 March 2026
# (supported by Xero until 13 September 2027).
LEGACY_SCOPES = [
    'openid', 'profile', 'email', 'offline_access',
    'accounting.settings', 'accounting.contacts', 'accounting.transactions',
]

DEFAULT_TIMEOUT = 60
MAX_RETRIES = 4
PAGE_SIZE = 100

_MS_DATE_RE = re.compile(r'/Date\((-?\d+)([+-]\d{4})?\)/')


class XeroApiError(UserError):
    """Raised for any non-recoverable Xero API error.

    Inherits from UserError so the message is shown to the user in a clean
    dialog instead of a server traceback."""

    def __init__(self, message, status_code=None, payload=None):
        super().__init__(message)
        self.status_code = status_code
        self.payload = payload


class XeroAuthError(XeroApiError):
    """Authentication problem: user must reconnect."""


def parse_xero_date(value):
    """Convert Xero dates to a ``datetime.date``.

    Xero returns either ``/Date(1518685950940+0000)/`` or ISO strings such as
    ``2018-02-15T00:00:00``. Returns ``None`` when the value is empty/invalid.
    """
    if not value:
        return None
    if isinstance(value, str):
        match = _MS_DATE_RE.search(value)
        if match:
            millis = int(match.group(1))
            return datetime.fromtimestamp(millis / 1000.0, tz=timezone.utc).date()
        try:
            return datetime.fromisoformat(value.replace('Z', '+00:00')[:19]).date()
        except ValueError:
            return None
    return None


def format_xero_error(payload, default=''):
    """Build a readable message from a Xero error payload."""
    if not isinstance(payload, dict):
        return default or str(payload)
    messages = []
    # Validation errors are nested inside Elements[].ValidationErrors[]
    for element in payload.get('Elements') or []:
        for err in element.get('ValidationErrors') or []:
            if err.get('Message'):
                messages.append(err['Message'])
    if not messages:
        for key in ('Message', 'Detail', 'detail', 'title', 'error_description', 'error'):
            if payload.get(key):
                messages.append(str(payload[key]))
                break
    return '; '.join(dict.fromkeys(messages)) or default or json.dumps(payload)[:500]


def verify_webhook_signature(raw_body, signature, webhook_key):
    """Validate the ``x-xero-signature`` header of a webhook call."""
    if not (signature and webhook_key):
        return False
    if isinstance(raw_body, str):
        raw_body = raw_body.encode()
    digest = hmac.new(webhook_key.encode(), raw_body, hashlib.sha256).digest()
    expected = base64.b64encode(digest).decode()
    return hmac.compare_digest(expected, signature.strip())


def build_authorize_url(client_id, redirect_uri, state, legacy_scopes=False):
    scopes = LEGACY_SCOPES if legacy_scopes else GRANULAR_SCOPES
    return '%s?%s' % (AUTHORIZE_URL, urlencode({
        'response_type': 'code',
        'client_id': client_id,
        'redirect_uri': redirect_uri,
        'scope': ' '.join(scopes),
        'state': state,
    }))


def _basic_auth(client_id, client_secret):
    raw = ('%s:%s' % (client_id, client_secret)).encode()
    return 'Basic ' + base64.b64encode(raw).decode()


def _token_request(client_id, client_secret, data, session=None):
    http = session or requests
    try:
        resp = http.post(TOKEN_URL, data=data, timeout=DEFAULT_TIMEOUT, headers={
            'Authorization': _basic_auth(client_id, client_secret),
            'Content-Type': 'application/x-www-form-urlencoded',
            'Accept': 'application/json',
        })
    except requests.RequestException as exc:
        raise XeroApiError('Could not reach Xero identity server: %s' % exc) from exc
    try:
        payload = resp.json()
    except ValueError:
        payload = {'error': resp.text[:300]}
    if resp.status_code in (400, 401, 403):
        # invalid_grant / invalid_client: the user must reconnect
        raise XeroAuthError(format_xero_error(payload, 'Token request failed'),
                            resp.status_code, payload)
    if resp.status_code != 200:
        raise XeroApiError(format_xero_error(payload, 'Xero identity server error %s' % resp.status_code),
                           resp.status_code, payload)
    return payload


def exchange_code(client_id, client_secret, code, redirect_uri, session=None):
    return _token_request(client_id, client_secret, {
        'grant_type': 'authorization_code',
        'code': code,
        'redirect_uri': redirect_uri,
    }, session=session)


def refresh_access_token(client_id, client_secret, refresh_token, session=None):
    return _token_request(client_id, client_secret, {
        'grant_type': 'refresh_token',
        'refresh_token': refresh_token,
    }, session=session)


def revoke_token(client_id, client_secret, refresh_token, session=None):
    http = session or requests
    try:
        http.post(REVOKE_URL, data={'token': refresh_token}, timeout=DEFAULT_TIMEOUT, headers={
            'Authorization': _basic_auth(client_id, client_secret),
            'Content-Type': 'application/x-www-form-urlencoded',
        })
    except requests.RequestException as exc:  # revocation is best effort
        _logger.warning('Xero token revocation failed: %s', exc)


class XeroClient:
    """Stateful client bound to one Xero organisation (tenant)."""

    def __init__(self, client_id, client_secret, token_store, tenant_id=None,
                 session=None, sleep=None):
        self.client_id = client_id
        self.client_secret = client_secret
        self.token_store = token_store
        self.tenant_id = tenant_id
        self.session = session or requests.Session()
        self._sleep = sleep or time.sleep

    # ------------------------------------------------------------------ auth
    def _access_token(self, force_refresh=False):
        tokens = self.token_store.get_tokens()
        if not tokens.get('refresh_token') and not tokens.get('access_token'):
            raise XeroAuthError('Not connected to Xero. Please click "Connect to Xero".')
        expires_at = tokens.get('expires_at') or 0
        if force_refresh or not tokens.get('access_token') or expires_at - 60 <= time.time():
            if not tokens.get('refresh_token'):
                raise XeroAuthError('Xero session expired. Please reconnect.')
            payload = refresh_access_token(self.client_id, self.client_secret,
                                           tokens['refresh_token'], session=self.session)
            tokens = {
                'access_token': payload['access_token'],
                # Xero rotates refresh tokens: always store the new one
                'refresh_token': payload.get('refresh_token') or tokens['refresh_token'],
                'expires_at': time.time() + int(payload.get('expires_in', 1800)),
            }
            self.token_store.save_tokens(tokens)
        return tokens['access_token']

    def get_connections(self):
        return self._send('GET', CONNECTIONS_URL, tenant=False)

    # --------------------------------------------------------------- request
    def _send(self, method, url, params=None, json_body=None, tenant=True,
              modified_since=None):
        refreshed = False
        attempt = 0
        while True:
            attempt += 1
            headers = {
                'Authorization': 'Bearer %s' % self._access_token(force_refresh=refreshed and attempt == 2),
                'Accept': 'application/json',
            }
            if tenant:
                if not self.tenant_id:
                    raise XeroApiError('No Xero organisation selected for this connection.')
                headers['xero-tenant-id'] = self.tenant_id
            if json_body is not None:
                headers['Content-Type'] = 'application/json'
            if modified_since:
                headers['If-Modified-Since'] = modified_since.strftime('%Y-%m-%dT%H:%M:%S')
            try:
                resp = self.session.request(method, url, params=params, json=json_body,
                                            headers=headers, timeout=DEFAULT_TIMEOUT)
            except requests.RequestException as exc:
                if attempt < MAX_RETRIES:
                    self._sleep(2 * attempt)
                    continue
                raise XeroApiError('Network error talking to Xero: %s' % exc) from exc

            if resp.status_code == 401 and not refreshed:
                refreshed = True
                attempt = 1  # next loop forces a refresh
                continue
            if resp.status_code == 429 and attempt < MAX_RETRIES:
                retry_after = resp.headers.get('Retry-After') or '5'
                try:
                    wait = min(int(float(retry_after)), 60)
                except ValueError:
                    wait = 5
                _logger.info('Xero rate limit hit (%s), retrying in %ss',
                             resp.headers.get('X-Rate-Limit-Problem', 'minute'), wait)
                self._sleep(max(wait, 1))
                continue
            if resp.status_code in (500, 502, 503, 504) and attempt < MAX_RETRIES:
                self._sleep(2 * attempt)
                continue
            if resp.status_code == 304:
                return {}
            try:
                payload = resp.json() if resp.content else {}
            except ValueError:
                payload = {'Message': resp.text[:500]}
            if resp.status_code == 401:
                raise XeroAuthError(format_xero_error(payload, 'Unauthorized: please reconnect to Xero.'),
                                    401, payload)
            if resp.status_code >= 400:
                raise XeroApiError(format_xero_error(payload, 'Xero API error %s' % resp.status_code),
                                   resp.status_code, payload)
            return payload

    def get(self, endpoint, params=None, modified_since=None):
        return self._send('GET', API_BASE_URL + endpoint, params=params,
                          modified_since=modified_since)

    def post(self, endpoint, body, params=None):
        return self._send('POST', API_BASE_URL + endpoint, params=params, json_body=body)

    def put(self, endpoint, body, params=None):
        return self._send('PUT', API_BASE_URL + endpoint, params=params, json_body=body)

    def get_all(self, endpoint, key, params=None, modified_since=None, paged=True, max_pages=500):
        """Yield every record of a (possibly paged) collection endpoint."""
        params = dict(params or {})
        if not paged:
            data = self.get(endpoint, params=params, modified_since=modified_since)
            yield from (data or {}).get(key) or []
            return
        page = 1
        params.setdefault('pageSize', PAGE_SIZE)
        while page <= max_pages:
            params['page'] = page
            data = self.get(endpoint, params=params, modified_since=modified_since)
            records = (data or {}).get(key) or []
            yield from records
            if len(records) < params['pageSize']:
                break
            page += 1
