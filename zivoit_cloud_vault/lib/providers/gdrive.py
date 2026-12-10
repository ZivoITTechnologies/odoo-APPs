# Part of ZivoIT Cloud Vault. See LICENSE file for full copyright and licensing details.
"""Google Drive / Shared Drives (OAuth user consent or service account)."""
import base64
import datetime
import json
import time
from urllib.parse import urlencode

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding

from .base import BaseProvider, OAuthMixin, ProviderError, RemoteObject

API = 'https://www.googleapis.com/drive/v3'
UPLOAD = 'https://www.googleapis.com/upload/drive/v3/files'
TOKEN_URL = 'https://oauth2.googleapis.com/token'
AUTH_URL = 'https://accounts.google.com/o/oauth2/v2/auth'
SCOPE = 'https://www.googleapis.com/auth/drive'
FOLDER_MIME = 'application/vnd.google-apps.folder'
CHUNK = 8 * 1024 * 1024  # multiple of 256 KiB
COMMON = {'supportsAllDrives': 'true'}


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b'=').decode()


def service_account_assertion(info: dict, subject=None, now=None) -> str:
    now = int(now or time.time())
    header = {'alg': 'RS256', 'typ': 'JWT'}
    claims = {'iss': info['client_email'], 'scope': SCOPE, 'aud': info.get('token_uri') or TOKEN_URL,
              'iat': now, 'exp': now + 3600}
    if subject:
        claims['sub'] = subject
    signing_input = f"{_b64(json.dumps(header).encode())}.{_b64(json.dumps(claims).encode())}"
    key = serialization.load_pem_private_key(info['private_key'].encode(), password=None)
    sig = key.sign(signing_input.encode(), padding.PKCS1v15(), hashes.SHA256())
    return f'{signing_input}.{_b64(sig)}'


def authorize_url(client_id, redirect_uri, state):
    return AUTH_URL + '?' + urlencode({
        'client_id': client_id, 'redirect_uri': redirect_uri, 'response_type': 'code',
        'scope': SCOPE, 'access_type': 'offline', 'prompt': 'consent', 'state': state,
    })


class GoogleDriveProvider(OAuthMixin, BaseProvider):
    code = 'gdrive'
    token_url = TOKEN_URL

    def __init__(self, config, session=None, token_callback=None):
        super().__init__(config, session, token_callback)
        self.root_id = (config.get('gdrive_folder_id') or 'root').strip()
        self._folders = {}

    def _token_payload(self):
        cfg = self.config
        if cfg.get('gdrive_auth') == 'service_account':
            try:
                info = json.loads(cfg.get('gdrive_service_json') or '')
            except ValueError as e:
                raise ProviderError('Invalid service account JSON.', retryable=False) from e
            return {'grant_type': 'urn:ietf:params:oauth:grant-type:jwt-bearer',
                    'assertion': service_account_assertion(info, cfg.get('gdrive_subject'))}
        if not cfg.get('refresh_token'):
            return None
        return super()._token_payload()

    def _api(self, method, url, expected=(200,), params=None, **kw):
        params = {**COMMON, **(params or {})}
        kw['headers'] = self._auth(kw.get('headers'))
        return self._request(method, url, expected=expected, params=params, **kw)

    @staticmethod
    def _q(value):
        return value.replace('\\', '\\\\').replace("'", "\\'")

    def _find_child(self, parent, name, folder=None):
        q = f"name = '{self._q(name)}' and '{parent}' in parents and trashed = false"
        if folder is True:
            q += f" and mimeType = '{FOLDER_MIME}'"
        resp = self._api('GET', f'{API}/files', params={
            'q': q, 'fields': 'files(id,name,size,mimeType)', 'pageSize': '10',
            'includeItemsFromAllDrives': 'true', 'corpora': 'allDrives',
        })
        files = resp.json().get('files', [])
        return files[0] if files else None

    def _folder(self, path, create=True):
        parent = self.root_id
        current = ''
        for part in [p for p in path.split('/') if p]:
            current = f'{current}/{part}'
            if current in self._folders:
                parent = self._folders[current]
                continue
            found = self._find_child(parent, part, folder=True)
            if not found:
                if not create:
                    return None
                found = self._api('POST', f'{API}/files', json={
                    'name': part, 'mimeType': FOLDER_MIME, 'parents': [parent]}).json()
            parent = self._folders[current] = found['id']
        return parent

    # ------------------------------------------------------------------
    def test(self):
        resp = self._api('GET', f'{API}/files/{self.root_id}', params={'fields': 'id,name'})
        return f"Google Drive folder \"{resp.json().get('name')}\" reachable."

    def put(self, key, fileobj, size):
        path, name = (key.rsplit('/', 1) if '/' in key else ('', key))
        parent = self._folder(path)
        init = self._api('POST', UPLOAD, params={'uploadType': 'resumable'}, json={
            'name': name, 'parents': [parent]}, headers={
            'X-Upload-Content-Type': 'application/octet-stream', 'X-Upload-Content-Length': str(size)})
        session_url = init.headers['Location']
        if size == 0:
            resp = self._request('PUT', session_url, expected=(200, 201), data=b'',
                                 headers={'Content-Length': '0'})
            return resp.json()['id']
        offset = 0
        while offset < size:
            chunk = fileobj.read(CHUNK)
            end = offset + len(chunk) - 1
            resp = self._request('PUT', session_url, expected=(200, 201, 308), data=chunk, headers={
                'Content-Length': str(len(chunk)), 'Content-Range': f'bytes {offset}-{end}/{size}'})
            offset = end + 1
            if resp.status_code in (200, 201):
                return resp.json()['id']
        raise ProviderError('Upload session ended without a file id.')

    def get(self, key, ref, out):
        resp = self._api('GET', f'{API}/files/{ref}', params={'alt': 'media'}, stream=True)
        self._stream_to(resp, out)

    def delete(self, key, ref):
        self._api('DELETE', f'{API}/files/{ref}', expected=(200, 204, 404))

    def stat(self, key, ref):
        try:
            data = self._api('GET', f'{API}/files/{ref}', params={'fields': 'size,trashed'}).json()
        except ProviderError as e:
            if e.status == 404:
                return None
            raise
        return None if data.get('trashed') else int(data.get('size', 0))

    def listdir(self, prefix):
        folder = self._folder(prefix, create=False) if prefix else self.root_id
        if not folder:
            return []
        res, token = [], None
        while True:
            params = {'q': f"'{folder}' in parents and trashed = false",
                      'fields': 'nextPageToken,files(id,name,size,createdTime,mimeType)',
                      'pageSize': '1000', 'includeItemsFromAllDrives': 'true', 'corpora': 'allDrives'}
            if token:
                params['pageToken'] = token
            data = self._api('GET', f'{API}/files', params=params).json()
            for f in data.get('files', []):
                if f.get('mimeType') == FOLDER_MIME:
                    continue
                created = f.get('createdTime')
                ts = datetime.datetime.fromisoformat(created.replace('Z', '+00:00')).timestamp() if created else None
                res.append(RemoteObject(self.join(prefix, f['name']), f['id'], int(f.get('size', 0)), ts))
            token = data.get('nextPageToken')
            if not token:
                return res
