# Part of ZivoIT Cloud Vault. See LICENSE file for full copyright and licensing details.
"""Azure Blob Storage, authenticated with a container SAS token."""
import base64
import email.utils
import xml.etree.ElementTree as ET
from urllib.parse import quote

from .base import BaseProvider, ProviderError, RemoteObject

BLOCK_THRESHOLD = 64 * 1024 * 1024
BLOCK_SIZE = 16 * 1024 * 1024
API_VERSION = '2021-08-06'


class AzureBlobProvider(BaseProvider):
    code = 'azure'

    def __init__(self, config, session=None, token_callback=None):
        super().__init__(config, session, token_callback)
        url = (config.get('azure_container_url') or '').strip()
        sas = (config.get('azure_sas') or '').strip().lstrip('?')
        if '?' in url and not sas:
            url, sas = url.split('?', 1)
        self.container = url.rstrip('/')
        self.sas = sas
        if not (self.container and self.sas):
            raise ProviderError('Container URL and SAS token are required.', retryable=False)

    def _url(self, key='', extra=''):
        base = f"{self.container}/{quote(key, safe='/-_.~')}" if key else self.container
        q = '&'.join(filter(None, [extra, self.sas]))
        return f'{base}?{q}'

    def _headers(self, more=None):
        h = {'x-ms-version': API_VERSION}
        h.update(more or {})
        return h

    def test(self):
        self._request('GET', self._url(extra='restype=container&comp=list&maxresults=1'),
                      headers=self._headers())
        return f'Azure container {self.container} reachable.'

    def put(self, key, fileobj, size):
        if size <= BLOCK_THRESHOLD:
            self._request('PUT', self._url(key), expected=(201,), data=fileobj.read(),
                          headers=self._headers({'x-ms-blob-type': 'BlockBlob',
                                                 'Content-Type': 'application/octet-stream'}))
            return key
        ids, n = [], 0
        while True:
            chunk = fileobj.read(BLOCK_SIZE)
            if not chunk:
                break
            block_id = base64.b64encode(f'{n:08d}'.encode()).decode()
            self._request('PUT', self._url(key, f'comp=block&blockid={quote(block_id, safe="")}'),
                          expected=(201,), data=chunk, headers=self._headers())
            ids.append(block_id)
            n += 1
        body = '<?xml version="1.0" encoding="utf-8"?><BlockList>' + ''.join(
            f'<Latest>{i}</Latest>' for i in ids) + '</BlockList>'
        self._request('PUT', self._url(key, 'comp=blocklist'), expected=(201,), data=body.encode(),
                      headers=self._headers({'Content-Type': 'application/xml'}))
        return key

    def get(self, key, ref, out):
        resp = self._request('GET', self._url(key), headers=self._headers(), stream=True)
        self._stream_to(resp, out)

    def delete(self, key, ref):
        self._request('DELETE', self._url(key), expected=(202, 404), headers=self._headers())

    def stat(self, key, ref):
        try:
            resp = self._request('HEAD', self._url(key), headers=self._headers())
        except ProviderError as e:
            if e.status == 404:
                return None
            raise
        return int(resp.headers.get('Content-Length', 0))

    def listdir(self, prefix):
        res, marker = [], ''
        prefix = self.join(prefix) + '/' if prefix else ''
        while True:
            extra = f'restype=container&comp=list&prefix={quote(prefix, safe="")}'
            if marker:
                extra += f'&marker={quote(marker, safe="")}'
            root = ET.fromstring(self._request('GET', self._url(extra=extra), headers=self._headers()).content)
            for b in root.iter('Blob'):
                props = b.find('Properties')
                mod = props.find('Last-Modified').text if props is not None else None
                ts = email.utils.parsedate_to_datetime(mod).timestamp() if mod else None
                name = b.find('Name').text
                res.append(RemoteObject(name, name, int(props.find('Content-Length').text), ts))
            marker = (root.findtext('NextMarker') or '').strip()
            if not marker:
                return res
