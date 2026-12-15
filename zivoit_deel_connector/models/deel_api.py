# -*- coding: utf-8 -*-
"""Low level Deel REST API client.

This module is framework independent (no Odoo imports) so it can be unit
tested in isolation and re-used by the webhook controller and the cron.
"""
import copy
import hashlib
import hmac
import json
import logging
import time
import uuid
from datetime import date

import requests

from .deel_demo_data import DEMO_DATA

_logger = logging.getLogger(__name__)

DEEL_BASE_URLS = {
    'production': 'https://api.letsdeel.com/rest/v2',
    'sandbox': 'https://api-sandbox.demo.deel.com/rest/v2',
}

RETRY_STATUS = (429, 500, 502, 503, 504)


class DeelApiError(Exception):
    """Raised when the Deel API answers with an error."""

    def __init__(self, message, status_code=None, payload=None):
        super().__init__(message)
        self.status_code = status_code
        self.payload = payload


def compute_signature(signing_key, raw_body):
    """Deel signs webhooks with HMAC-SHA256 of the string 'POST' + raw body."""
    if isinstance(raw_body, str):
        raw_body = raw_body.encode('utf-8')
    return hmac.new(
        (signing_key or '').encode('utf-8'),
        b'POST' + (raw_body or b''),
        hashlib.sha256,
    ).hexdigest()


def verify_signature(signing_key, raw_body, received_signature):
    if not signing_key or not received_signature:
        return False
    expected = compute_signature(signing_key, raw_body)
    return hmac.compare_digest(expected, received_signature.strip())


class DeelClient:
    """Thin wrapper around the Deel REST API v2."""

    def __init__(self, base_url, token, timeout=30, max_retries=3, page_size=100,
                 session=None):
        if not token:
            raise DeelApiError('A Deel API token is required.')
        self.base_url = (base_url or DEEL_BASE_URLS['production']).rstrip('/')
        self.token = token
        self.timeout = timeout
        self.max_retries = max(0, int(max_retries or 0))
        self.page_size = page_size
        self.session = session or requests.Session()

    # ------------------------------------------------------------------
    # transport
    # ------------------------------------------------------------------
    def _headers(self):
        return {
            'Authorization': 'Bearer %s' % self.token,
            'Accept': 'application/json',
            'Content-Type': 'application/json',
            'User-Agent': 'ZivoIT-Odoo-Deel-Connector/19.0',
        }

    @staticmethod
    def _error_message(response):
        try:
            payload = response.json()
        except ValueError:
            return (response.text or '')[:500] or response.reason, None
        errors = payload.get('errors') if isinstance(payload, dict) else None
        if errors and isinstance(errors, list):
            msg = '; '.join(str(e.get('message', e)) if isinstance(e, dict) else str(e)
                            for e in errors)
        elif isinstance(payload, dict) and payload.get('message'):
            msg = payload['message']
        else:
            msg = response.reason or 'Unknown error'
        return msg, payload

    def request(self, method, path, params=None, payload=None):
        url = path if path.startswith('http') else '%s/%s' % (self.base_url, path.lstrip('/'))
        attempt = 0
        while True:
            attempt += 1
            try:
                response = self.session.request(
                    method, url, headers=self._headers(), params=params,
                    data=json.dumps(payload) if payload is not None else None,
                    timeout=self.timeout,
                )
            except requests.exceptions.RequestException as exc:
                if attempt <= self.max_retries:
                    time.sleep(min(2 ** attempt, 20))
                    continue
                raise DeelApiError('Could not reach Deel: %s' % exc) from exc

            if response.status_code in RETRY_STATUS and attempt <= self.max_retries:
                retry_after = response.headers.get('Retry-After')
                try:
                    wait = float(retry_after) if retry_after else 2 ** attempt
                except ValueError:
                    wait = 2 ** attempt
                _logger.info('Deel API %s %s -> %s, retrying in %ss',
                             method, path, response.status_code, wait)
                time.sleep(min(wait, 30))
                continue

            if response.status_code >= 400:
                msg, body = self._error_message(response)
                raise DeelApiError('Deel API error %s on %s %s: %s' % (
                    response.status_code, method, path, msg),
                    status_code=response.status_code, payload=body)
            if response.status_code == 204 or not response.content:
                return {}
            try:
                return response.json()
            except ValueError as exc:
                raise DeelApiError('Deel returned an invalid JSON response.') from exc

    def get(self, path, params=None):
        return self.request('GET', path, params=params)

    def post(self, path, payload):
        return self.request('POST', path, payload=payload)

    def paginate(self, path, params=None, cursor_param='after_cursor', max_pages=1000):
        """Yield every item of a list endpoint.

        Deel uses either cursor pagination (``page.cursor`` / ``next_cursor``)
        or offset pagination (``limit`` / ``offset``). Both are supported.
        """
        params = dict(params or {})
        params.setdefault('limit', self.page_size)
        limit = int(params['limit'])
        offset = int(params.get('offset', 0))
        seen_cursors = set()
        for _page in range(max_pages):
            response = self.get(path, params=params)
            data = response.get('data', []) if isinstance(response, dict) else response
            if isinstance(data, dict):
                data = data.get('items') or data.get('rows') or [data]
            for item in data or []:
                yield item
            page, cursor = {}, None
            if isinstance(response, dict):
                page = response.get('page') or {}
                if not isinstance(page, dict):
                    page = {}
                cursor = (page.get('cursor') or page.get('next_cursor') or
                          response.get('next_cursor') or response.get('cursor'))
            if cursor:
                if cursor in seen_cursors:
                    break
                seen_cursors.add(cursor)
                params.pop('offset', None)
                params[cursor_param] = cursor
                continue
            total = page.get('total_rows') if isinstance(page, dict) else None
            if not data or len(data) < limit:
                break
            offset += limit
            if total is not None and offset >= int(total):
                break
            params['offset'] = offset

    # ------------------------------------------------------------------
    # business endpoints
    # ------------------------------------------------------------------
    def get_organization(self):
        response = self.get('organizations')
        data = response.get('data') if isinstance(response, dict) else None
        if isinstance(data, list):
            data = data[0] if data else {}
        return data or {}

    def list_people(self):
        return self.paginate('people', cursor_param='cursor')

    def list_departments(self):
        return self.paginate('departments', cursor_param='cursor')

    def list_legal_entities(self):
        return self.paginate('legal-entities', cursor_param='cursor')

    def list_contracts(self):
        return self.paginate('contracts', cursor_param='after_cursor')

    def get_contract(self, contract_id):
        return (self.get('contracts/%s' % contract_id) or {}).get('data') or {}

    def list_invoices(self, issued_from=None):
        params = {'status': 'all'}
        if issued_from:
            params['issued_from_date'] = issued_from
        return self.paginate('invoices', params=params, cursor_param='cursor')

    def list_deel_invoices(self):
        return self.paginate('invoices/deel', cursor_param='cursor')

    def get_invoice_download_url(self, invoice_id):
        data = (self.get('invoices/%s/download' % invoice_id) or {}).get('data') or {}
        return data.get('url')

    def list_timesheets(self, contract_id=None):
        params = {}
        if contract_id:
            params['contract_id'] = contract_id
        return self.paginate('timesheets', params=params, cursor_param='cursor')

    def create_timesheet(self, contract_id, quantity, work_date, description):
        payload = {'data': {
            'contract_id': contract_id,
            'quantity': quantity,
            'date': work_date,
            'description': description or '',
            'is_auto_approved': False,
        }}
        return (self.post('timesheets', payload) or {}).get('data') or {}

    def list_time_offs(self):
        return self.paginate('time_offs', cursor_param='cursor')


class DeelDemoClient(DeelClient):
    """Offline client returning realistic sample data.

    Used by the 'Demo' environment so that the connector can be evaluated
    (and screenshots produced) without a Deel account.
    """

    def __init__(self, *args, **kwargs):  # pylint: disable=super-init-not-called
        self.base_url = 'demo://deel'
        self.token = 'demo'
        self.page_size = 100
        self._created = []

    def request(self, method, path, params=None, payload=None):
        raise DeelApiError('Raw requests are not available in demo mode.')

    @staticmethod
    def _items(key):
        return iter(copy.deepcopy(DEMO_DATA[key]))

    def get_organization(self):
        return copy.deepcopy(DEMO_DATA['organization'])

    def list_people(self):
        return self._items('people')

    def list_departments(self):
        return self._items('departments')

    def list_legal_entities(self):
        return self._items('legal_entities')

    def list_contracts(self):
        return self._items('contracts')

    def get_contract(self, contract_id):
        for contract in DEMO_DATA['contracts']:
            if contract['id'] == contract_id:
                return copy.deepcopy(contract)
        raise DeelApiError('Contract %s not found' % contract_id, status_code=404)

    def list_invoices(self, issued_from=None):
        return self._items('invoices')

    def list_deel_invoices(self):
        return self._items('deel_invoices')

    def get_invoice_download_url(self, invoice_id):
        return 'https://app.deel.com/invoices/%s' % invoice_id

    def list_timesheets(self, contract_id=None):
        items = copy.deepcopy(DEMO_DATA['timesheets'])
        if contract_id:
            items = [t for t in items if t['contract_id'] == contract_id]
        return iter(items)

    def create_timesheet(self, contract_id, quantity, work_date, description):
        record = {
            'id': 'ts_demo_%s' % uuid.uuid4().hex[:10],
            'contract_id': contract_id,
            'quantity': quantity,
            'date': work_date if isinstance(work_date, str) else str(work_date or date.today()),
            'description': description,
            'status': 'pending',
        }
        self._created.append(record)
        return record

    def list_time_offs(self):
        return self._items('time_offs')
