# Part of ZivoIT Cloud Vault. See LICENSE file for full copyright and licensing details.
"""Microsoft OneDrive / SharePoint document libraries (Microsoft Graph)."""
import datetime
from urllib.parse import quote, urlencode, urlsplit

from .base import BaseProvider, OAuthMixin, ProviderError, RemoteObject

GRAPH = 'https://graph.microsoft.com/v1.0'
LOGIN = 'https://login.microsoftonline.com'
DELEGATED_SCOPE = 'offline_access Files.ReadWrite.All Sites.ReadWrite.All'
SIMPLE_LIMIT = 4 * 1024 * 1024
CHUNK = 327680 * 16  # 5 MiB, multiple of 320 KiB as required by Graph


def authorize_url(tenant, client_id, redirect_uri, state):
    return f'{LOGIN}/{tenant or "common"}/oauth2/v2.0/authorize?' + urlencode({
        'client_id': client_id, 'redirect_uri': redirect_uri, 'response_type': 'code',
        'scope': DELEGATED_SCOPE, 'response_mode': 'query', 'state': state,
    })


class OneDriveProvider(OAuthMixin, BaseProvider):
    code = 'onedrive'

    def __init__(self, config, session=None, token_callback=None):
        super().__init__(config, session, token_callback)
        self.tenant = (config.get('ms_tenant') or 'common').strip()
        self.drive_id = (config.get('ms_drive_id') or '').strip()

    def _token_endpoint(self):
        return f'{LOGIN}/{self.tenant}/oauth2/v2.0/token'

    def _token_payload(self):
        cfg = self.config
        if cfg.get('ms_auth') == 'app':
            return {'grant_type': 'client_credentials', 'client_id': cfg.get('client_id'),
                    'client_secret': cfg.get('client_secret'),
                    'scope': 'https://graph.microsoft.com/.default'}
        if not cfg.get('refresh_token'):
            return None
        payload = super()._token_payload()
        payload['scope'] = DELEGATED_SCOPE
        return payload

    def _api(self, method, url, expected=(200,), **kw):
        kw['headers'] = self._auth(kw.get('headers'))
        return self._request(method, url, expected=expected, **kw)

    def resolve_site_drive(self, site_url):
        """Return the default document library drive id of a SharePoint site URL."""
        split = urlsplit(site_url)
        site = self._api('GET', f'{GRAPH}/sites/{split.netloc}:{split.path.rstrip("/") or "/"}').json()
        drive = self._api('GET', f"{GRAPH}/sites/{site['id']}/drive").json()
        return drive['id']

    def _drive(self):
        if self.drive_id:
            return f'{GRAPH}/drives/{self.drive_id}'
        if self.config.get('ms_auth') == 'app':
            raise ProviderError('Application (app-only) access requires a Drive ID or a SharePoint site URL.',
                                retryable=False)
        return f'{GRAPH}/me/drive'

    def _item(self, key):
        return f"{self._drive()}/root:/{quote(self.join(key), safe='/-_.~')}:"

    def test(self):
        data = self._api('GET', self._drive(), params={'$select': 'id,name,driveType,quota'}).json()
        quota = data.get('quota') or {}
        free = quota.get('remaining')
        extra = f', {int(free) // (1024 ** 3)} GB free' if free else ''
        return f"Drive \"{data.get('name')}\" ({data.get('driveType')}) reachable{extra}."

    def put(self, key, fileobj, size):
        if size <= SIMPLE_LIMIT:
            resp = self._api('PUT', f'{self._item(key)}/content', expected=(200, 201), data=fileobj.read(),
                             headers={'Content-Type': 'application/octet-stream'})
            return resp.json()['id']
        session = self._api('POST', f'{self._item(key)}/createUploadSession', json={
            'item': {'@microsoft.graph.conflictBehavior': 'replace'}}).json()
        upload_url = session['uploadUrl']
        offset = 0
        while offset < size:
            chunk = fileobj.read(CHUNK)
            end = offset + len(chunk) - 1
            # the upload URL is pre-authenticated: no Authorization header
            resp = self._request('PUT', upload_url, expected=(200, 201, 202), data=chunk, headers={
                'Content-Length': str(len(chunk)), 'Content-Range': f'bytes {offset}-{end}/{size}'})
            offset = end + 1
            if resp.status_code in (200, 201):
                return resp.json()['id']
        raise ProviderError('Upload session ended without an item id.')

    def get(self, key, ref, out):
        resp = self._api('GET', f'{self._drive()}/items/{ref}/content', stream=True)
        self._stream_to(resp, out)

    def delete(self, key, ref):
        self._api('DELETE', f'{self._drive()}/items/{ref}', expected=(204, 404))

    def stat(self, key, ref):
        try:
            return int(self._api('GET', f'{self._drive()}/items/{ref}', params={'$select': 'size'}).json()['size'])
        except ProviderError as e:
            if e.status == 404:
                return None
            raise

    def listdir(self, prefix):
        url = f'{self._item(prefix)}/children' if prefix else f'{self._drive()}/root/children'
        res = []
        params = {'$select': 'id,name,size,createdDateTime,folder', '$top': '999'}
        while url:
            try:
                data = self._api('GET', url, params=params).json()
            except ProviderError as e:
                if e.status == 404:
                    return res
                raise
            params = None
            for it in data.get('value', []):
                if 'folder' in it:
                    continue
                created = it.get('createdDateTime')
                ts = datetime.datetime.fromisoformat(created.replace('Z', '+00:00')).timestamp() if created else None
                res.append(RemoteObject(self.join(prefix, it['name']), it['id'], int(it.get('size', 0)), ts))
            url = data.get('@odata.nextLink')
        return res
