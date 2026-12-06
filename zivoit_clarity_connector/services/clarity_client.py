# -*- coding: utf-8 -*-
# Part of Zivo IT Technologies. See LICENSE file for full copyright and licensing details.
"""Thin, dependency-light client for the Broadcom Clarity (Clarity PPM / CA PPM) REST API v1.

Supports:
  * API-key authentication (``Authorization: Bearer <key>`` + ``x-api-ppm-client: <client id>``)
  * Basic authentication (username / password) for on-premise systems that still allow it
  * Offset/limit pagination (Clarity caps ``limit`` at 500 for GET)
  * Clarity filter expressions, e.g. ``(isActive = true) and (lastUpdatedDate > '2026-01-01T00:00:00')``
  * Automatic retry with back-off on HTTP 429 / 502 / 503 / 504
"""
import base64
import logging
import time

import requests

_logger = logging.getLogger(__name__)

MAX_PAGE_SIZE = 500
RETRY_STATUSES = (429, 502, 503, 504)


class ClarityError(Exception):
    """Raised for any non-2xx answer from Clarity (or a transport failure)."""

    def __init__(self, message, status=None, code=None, payload=None):
        super().__init__(message)
        self.message = message
        self.status = status
        self.code = code
        self.payload = payload

    def __str__(self):
        parts = []
        if self.status:
            parts.append('HTTP %s' % self.status)
        if self.code:
            parts.append(str(self.code))
        parts.append(self.message or '')
        return ' - '.join(p for p in parts if p)


class ClarityClient:

    def __init__(self, base_url, context='ppm', auth_type='api_key', client_id=None, api_key=None,
                 username=None, password=None, timeout=30, verify_ssl=True, max_retries=3, session=None):
        if not base_url:
            raise ClarityError('Clarity URL is not configured.')
        base_url = base_url.strip().rstrip('/')
        if not base_url.startswith(('http://', 'https://')):
            base_url = 'https://' + base_url
        context = (context or 'ppm').strip('/')
        self.root = '%s/%s/rest/v1' % (base_url, context)
        self.auth_type = auth_type
        self.client_id = client_id
        self.api_key = api_key
        self.username = username
        self.password = password
        self.timeout = timeout
        self.verify_ssl = verify_ssl
        self.max_retries = max(0, int(max_retries or 0))
        self.session = session or requests.Session()
        self.request_count = 0

    # ------------------------------------------------------------------ auth
    def _auth_headers(self):
        headers = {'Accept': 'application/json'}
        if self.auth_type == 'api_key':
            if not self.api_key:
                raise ClarityError('API key is missing.')
            headers['Authorization'] = 'Bearer %s' % self.api_key.strip()
            if self.client_id:
                headers['x-api-ppm-client'] = self.client_id.strip()
        else:
            if not (self.username and self.password):
                raise ClarityError('Username / password are missing.')
            token = base64.b64encode(('%s:%s' % (self.username, self.password)).encode()).decode()
            headers['Authorization'] = 'Basic %s' % token
        return headers

    # --------------------------------------------------------------- request
    def request(self, method, path, params=None, payload=None, headers=None):
        url = path if path.startswith('http') else '%s/%s' % (self.root, path.lstrip('/'))
        all_headers = self._auth_headers()
        if payload is not None:
            all_headers['Content-Type'] = 'application/json'
        all_headers.update(headers or {})
        attempt = 0
        while True:
            attempt += 1
            self.request_count += 1
            try:
                resp = self.session.request(method, url, params=params, json=payload, headers=all_headers,
                                            timeout=self.timeout, verify=self.verify_ssl)
            except requests.exceptions.RequestException as e:
                if attempt <= self.max_retries:
                    time.sleep(min(2 ** attempt, 10))
                    continue
                raise ClarityError('Connection to Clarity failed: %s' % e) from e
            if resp.status_code in RETRY_STATUSES and attempt <= self.max_retries:
                wait = resp.headers.get('Retry-After')
                try:
                    wait = float(wait)
                except (TypeError, ValueError):
                    wait = 2 ** attempt
                _logger.info('Clarity %s %s returned %s, retrying in %ss', method, url, resp.status_code, wait)
                time.sleep(min(wait, 30))
                continue
            return self._handle(resp, method, url)

    @staticmethod
    def _handle(resp, method, url):
        data = None
        if resp.content:
            try:
                data = resp.json()
            except ValueError:
                data = None
        if resp.status_code >= 400:
            message, code = resp.reason or 'Error', None
            if isinstance(data, dict):
                message = data.get('errorMessage') or data.get('message') or message
                code = data.get('errorCode') or data.get('code')
                # Clarity can return a list of nested errors for bulk/field validation
                errors = data.get('errors') or data.get('_errors')
                if errors and isinstance(errors, list):
                    details = '; '.join(
                        (e.get('errorMessage') or str(e)) if isinstance(e, dict) else str(e) for e in errors)
                    message = '%s (%s)' % (message, details)
            elif resp.text:
                message = resp.text[:300]
            raise ClarityError(message, status=resp.status_code, code=code, payload=data)
        return data if data is not None else {}

    def get(self, path, params=None, headers=None):
        return self.request('GET', path, params=params, headers=headers)

    def post(self, path, payload, headers=None):
        return self.request('POST', path, payload=payload, headers=headers)

    def patch(self, path, payload, headers=None):
        return self.request('PATCH', path, payload=payload, headers=headers)

    def put(self, path, payload, headers=None):
        return self.request('PUT', path, payload=payload, headers=headers)

    # ------------------------------------------------------------ iteration
    def iterate(self, path, fields=None, filter=None, page_size=100, sort=None, extra_params=None, headers=None):
        """Yield every record of a Clarity collection, transparently paging with offset/limit."""
        page_size = max(1, min(int(page_size or 100), MAX_PAGE_SIZE))
        offset = 0
        while True:
            params = {'offset': offset, 'limit': page_size}
            if fields:
                params['fields'] = ','.join(fields) if isinstance(fields, (list, tuple)) else fields
            if filter:
                params['filter'] = filter
            if sort:
                params['sort'] = sort
            params.update(extra_params or {})
            data = self.get(path, params=params, headers=headers)
            results = data.get('_results') or []
            for rec in results:
                yield rec
            total = data.get('_totalCount')
            offset += len(results)
            if not results or len(results) < page_size or (total is not None and offset >= int(total)):
                break

    def ping(self):
        """Cheap authenticated call used by *Test Connection*. Returns the visible project count."""
        data = self.get('projects', params={'limit': 1, 'fields': 'code,name'})
        return data.get('_totalCount', len(data.get('_results') or []))


# ---------------------------------------------------------------- helpers
def lookup_id(value):
    """Clarity lookups come back as ``{"id": "...", "displayValue": "..."}``; plain values pass through."""
    if isinstance(value, dict):
        return value.get('id') if value.get('id') is not None else value.get('_internalId')
    return value


def lookup_label(value):
    if isinstance(value, dict):
        return value.get('displayValue') or value.get('name') or value.get('id')
    return value


def internal_id(record):
    rid = record.get('_internalId', record.get('id'))
    return str(rid) if rid is not None else False


def clarity_date(value):
    """'2026-03-01T08:00:00' -> '2026-03-01'; returns False if empty."""
    if not value:
        return False
    return str(value)[:10]


def tsv_segments(tsv):
    """Return [(date_str, value)] from a Clarity time-scaled value (actuals)."""
    if not isinstance(tsv, dict):
        return []
    seg_list = tsv.get('segmentList') or {}
    segments = seg_list.get('segments') if isinstance(seg_list, dict) else seg_list
    out = []
    for seg in segments or []:
        start = clarity_date(seg.get('start'))
        if start:
            out.append((start, float(seg.get('value') or 0.0)))
    return out


def build_tsv(day_values, start, finish):
    """Build a Clarity TSV payload from {date_str: value} (values already in Clarity units)."""
    segments = [{'start': '%sT00:00:00' % d, 'finish': '%sT00:00:00' % d, 'value': v}
                for d, v in sorted(day_values.items())]
    return {
        '_type': 'tsv',
        'curveType': 'value',
        'dataType': 'numeric',
        'start': '%sT00:00:00' % start,
        'finish': '%sT00:00:00' % finish,
        'total': sum(day_values.values()),
        'segmentList': {'segments': segments},
    }
