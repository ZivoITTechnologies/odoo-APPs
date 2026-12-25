"""HTTP client for FASTag data providers. No Odoo dependency, so it is easy to test."""
import json
import re
import time

import requests

TIMEOUT = 30
MAX_RETRIES = 3
MAX_PAGES = 200
MAX_WAIT = 20
RETRY_STATUS = {429, 500, 502, 503, 504}

PLACEHOLDER = re.compile(r'\{\{\s*(\w+)\s*\}\}')


class FastagApiError(Exception):
    """Readable error raised for every failed provider call."""


def dig(payload, path):
    """Return the value at a dotted path such as ``data.result.0.items``.

    An empty path returns the payload itself and a missing key returns None.
    """
    value = payload
    for key in filter(None, (path or '').split('.')):
        if isinstance(value, dict):
            value = value.get(key)
        elif isinstance(value, list) and key.isdigit() and int(key) < len(value):
            value = value[int(key)]
        else:
            return None
    return value


def render_template(template, values):
    """Replace ``{{name}}`` placeholders in every string of a JSON structure."""
    if isinstance(template, dict):
        return {key: render_template(value, values) for key, value in template.items()}
    if isinstance(template, list):
        return [render_template(value, values) for value in template]
    if isinstance(template, str):
        whole = PLACEHOLDER.fullmatch(template.strip())
        if whole:
            return values.get(whole.group(1), '')
        return PLACEHOLDER.sub(lambda match: str(values.get(match.group(1), '')), template)
    return template


class FastagApiClient:

    def __init__(self, auth_type='bearer', api_key=None, key_header=None, username=None,
                 password=None, extra_headers=None, session=None, sleep=time.sleep):
        self.session = session or requests.Session()
        self.sleep = sleep
        self.secrets = [secret for secret in (api_key, password) if secret]
        self.auth = None
        self.headers = {'Accept': 'application/json', 'Content-Type': 'application/json'}
        if auth_type == 'bearer':
            self.headers['Authorization'] = f'Bearer {api_key or ""}'
        elif auth_type == 'header':
            self.headers[key_header or 'X-API-Key'] = api_key or ''
        elif auth_type == 'basic':
            self.auth = (username or '', password or '')
        self.headers.update(extra_headers or {})

    def _clean(self, text):
        """Keep credentials out of messages that end up in the sync log."""
        text = str(text)
        for secret in self.secrets:
            text = text.replace(secret, '***')
        return text[:500]

    def _wait(self, response, attempt):
        delay = 2 ** attempt
        header = response.headers.get('Retry-After', '') if response is not None else ''
        if header.isdigit():
            delay = int(header)
        self.sleep(min(delay, MAX_WAIT))

    def call(self, method, url, params):
        """Call the provider and return the decoded JSON body."""
        arguments = {'headers': self.headers, 'auth': self.auth, 'timeout': TIMEOUT,
                     'allow_redirects': False}
        arguments['params' if method == 'GET' else 'json'] = params
        for attempt in range(MAX_RETRIES + 1):
            last = attempt == MAX_RETRIES
            try:
                response = self.session.request(method, url, **arguments)
            except (requests.ConnectionError, requests.Timeout) as error:
                if last:
                    raise FastagApiError(
                        f'The provider could not be reached: {self._clean(error)}') from error
                self._wait(None, attempt)
                continue
            except requests.RequestException as error:
                raise FastagApiError(f'The request is not valid: {self._clean(error)}') from error
            if response.status_code in RETRY_STATUS and not last:
                self._wait(response, attempt)
                continue
            return self._decode(response)
        raise FastagApiError('The provider did not answer.')

    def _decode(self, response):
        status = response.status_code
        if status in (401, 403):
            raise FastagApiError(
                f'The provider refused the credentials (HTTP {status}). '
                'Check the API key and that your IP address is allowed.')
        if status == 429:
            raise FastagApiError('The provider rate limit was reached. Try again later.')
        if not 200 <= status < 300:
            raise FastagApiError(
                f'The provider answered with HTTP {status}: {self._clean(response.text)[:200]}')
        try:
            return response.json()
        except (json.JSONDecodeError, ValueError) as error:
            raise FastagApiError('The provider did not answer with valid JSON.') from error

    def fetch_transactions(self, method, url, template, values, path, page_size=0):
        """Return the raw transaction rows, following pages when page_size is set."""
        rows = []
        previous = None
        for page in range(1, MAX_PAGES + 1):
            params = render_template(template, {**values, 'page': page, 'page_size': page_size})
            payload = self.call(method, url, params)
            batch = dig(payload, path)
            if batch is None:
                message = payload.get('message') or payload.get('error') if isinstance(payload, dict) else ''
                if message:
                    raise FastagApiError(f'The provider reported: {self._clean(message)}')
                raise FastagApiError(
                    f'No transaction list was found at "{path}" in the provider answer. '
                    'Check the response mapping.')
            if isinstance(batch, dict):
                batch = [batch]
            if not isinstance(batch, list):
                raise FastagApiError(f'The value at "{path}" is not a list of transactions.')
            # Some providers ignore the page number and repeat the first page.
            if batch and batch == previous:
                break
            rows.extend(batch)
            previous = batch
            if not page_size or len(batch) < page_size:
                break
        return rows
