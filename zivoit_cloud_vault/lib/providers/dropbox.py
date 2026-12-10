# Part of ZivoIT Cloud Vault. See LICENSE file for full copyright and licensing details.
"""Dropbox (personal and Business, offline refresh tokens)."""
import datetime
import json
from urllib.parse import urlencode

from .base import BaseProvider, OAuthMixin, ProviderError, RemoteObject

API = 'https://api.dropboxapi.com/2'
CONTENT = 'https://content.dropboxapi.com/2'
TOKEN_URL = 'https://api.dropboxapi.com/oauth2/token'
AUTH_URL = 'https://www.dropbox.com/oauth2/authorize'
SIMPLE_LIMIT = 140 * 1024 * 1024
CHUNK = 32 * 1024 * 1024


def authorize_url(client_id, redirect_uri, state):
    return AUTH_URL + '?' + urlencode({
        'client_id': client_id, 'redirect_uri': redirect_uri, 'response_type': 'code',
        'token_access_type': 'offline', 'state': state,
    })


def _arg(payload):
    # header values must be ASCII: json escapes non-ASCII characters
    return json.dumps(payload, ensure_ascii=True)


class DropboxProvider(OAuthMixin, BaseProvider):
    code = 'dropbox'
    token_url = TOKEN_URL

    def _token_payload(self):
        if not self.config.get('refresh_token'):
            return None
        return super()._token_payload()

    @staticmethod
    def _path(key):
        return '/' + BaseProvider.join(key)

    def _rpc(self, endpoint, payload=None, expected=(200,)):
        headers = self._auth()
        if payload is None:
            return self._request('POST', f'{API}/{endpoint}', expected=expected, headers=headers)
        headers['Content-Type'] = 'application/json'
        return self._request('POST', f'{API}/{endpoint}', expected=expected, headers=headers,
                             data=json.dumps(payload))

    def _content(self, endpoint, arg, data=None, stream=False):
        headers = self._auth({'Dropbox-API-Arg': _arg(arg)})
        if data is not None:
            headers['Content-Type'] = 'application/octet-stream'
        return self._request('POST', f'{CONTENT}/{endpoint}', headers=headers, data=data, stream=stream)

    def test(self):
        data = self._rpc('users/get_current_account').json()
        return f"Dropbox account {data.get('email')} reachable."

    def put(self, key, fileobj, size):
        path = self._path(key)
        commit = {'path': path, 'mode': 'overwrite', 'autorename': False, 'mute': True}
        if size <= SIMPLE_LIMIT:
            meta = self._content('files/upload', commit, data=fileobj.read()).json()
            return meta.get('id') or path
        first = fileobj.read(CHUNK)
        session_id = self._content('files/upload_session/start', {'close': False}, data=first).json()['session_id']
        offset = len(first)
        while True:
            chunk = fileobj.read(CHUNK)
            if not chunk or offset + len(chunk) >= size:
                meta = self._content('files/upload_session/finish', {
                    'cursor': {'session_id': session_id, 'offset': offset}, 'commit': commit},
                    data=chunk or b'').json()
                return meta.get('id') or path
            self._content('files/upload_session/append_v2', {
                'cursor': {'session_id': session_id, 'offset': offset}, 'close': False}, data=chunk)
            offset += len(chunk)

    def get(self, key, ref, out):
        resp = self._content('files/download', {'path': self._path(key)}, stream=True)
        self._stream_to(resp, out)

    def delete(self, key, ref):
        try:
            self._rpc('files/delete_v2', {'path': self._path(key)})
        except ProviderError as e:
            if e.status == 409 and 'not_found' in str(e):
                return
            raise

    def stat(self, key, ref):
        try:
            return int(self._rpc('files/get_metadata', {'path': self._path(key)}).json().get('size', 0))
        except ProviderError as e:
            if e.status == 409:
                return None
            raise

    def listdir(self, prefix):
        res = []
        try:
            data = self._rpc('files/list_folder', {'path': self._path(prefix) if prefix else '',
                                                   'recursive': True, 'limit': 2000}).json()
        except ProviderError as e:
            if e.status == 409:
                return res
            raise
        while True:
            for e in data.get('entries', []):
                if e.get('.tag') != 'file':
                    continue
                mod = e.get('server_modified')
                ts = datetime.datetime.fromisoformat(mod.replace('Z', '+00:00')).timestamp() if mod else None
                res.append(RemoteObject(e['path_display'].lstrip('/'), e.get('id'), int(e.get('size', 0)), ts))
            if not data.get('has_more'):
                return res
            data = self._rpc('files/list_folder/continue', {'cursor': data['cursor']}).json()
