# Part of ZivoIT Cloud Vault. See LICENSE file for full copyright and licensing details.
"""WebDAV: Nextcloud, ownCloud, Synology, QNAP, TrueNAS, Apache/Nginx dav..."""
import email.utils
import xml.etree.ElementTree as ET
from urllib.parse import quote, unquote, urlsplit

from .base import BaseProvider, ProviderError, RemoteObject

DAV = '{DAV:}'
PROPFIND_BODY = (
    '<?xml version="1.0" encoding="utf-8"?>'
    '<d:propfind xmlns:d="DAV:"><d:prop><d:getcontentlength/><d:getlastmodified/>'
    '<d:resourcetype/></d:prop></d:propfind>'
)


class WebDAVProvider(BaseProvider):
    code = 'webdav'

    def __init__(self, config, session=None, token_callback=None):
        super().__init__(config, session, token_callback)
        self.base = (config.get('dav_url') or '').rstrip('/')
        if not self.base:
            raise ProviderError('WebDAV URL is required.', retryable=False)
        if config.get('dav_username'):
            self.session.auth = (config['dav_username'], config.get('dav_password') or '')
        self.session.verify = config.get('dav_verify_ssl', True)
        self._known_dirs = set()

    def _url(self, key):
        return f"{self.base}/{quote(self.join(key), safe='/-_.~')}" if key else self.base + '/'

    def _mkdirs(self, key):
        parts = self.join(key).split('/')[:-1]
        current = ''
        for part in parts:
            current = f'{current}/{part}' if current else part
            if current in self._known_dirs:
                continue
            # 201 created, 405 already exists
            self._request('MKCOL', self._url(current) + '/', expected=(201, 405, 301))
            self._known_dirs.add(current)

    def test(self):
        self._request('PROPFIND', self._url(''), expected=(207,), headers={'Depth': '0'},
                      data=PROPFIND_BODY)
        return f'WebDAV folder {self.base} reachable.'

    def put(self, key, fileobj, size):
        self._mkdirs(key)
        # small payloads as bytes: requests would switch an empty file object
        # to chunked transfer encoding, which many DAV servers reject
        body = fileobj.read() if size <= 16 * 1024 * 1024 else fileobj
        self._request('PUT', self._url(key), expected=(200, 201, 204), data=body,
                      headers={'Content-Length': str(size), 'Content-Type': 'application/octet-stream'})
        return key

    def get(self, key, ref, out):
        resp = self._request('GET', self._url(key), stream=True)
        self._stream_to(resp, out)

    def delete(self, key, ref):
        self._request('DELETE', self._url(key), expected=(200, 204, 404))

    def stat(self, key, ref):
        try:
            resp = self._request('HEAD', self._url(key), expected=(200,))
        except ProviderError as e:
            if e.status == 404:
                return None
            raise
        if 'Content-Length' in resp.headers:
            return int(resp.headers['Content-Length'])
        return None

    def listdir(self, prefix):
        res = []
        base_path = unquote(urlsplit(self.base).path).rstrip('/')
        pending = [self.join(prefix)]
        while pending:
            folder = pending.pop()
            try:
                resp = self._request('PROPFIND', self._url(folder) + ('/' if folder else ''),
                                     expected=(207,), headers={'Depth': '1'}, data=PROPFIND_BODY)
            except ProviderError as e:
                if e.status == 404:
                    continue
                raise
            for r in ET.fromstring(resp.content).findall(DAV + 'response'):
                href = unquote(urlsplit(r.find(DAV + 'href').text).path)
                rel = href[len(base_path):].strip('/') if href.startswith(base_path) else href.strip('/')
                if rel == folder.strip('/'):
                    continue
                prop = r.find(f'{DAV}propstat/{DAV}prop')
                is_dir = prop is not None and prop.find(f'{DAV}resourcetype/{DAV}collection') is not None
                if is_dir:
                    pending.append(rel)
                    continue
                size = prop.find(DAV + 'getcontentlength') if prop is not None else None
                mod = prop.find(DAV + 'getlastmodified') if prop is not None else None
                ts = None
                if mod is not None and mod.text:
                    parsed = email.utils.parsedate_to_datetime(mod.text)
                    ts = parsed.timestamp() if parsed else None
                res.append(RemoteObject(rel, rel, int(size.text) if size is not None and size.text else 0, ts))
        return res
