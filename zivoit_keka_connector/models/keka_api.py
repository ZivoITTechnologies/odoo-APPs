# -*- coding: utf-8 -*-
"""Low level Keka REST API client.

This module has no dependency on the ORM so it can be unit tested in
isolation. The ``keka.connection`` model builds a :class:`KekaClient` and
persists the access token it receives.

Keka API facts used here (developers.keka.com):

* Token endpoint: ``https://login.keka.com/connect/token`` (production) or
  ``https://login.kekademo.com/connect/token`` (sandbox). Form encoded body with
  ``grant_type=kekaapi``, ``scope=kekaapi``, ``client_id``, ``client_secret``
  and ``api_key``. Tokens are valid for 24 hours.
* Base URL: ``https://{company}.keka.com/api/v1`` (``kekademo.com`` for sandbox).
* Responses are wrapped in an envelope with ``data`` and paging information
  (``pageNumber``, ``pageSize``, ``totalPages``, ``totalRecords``,
  ``nextPage``). Default page size 100, maximum 200.
* Rate limit: 50 requests per minute, HTTP 429 when exceeded.
* Attendance and leave request lists accept ``from``/``to`` ranges of at most
  90 days.
* Attendance Log Ingestion API: ``POST https://{server}.a.keka.com/v1/logs``
  with header ``X-API-Key`` and at most 1000 punches per request.
"""
import json
import logging
import threading
import time
from collections import deque
from datetime import timedelta

import requests

_logger = logging.getLogger(__name__)

DEFAULT_TIMEOUT = 60
MAX_PAGE_SIZE = 200
MAX_RANGE_DAYS = 90
RATE_LIMIT_CALLS = 50
RATE_LIMIT_PERIOD = 60.0
MAX_RETRIES = 3
PUNCH_BATCH_SIZE = 1000

ENVIRONMENTS = {
    'production': {
        'token_url': 'https://login.keka.com/connect/token',
        'domain': 'keka.com',
    },
    'sandbox': {
        'token_url': 'https://login.kekademo.com/connect/token',
        'domain': 'kekademo.com',
    },
}


class KekaApiError(Exception):
    """Raised for any error returned by Keka or by the transport layer."""

    def __init__(self, message, status_code=None, payload=None):
        super().__init__(message)
        self.status_code = status_code
        self.payload = payload


class KekaAuthError(KekaApiError):
    """Raised when the credentials are rejected."""


class _RateLimiter:
    """Sliding window limiter shared by all clients of the same tenant."""

    _lock = threading.Lock()
    _windows = {}

    def __init__(self, key, calls=RATE_LIMIT_CALLS, period=RATE_LIMIT_PERIOD, sleep=time.sleep):
        self.key = key
        self.calls = calls
        self.period = period
        self.sleep = sleep

    def wait(self):
        with self._lock:
            window = self._windows.setdefault(self.key, deque())
            now = time.monotonic()
            while window and now - window[0] >= self.period:
                window.popleft()
            delay = 0.0
            if len(window) >= self.calls:
                delay = self.period - (now - window[0]) + 0.05
            window.append(now + max(delay, 0.0))
        if delay > 0:
            _logger.info("Keka rate limit reached for %s, waiting %.1f s", self.key, delay)
            self.sleep(delay)


def date_windows(date_from, date_to, max_days=MAX_RANGE_DAYS):
    """Split [date_from, date_to] into windows Keka accepts (<= max_days)."""
    windows = []
    start = date_from
    while start <= date_to:
        end = min(start + timedelta(days=max_days - 1), date_to)
        windows.append((start, end))
        start = end + timedelta(days=1)
    return windows


class KekaClient:
    """Small synchronous client for the Keka public API."""

    def __init__(self, company, client_id, client_secret, api_key,
                 environment='production', scope='kekaapi', grant_type='kekaapi',
                 access_token=None, token_expiry_ts=0.0, base_url=None, token_url=None,
                 timeout=DEFAULT_TIMEOUT, session=None, sleep=time.sleep,
                 token_callback=None, rate_limit=RATE_LIMIT_CALLS):
        env = ENVIRONMENTS.get(environment, ENVIRONMENTS['production'])
        company = (company or '').strip().lower()
        company = company.replace('https://', '').replace('http://', '').strip('/')
        for suffix in ('.keka.com', '.kekademo.com'):
            if company.endswith(suffix):
                company = company[: -len(suffix)]
        self.company = company
        self.base_url = (base_url or 'https://%s.%s/api/v1' % (company, env['domain'])).rstrip('/')
        self.token_url = token_url or env['token_url']
        self.client_id = client_id
        self.client_secret = client_secret
        self.api_key = api_key
        self.scope = scope or 'kekaapi'
        self.grant_type = grant_type or 'kekaapi'
        self.access_token = access_token
        self.token_expiry_ts = token_expiry_ts or 0.0
        self.timeout = timeout
        self.session = session or requests.Session()
        self.sleep = sleep
        self.token_callback = token_callback
        self.request_count = 0
        self.limiter = _RateLimiter(self.base_url, calls=rate_limit, sleep=sleep)

    # ------------------------------------------------------------------
    # Authentication
    # ------------------------------------------------------------------
    def authenticate(self):
        """Request a new access token. Returns the token response dict."""
        missing = [label for label, value in (
            ('Client ID', self.client_id), ('Client Secret', self.client_secret),
            ('API Key', self.api_key)) if not value]
        if missing:
            raise KekaAuthError('Missing Keka credentials: %s' % ', '.join(missing))
        data = {
            'grant_type': self.grant_type,
            'scope': self.scope,
            'client_id': self.client_id,
            'client_secret': self.client_secret,
            'api_key': self.api_key,
        }
        try:
            response = self.session.post(
                self.token_url, data=data, timeout=self.timeout,
                headers={'Accept': 'application/json',
                         'Content-Type': 'application/x-www-form-urlencoded'})
        except requests.RequestException as exc:
            raise KekaApiError('Could not reach the Keka identity server: %s' % exc) from exc
        payload = self._json(response)
        if response.status_code >= 400 or not payload.get('access_token'):
            message = (payload.get('error_description') or payload.get('error')
                       or response.text or 'HTTP %s' % response.status_code)
            raise KekaAuthError('Keka authentication failed: %s' % message,
                                status_code=response.status_code, payload=payload)
        self.access_token = payload['access_token']
        expires_in = int(payload.get('expires_in') or 86400)
        # renew five minutes before the real expiry
        self.token_expiry_ts = time.time() + max(expires_in - 300, 60)
        if self.token_callback:
            self.token_callback(self.access_token, self.token_expiry_ts)
        return payload

    def ensure_token(self):
        if not self.access_token or time.time() >= (self.token_expiry_ts or 0):
            self.authenticate()
        return self.access_token

    # ------------------------------------------------------------------
    # HTTP helpers
    # ------------------------------------------------------------------
    @staticmethod
    def _json(response):
        if not response.content:
            return {}
        try:
            return response.json()
        except ValueError:
            return {'raw': response.text}

    @staticmethod
    def _error_message(payload, response):
        if isinstance(payload, dict):
            errors = payload.get('errors')
            if isinstance(errors, list) and errors:
                return '; '.join(str(e.get('message', e)) if isinstance(e, dict) else str(e)
                                 for e in errors)
            if isinstance(errors, dict) and errors:
                return '; '.join('%s: %s' % (k, v) for k, v in errors.items())
            for key in ('message', 'title', 'error_description', 'error', 'raw'):
                if payload.get(key):
                    return str(payload[key])
        return 'HTTP %s %s' % (response.status_code, response.reason or '')

    def request(self, method, path, params=None, json_body=None, url=None, headers=None,
                auth=True, _retry=0, _reauth=False):
        target = url or '%s/%s' % (self.base_url, path.lstrip('/'))
        req_headers = {'Accept': 'application/json'}
        if json_body is not None:
            req_headers['Content-Type'] = 'application/json'
        if auth:
            req_headers['Authorization'] = 'Bearer %s' % self.ensure_token()
        req_headers.update(headers or {})
        self.limiter.wait()
        self.request_count += 1
        try:
            response = self.session.request(
                method, target, params=params,
                data=json.dumps(json_body) if json_body is not None else None,
                headers=req_headers, timeout=self.timeout)
        except requests.RequestException as exc:
            if _retry < MAX_RETRIES:
                self.sleep(2 ** _retry)
                return self.request(method, path, params, json_body, url, headers, auth,
                                    _retry + 1, _reauth)
            raise KekaApiError('Network error calling Keka %s: %s' % (target, exc)) from exc

        if response.status_code == 401 and auth and not _reauth:
            self.access_token = None
            return self.request(method, path, params, json_body, url, headers, auth,
                                _retry, True)
        if response.status_code == 429 or response.status_code >= 500:
            if _retry < MAX_RETRIES:
                retry_after = response.headers.get('Retry-After')
                try:
                    delay = float(retry_after)
                except (TypeError, ValueError):
                    delay = RATE_LIMIT_PERIOD if response.status_code == 429 else 2 ** (_retry + 1)
                _logger.warning('Keka returned %s on %s, retrying in %s s',
                                response.status_code, target, delay)
                self.sleep(delay)
                return self.request(method, path, params, json_body, url, headers, auth,
                                    _retry + 1, _reauth)
        payload = self._json(response)
        if response.status_code >= 400:
            raise KekaApiError('Keka API error (HTTP %s) on %s %s: %s' % (
                response.status_code, method, path or target, self._error_message(payload, response)),
                status_code=response.status_code, payload=payload)
        if isinstance(payload, dict) and payload.get('succeeded') is False:
            raise KekaApiError('Keka API error on %s %s: %s' % (
                method, path or target, self._error_message(payload, response)),
                status_code=response.status_code, payload=payload)
        return payload

    def get_all(self, path, params=None, page_size=MAX_PAGE_SIZE, max_pages=500):
        """Iterate over every record of a paginated list endpoint."""
        params = dict(params or {})
        page = 1
        records = []
        while page <= max_pages:
            params.update({'pageNumber': page, 'pageSize': page_size})
            payload = self.request('GET', path, params=params)
            data = payload.get('data') if isinstance(payload, dict) else payload
            if isinstance(data, dict):
                # some endpoints return a single object or a nested list
                data = data.get('items') or data.get('records') or [data]
            data = data or []
            records.extend(data)
            if not data or not isinstance(payload, dict):
                break
            total_pages = payload.get('totalPages')
            if total_pages is not None:
                if page >= int(total_pages or 0):
                    break
            elif 'nextPage' in payload:
                if not payload['nextPage']:
                    break
            elif len(data) < page_size:
                break
            page += 1
        return records

    # ------------------------------------------------------------------
    # Core HR
    # ------------------------------------------------------------------
    def get_employees(self, last_modified=None, employment_status=None):
        params = {}
        if last_modified:
            params['lastModified'] = last_modified
        if employment_status:
            params['employmentStatus'] = employment_status
        return self.get_all('hris/employees', params)

    def get_employee(self, employee_id):
        return self.request('GET', 'hris/employees/%s' % employee_id).get('data')

    def create_employee(self, values):
        return self.request('POST', 'hris/employees', json_body=values)

    def update_personal_details(self, employee_id, values):
        return self.request('PUT', 'hris/employees/%s/personaldetails' % employee_id,
                            json_body=values)

    def update_job_details(self, employee_id, values):
        return self.request('PUT', 'hris/employees/%s/jobdetails' % employee_id,
                            json_body=values)

    def get_departments(self, last_modified=None):
        params = {'lastModified': last_modified} if last_modified else {}
        return self.get_all('hris/departments', params)

    def get_locations(self):
        return self.get_all('hris/locations')

    def get_job_titles(self):
        return self.get_all('hris/jobtitles')

    # ------------------------------------------------------------------
    # Time: attendance and leave
    # ------------------------------------------------------------------
    def _get_ranged(self, path, date_from, date_to, extra=None):
        records = []
        for start, end in date_windows(date_from, date_to):
            params = dict(extra or {})
            params.update({'from': start.isoformat(), 'to': end.isoformat()})
            records.extend(self.get_all(path, params))
        return records

    def get_attendance(self, date_from, date_to, employee_ids=None):
        extra = {'employeeIds': ','.join(employee_ids)} if employee_ids else None
        return self._get_ranged('time/attendance', date_from, date_to, extra)

    def get_leave_types(self):
        return self.get_all('time/leavetypes')

    def get_leave_requests(self, date_from, date_to, employee_ids=None):
        extra = {'employeeIds': ','.join(employee_ids)} if employee_ids else None
        return self._get_ranged('time/leaverequests', date_from, date_to, extra)

    def create_leave_request(self, values):
        return self.request('POST', 'time/leaverequests', json_body=values)

    def get_leave_balances(self, employee_ids=None):
        params = {'employeeIds': ','.join(employee_ids)} if employee_ids else None
        return self.get_all('time/leavebalance', params)

    def push_punches(self, ingestion_url, ingestion_key, punches):
        """Send raw punches to the Attendance Log Ingestion API in batches."""
        results = []
        for index in range(0, len(punches), PUNCH_BATCH_SIZE):
            batch = punches[index:index + PUNCH_BATCH_SIZE]
            results.append(self.request(
                'POST', None, url=ingestion_url, json_body=batch, auth=False,
                headers={'X-API-Key': ingestion_key}))
        return results
