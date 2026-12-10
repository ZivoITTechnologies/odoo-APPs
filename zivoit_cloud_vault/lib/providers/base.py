# Part of ZivoIT Cloud Vault. See LICENSE file for full copyright and licensing details.
import logging
import time

import requests

_logger = logging.getLogger(__name__)

RETRY_STATUS = {429, 500, 502, 503, 504}


class ProviderError(Exception):
    """Error raised by a storage provider. ``retryable`` hints the queue."""

    def __init__(self, message, retryable=True, status=None):
        super().__init__(message)
        self.retryable = retryable
        self.status = status


class RemoteObject:
    __slots__ = ('key', 'ref', 'size', 'modified')

    def __init__(self, key, ref=None, size=0, modified=None):
        self.key = key
        self.ref = ref or key
        self.size = size or 0
        self.modified = modified  # epoch seconds or None

    def __repr__(self):
        return f'RemoteObject({self.key!r}, size={self.size})'


class BaseProvider:
    """Common interface of all storage providers.

    Keys are '/'-separated relative paths. ``ref`` is the provider specific
    identifier returned by :meth:`put` (the key itself for path based
    storages, a file id for Google Drive / OneDrive).
    """
    code = 'base'
    can_presign = False
    http_retries = 3

    def __init__(self, config, session=None, token_callback=None):
        self.config = config
        self.timeout = int(config.get('timeout') or 120)
        self.session = session or requests.Session()
        self.token_callback = token_callback

    # ---------------------------------------------------------- helpers
    def _request(self, method, url, expected=(200,), retry=True, **kw):
        kw.setdefault('timeout', self.timeout)
        attempts = self.http_retries if retry else 1
        last = None
        for attempt in range(attempts):
            body = kw.get('data')
            if attempt and hasattr(body, 'seek'):
                body.seek(0)
            try:
                resp = self.session.request(method, url, **kw)
            except requests.RequestException as e:
                last = ProviderError(f'{method} {self._safe(url)}: {e}', retryable=True)
                time.sleep(min(2 ** attempt, 8))
                continue
            if resp.status_code in expected:
                return resp
            last = ProviderError(
                f'{method} {self._safe(url)} -> HTTP {resp.status_code}: {resp.text[:400]}',
                retryable=resp.status_code in RETRY_STATUS, status=resp.status_code)
            if resp.status_code not in RETRY_STATUS:
                break
            retry_after = resp.headers.get('Retry-After', '')
            time.sleep(min(int(retry_after) if retry_after.isdigit() else 2 ** attempt, 15))
        raise last

    @staticmethod
    def _safe(url):
        return url.split('?', 1)[0]

    @staticmethod
    def join(*parts):
        segs = []
        for p in parts:
            if p:
                segs.extend(s for s in str(p).split('/') if s not in ('', '.', '..'))
        return '/'.join(segs)

    # ---------------------------------------------------------- interface
    def test(self):
        """Check credentials and the target. Return a human readable message."""
        raise NotImplementedError

    def put(self, key, fileobj, size):
        """Upload ``fileobj`` (seekable, positioned at 0). Return the ref."""
        raise NotImplementedError

    def get(self, key, ref, out):
        """Download the object into the writable file object ``out``."""
        raise NotImplementedError

    def delete(self, key, ref):
        """Delete the object. Missing objects must not raise."""
        raise NotImplementedError

    def stat(self, key, ref):
        """Return the remote size in bytes, or None when missing."""
        raise NotImplementedError

    def listdir(self, prefix):
        """Return the list of RemoteObject directly or recursively under prefix."""
        raise NotImplementedError

    def presign(self, key, ref, expires=300, filename=None, mimetype=None):
        return None

    def _stream_to(self, resp, out):
        for chunk in resp.iter_content(1024 * 1024):
            if chunk:
                out.write(chunk)


class OAuthMixin:
    """Access token cache + refresh for OAuth based providers."""
    token_url = None

    def _token_payload(self):
        cfg = self.config
        return {
            'grant_type': 'refresh_token',
            'refresh_token': cfg.get('refresh_token'),
            'client_id': cfg.get('client_id'),
            'client_secret': cfg.get('client_secret'),
        }

    def _access_token(self):
        cfg = self.config
        if cfg.get('access_token') and float(cfg.get('token_expiry') or 0) > time.time() + 60:
            return cfg['access_token']
        payload = self._token_payload()
        if not payload:
            raise ProviderError('The backend is not connected (missing refresh token).', retryable=False)
        resp = self.session.post(self._token_endpoint(), data=payload, timeout=self.timeout)
        if resp.status_code != 200:
            raise ProviderError(f'Token refresh failed: HTTP {resp.status_code} {resp.text[:300]}',
                                retryable=resp.status_code in RETRY_STATUS, status=resp.status_code)
        data = resp.json()
        cfg['access_token'] = data['access_token']
        cfg['token_expiry'] = time.time() + int(data.get('expires_in', 3600))
        if data.get('refresh_token'):
            cfg['refresh_token'] = data['refresh_token']
        if self.token_callback:
            self.token_callback(cfg['access_token'], cfg['token_expiry'], data.get('refresh_token'))
        return cfg['access_token']

    def _token_endpoint(self):
        return self.token_url

    def _auth(self, headers=None):
        h = dict(headers or {})
        h['Authorization'] = f'Bearer {self._access_token()}'
        return h
