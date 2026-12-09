# -*- coding: utf-8 -*-
"""Thin, dependency-free client for the MYOB Business (AccountRight) API.

The client is deliberately independent of the Odoo ORM so it can be unit
tested in isolation. Token management is delegated to the caller through two
callbacks: ``get_token()`` returns a valid access token and
``refresh_token()`` forces a refresh and returns the new token.
"""
import base64
import json
import logging
import time
from urllib.parse import urlencode, quote

import requests

_logger = logging.getLogger(__name__)

AUTHORIZE_URL = 'https://secure.myob.com/oauth2/account/authorize'
TOKEN_URL = 'https://secure.myob.com/oauth2/v1/authorize'
API_ROOT = 'https://api.myob.com/accountright/'

# Granular data scopes required by MYOB for all integrations from 2026.
DEFAULT_SCOPES = ' '.join([
    'sme-company-file',
    'sme-company-settings',
    'sme-general-ledger',
    'sme-contacts-customer',
    'sme-contacts-supplier',
    'sme-inventory',
    'sme-sales',
    'sme-purchases',
    'sme-banking',
])

PAGE_SIZE = 400
MAX_RETRIES = 4
TIMEOUT = 60


class MyobApiError(Exception):
    """Raised for any non-successful MYOB API answer."""

    def __init__(self, message, status=None, payload=None, response_text=None):
        super().__init__(message)
        self.status = status
        self.payload = payload
        self.response_text = response_text


def build_authorize_url(client_id, redirect_uri, scope=None, state=None):
    params = {
        'client_id': client_id,
        'redirect_uri': redirect_uri,
        'response_type': 'code',
        'scope': scope or DEFAULT_SCOPES,
        'prompt': 'consent',
    }
    if state:
        params['state'] = state
    return '%s?%s' % (AUTHORIZE_URL, urlencode(params, quote_via=quote))


def _token_request(data):
    try:
        resp = requests.post(
            TOKEN_URL, data=data, timeout=TIMEOUT,
            headers={'Content-Type': 'application/x-www-form-urlencoded'})
    except requests.RequestException as exc:
        raise MyobApiError('Could not reach MYOB: %s' % exc) from exc
    if resp.status_code != 200:
        raise MyobApiError(
            'MYOB rejected the token request (%s): %s' % (resp.status_code, resp.text[:500]),
            status=resp.status_code, response_text=resp.text)
    return resp.json()


def exchange_code(client_id, client_secret, code, redirect_uri, scope=None):
    return _token_request({
        'client_id': client_id,
        'client_secret': client_secret,
        'grant_type': 'authorization_code',
        'code': code,
        'redirect_uri': redirect_uri,
        'scope': scope or DEFAULT_SCOPES,
    })


def refresh_access_token(client_id, client_secret, refresh_token):
    return _token_request({
        'client_id': client_id,
        'client_secret': client_secret,
        'grant_type': 'refresh_token',
        'refresh_token': refresh_token,
    })


def odata_datetime(dt):
    """Format a datetime for an OData ``$filter`` expression."""
    return "datetime'%s'" % dt.strftime('%Y-%m-%dT%H:%M:%S')


class MyobClient:
    """Stateless helper performing authenticated calls on one company file."""

    def __init__(self, client_id, get_token, refresh_token, company_file_uri=None,
                 cf_username=None, cf_password=None, sleep=time.sleep):
        self.client_id = client_id
        self._get_token = get_token
        self._refresh_token = refresh_token
        self.cf_uri = (company_file_uri or '').rstrip('/')
        self.cf_username = cf_username
        self.cf_password = cf_password
        self._sleep = sleep
        self.calls = 0

    # ------------------------------------------------------------------ core
    def _headers(self, token):
        headers = {
            'Authorization': 'Bearer %s' % token,
            'x-myobapi-key': self.client_id,
            'x-myobapi-version': 'v2',
            'Accept': 'application/json',
            'Accept-Encoding': 'gzip,deflate',
            'Content-Type': 'application/json',
        }
        if self.cf_username:
            raw = '%s:%s' % (self.cf_username, self.cf_password or '')
            headers['x-myobapi-cftoken'] = base64.b64encode(raw.encode()).decode()
        return headers

    def url(self, path):
        if path.startswith('http'):
            return path
        if not self.cf_uri:
            raise MyobApiError('No MYOB company file is selected.')
        return '%s/%s' % (self.cf_uri, path.lstrip('/'))

    def request(self, method, path, params=None, payload=None):
        url = self.url(path)
        token = self._get_token()
        refreshed = False
        attempt = 0
        while True:
            attempt += 1
            self.calls += 1
            try:
                resp = requests.request(
                    method, url, params=params,
                    data=json.dumps(payload) if payload is not None else None,
                    headers=self._headers(token), timeout=TIMEOUT)
            except requests.RequestException as exc:
                if attempt < MAX_RETRIES:
                    self._sleep(2 ** attempt)
                    continue
                raise MyobApiError('Network error calling MYOB: %s' % exc, payload=payload) from exc

            if resp.status_code == 401 and not refreshed:
                token = self._refresh_token()
                refreshed = True
                continue
            if resp.status_code in (429, 502, 503, 504) and attempt < MAX_RETRIES:
                wait = resp.headers.get('Retry-After')
                self._sleep(float(wait) if wait and wait.isdigit() else 2 ** attempt)
                continue
            if resp.status_code >= 400:
                raise MyobApiError(
                    self._error_message(resp), status=resp.status_code,
                    payload=payload, response_text=resp.text)
            return resp

    @staticmethod
    def _error_message(resp):
        try:
            body = resp.json()
        except ValueError:
            return 'MYOB error %s: %s' % (resp.status_code, (resp.text or '')[:300])
        errors = body.get('Errors') if isinstance(body, dict) else None
        if errors:
            parts = []
            for err in errors:
                msg = err.get('Message') or err.get('Name') or ''
                extra = err.get('AdditionalDetails')
                parts.append('%s%s' % (msg, ' (%s)' % extra if extra else ''))
            return 'MYOB error %s: %s' % (resp.status_code, '; '.join(parts))
        return 'MYOB error %s: %s' % (resp.status_code, json.dumps(body)[:300])

    # --------------------------------------------------------------- helpers
    def get(self, path, params=None):
        resp = self.request('GET', path, params=params)
        return resp.json() if resp.content else {}

    def get_all(self, path, filter_expr=None, page_size=PAGE_SIZE):
        """Yield every item of a collection, following ``NextPageLink``."""
        params = {'$top': page_size}
        if filter_expr:
            params['$filter'] = filter_expr
        next_url = path
        while next_url:
            data = self.get(next_url, params=params)
            for item in data.get('Items', []) or []:
                yield item
            next_url = data.get('NextPageLink')
            params = None  # the next link already contains the query string

    def create(self, path, payload):
        """POST a new record and return its UID (taken from ``Location``)."""
        resp = self.request('POST', path, payload=payload)
        location = resp.headers.get('Location') or ''
        uid = location.rstrip('/').rsplit('/', 1)[-1] if location else False
        return uid

    def update(self, path, uid, payload):
        self.request('PUT', '%s/%s' % (path.rstrip('/'), uid), payload=payload)
        return uid

    def fetch(self, path, uid):
        return self.get('%s/%s' % (path.rstrip('/'), uid))

    def list_company_files(self):
        resp = self.request('GET', API_ROOT)
        data = resp.json() if resp.content else []
        return data if isinstance(data, list) else data.get('Items', [])
