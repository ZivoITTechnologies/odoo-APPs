# -*- coding: utf-8 -*-
"""Thin, testable client for the Meta Graph API and the Conversions API."""
import hashlib
import hmac
import json
import logging
import re

import requests

_logger = logging.getLogger(__name__)

GRAPH_HOST = 'https://graph.facebook.com'
DEFAULT_TIMEOUT = 20

LEAD_FIELDS = ','.join([
    'id', 'created_time', 'ad_id', 'ad_name', 'adset_id', 'adset_name',
    'campaign_id', 'campaign_name', 'form_id', 'field_data',
    'custom_disclaimer_responses', 'is_organic', 'platform', 'partner_name',
])
FORM_FIELDS = 'id,name,status,locale,questions,created_time,leads_count'


class MetaApiError(Exception):
    """Raised for any error returned by Meta or by the transport layer."""

    def __init__(self, message, code=None, subcode=None, http_status=None, retryable=True):
        message = redact(message)
        super().__init__(message)
        self.code = code
        self.subcode = subcode
        self.http_status = http_status
        # Auth / permission errors are not worth retrying automatically
        self.retryable = retryable


_SECRET_RE = re.compile(r'(access_token|input_token|appsecret_proof|client_secret|fb_exchange_token)=[^&\s\'"]+')


def redact(text):
    """Never let a token or secret leak into logs, chatter or error messages."""
    return _SECRET_RE.sub(r'\1=***', str(text or ''))


def compute_signature(app_secret, body):
    """Signature Meta sends in the X-Hub-Signature-256 header."""
    digest = hmac.new((app_secret or '').encode(), body or b'', hashlib.sha256).hexdigest()
    return 'sha256=%s' % digest


def verify_signature(app_secret, body, header_value):
    if not app_secret or not header_value:
        return False
    return hmac.compare_digest(compute_signature(app_secret, body), header_value.strip())


def sha256_normalized(value):
    """SHA-256 hash of a normalised identifier as required by the Conversions API."""
    if not value:
        return None
    return hashlib.sha256(value.strip().lower().encode()).hexdigest()


class MetaGraphClient:
    """Stateless Graph API wrapper. One instance per call site."""

    def __init__(self, version='v24.0', app_id=None, app_secret=None, timeout=DEFAULT_TIMEOUT,
                 use_appsecret_proof=True):
        self.version = (version or 'v24.0').strip()
        self.app_id = app_id
        self.app_secret = app_secret
        self.timeout = timeout
        self.use_appsecret_proof = use_appsecret_proof

    # ------------------------------------------------------------------ core
    def _url(self, path):
        if path.startswith('http'):
            return path
        return '%s/%s/%s' % (GRAPH_HOST, self.version, path.lstrip('/'))

    def _proof(self, token):
        if not (self.use_appsecret_proof and self.app_secret and token):
            return None
        return hmac.new(self.app_secret.encode(), token.encode(), hashlib.sha256).hexdigest()

    def request(self, method, path, token=None, params=None, data=None, json_body=None):
        params = dict(params or {})
        if token and 'access_token=' not in path:
            params.setdefault('access_token', token)
            proof = self._proof(token)
            if proof:
                params.setdefault('appsecret_proof', proof)
        try:
            response = requests.request(
                method, self._url(path), params=params, data=data, json=json_body,
                timeout=self.timeout)
        except requests.exceptions.RequestException as e:
            raise MetaApiError('Network error while calling Meta (%s). Check the server internet access.'
                               % e.__class__.__name__, retryable=True) from e
        try:
            payload = response.json()
        except ValueError:
            payload = {}
        if response.status_code >= 400 or (isinstance(payload, dict) and payload.get('error')):
            err = payload.get('error', {}) if isinstance(payload, dict) else {}
            code = err.get('code')
            # 190 = invalid/expired token, 10/200-299 = permissions -> not retryable
            retryable = not (code == 190 or code == 10 or (isinstance(code, int) and 200 <= code < 300))
            raise MetaApiError(
                err.get('message') or 'Meta returned HTTP %s' % response.status_code,
                code=code, subcode=err.get('error_subcode'),
                http_status=response.status_code, retryable=retryable)
        return payload

    def get(self, path, token=None, params=None):
        return self.request('GET', path, token=token, params=params)

    def post(self, path, token=None, params=None, data=None, json_body=None):
        return self.request('POST', path, token=token, params=params, data=data, json_body=json_body)

    def paginate(self, path, token=None, params=None, max_pages=50):
        """Yield every item of a paginated edge, following paging.next."""
        payload = self.get(path, token=token, params=params)
        pages = 0
        while True:
            for item in payload.get('data', []):
                yield item
            pages += 1
            next_url = (payload.get('paging') or {}).get('next')
            if not next_url or pages >= max_pages:
                break
            payload = self.get(next_url)

    # ------------------------------------------------------------- endpoints
    def debug_token(self, token):
        app_token = '%s|%s' % (self.app_id, self.app_secret)
        return self.get('debug_token', params={'input_token': token, 'access_token': app_token}).get('data', {})

    def exchange_long_lived(self, short_token):
        return self.get('oauth/access_token', params={
            'grant_type': 'fb_exchange_token', 'client_id': self.app_id,
            'client_secret': self.app_secret, 'fb_exchange_token': short_token,
        })

    def me(self, token):
        return self.get('me', token=token, params={'fields': 'id,name'})

    def list_pages(self, token):
        return list(self.paginate('me/accounts', token=token, params={
            'fields': 'id,name,access_token,category,tasks', 'limit': 100}))

    def list_forms(self, page_id, page_token):
        return list(self.paginate('%s/leadgen_forms' % page_id, token=page_token, params={
            'fields': FORM_FIELDS, 'limit': 100}))

    def subscribe_page(self, page_id, page_token):
        return self.post('%s/subscribed_apps' % page_id, token=page_token,
                         data={'subscribed_fields': 'leadgen'})

    def unsubscribe_page(self, page_id, page_token):
        return self.request('DELETE', '%s/subscribed_apps' % page_id, token=page_token)

    def get_lead(self, leadgen_id, token):
        return self.get(str(leadgen_id), token=token, params={'fields': LEAD_FIELDS})

    def list_form_leads(self, form_id, token, since_ts=None, until_ts=None, max_pages=50):
        filtering = []
        if since_ts:
            filtering.append({'field': 'time_created', 'operator': 'GREATER_THAN', 'value': int(since_ts)})
        if until_ts:
            filtering.append({'field': 'time_created', 'operator': 'LESS_THAN', 'value': int(until_ts)})
        params = {'fields': LEAD_FIELDS, 'limit': 100}
        if filtering:
            params['filtering'] = json.dumps(filtering)
        return self.paginate('%s/leads' % form_id, token=token, params=params, max_pages=max_pages)

    def send_conversion_events(self, dataset_id, token, events, test_event_code=None):
        body = {'data': json.dumps(events)}
        if test_event_code:
            body['test_event_code'] = test_event_code
        return self.post('%s/events' % dataset_id, token=token, data=body)
