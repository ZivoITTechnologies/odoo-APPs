# Part of ZivoIT Cloud Vault. See LICENSE file for full copyright and licensing details.
"""In-memory emulations of the Google Drive, Microsoft Graph, Dropbox and Azure
Blob HTTP APIs, used to test the providers without network access. They enforce
the parts of each protocol the providers rely on (auth headers, chunk ranges,
pre-authenticated upload URLs, error codes)."""
import io
import itertools
import json
import re
from urllib.parse import parse_qs, unquote, urlsplit

_ids = itertools.count(1)


class FakeResponse:
    def __init__(self, status=200, body=b'', headers=None):
        self.status_code = status
        if isinstance(body, (dict, list)):
            body = json.dumps(body).encode()
        elif isinstance(body, str):
            body = body.encode()
        self.content = body
        self.headers = headers or {}

    @property
    def text(self):
        return self.content.decode(errors='replace')

    def json(self):
        return json.loads(self.content)

    def iter_content(self, size):
        buf = io.BytesIO(self.content)
        while chunk := buf.read(size):
            yield chunk


def _body(kw):
    data = kw.get('data')
    if data is None and kw.get('json') is not None:
        return json.dumps(kw['json']).encode()
    if hasattr(data, 'read'):
        return data.read()
    if isinstance(data, str):
        return data.encode()
    return data or b''


class FakeCloud:
    """Base: a session-compatible object dispatching to ``handle``."""

    def __init__(self):
        self.files = {}  # id/key -> bytes
        self.calls = []
        self.token_requests = 0
        self.auth = None
        self.verify = True

    def post(self, url, data=None, timeout=None, **kw):
        return self.request('POST', url, data=data, **kw)

    def request(self, method, url, **kw):
        split = urlsplit(url)
        params = {k: v[0] for k, v in parse_qs(split.query, keep_blank_values=True).items()}
        params.update({k: str(v) for k, v in (kw.get('params') or {}).items()})
        headers = kw.get('headers') or {}
        self.calls.append((method, split.netloc + split.path, params, headers))
        return self.handle(method, split, params, headers, kw)

    def require_bearer(self, headers):
        if headers.get('Authorization') != 'Bearer tok-1':
            return FakeResponse(401, {'error': 'unauthorized'})
        return None


class FakeGoogleDrive(FakeCloud):
    def __init__(self):
        super().__init__()
        self.items = {'root': {'id': 'root', 'name': 'My Drive', 'parents': [], 'folder': True}}
        self.sessions = {}

    def handle(self, method, split, params, headers, kw):
        path = split.path
        if split.netloc == 'oauth2.googleapis.com':
            self.token_requests += 1
            data = kw.get('data') or {}
            assert data.get('grant_type') in ('refresh_token', 'urn:ietf:params:oauth:grant-type:jwt-bearer')
            return FakeResponse(200, {'access_token': 'tok-1', 'expires_in': 3600})
        if split.netloc == 'upload.fake':
            sid = path.rsplit('/', 1)[1]
            sess = self.sessions[sid]
            chunk = _body(kw)
            if sess['size'] == 0:
                return self._finish(sess, b'')
            start, end, total = map(int, re.match(r'bytes (\d+)-(\d+)/(\d+)', headers['Content-Range']).groups())
            assert start == len(sess['data']) and end - start + 1 == len(chunk) and total == sess['size']
            sess['data'] += chunk
            if len(sess['data']) == total:
                return self._finish(sess, sess['data'])
            return FakeResponse(308, b'', {'Range': f'bytes=0-{end}'})
        if err := self.require_bearer(headers):
            return err
        assert params.get('supportsAllDrives') == 'true'
        if path == '/upload/drive/v3/files' and params.get('uploadType') == 'resumable':
            meta = kw['json']
            sid = str(next(_ids))
            self.sessions[sid] = {'meta': meta, 'size': int(headers['X-Upload-Content-Length']), 'data': b''}
            return FakeResponse(200, b'', {'Location': f'https://upload.fake/session/{sid}'})
        if path == '/drive/v3/files' and method == 'GET':
            q = params['q']
            parent = re.search(r"'([^']+)' in parents", q).group(1)
            name_m = re.search(r"name = '((?:[^'\\]|\\.)*)'", q)
            name = name_m.group(1).replace("\\'", "'").replace('\\\\', '\\') if name_m else None
            only_folders = 'application/vnd.google-apps.folder' in q
            res = [{'id': i['id'], 'name': i['name'], 'size': str(len(self.files.get(i['id'], b''))),
                    'mimeType': 'application/vnd.google-apps.folder' if i.get('folder') else 'application/octet-stream',
                    'createdTime': '2026-12-01T10:00:00.000Z'}
                   for i in self.items.values()
                   if parent in i['parents'] and (name is None or i['name'] == name)
                   and (not only_folders or i.get('folder')) and not i.get('trashed')]
            return FakeResponse(200, {'files': res})
        if path == '/drive/v3/files' and method == 'POST':
            meta = kw['json']
            fid = f'fold{next(_ids)}'
            self.items[fid] = {'id': fid, 'name': meta['name'], 'parents': meta['parents'], 'folder': True}
            return FakeResponse(200, {'id': fid})
        m = re.match(r'/drive/v3/files/([^/]+)$', path)
        if m:
            fid = m.group(1)
            item = self.items.get(fid)
            if not item or item.get('trashed'):
                return FakeResponse(404, {'error': 'notFound'})
            if method == 'DELETE':
                del self.items[fid]
                self.files.pop(fid, None)
                return FakeResponse(204)
            if params.get('alt') == 'media':
                return FakeResponse(200, self.files[fid])
            return FakeResponse(200, {'id': fid, 'name': item['name'], 'size': str(len(self.files.get(fid, b''))),
                                      'trashed': False})
        return FakeResponse(400, {'error': f'unexpected {method} {path}'})

    def _finish(self, sess, data):
        fid = f'file{next(_ids)}'
        self.items[fid] = {'id': fid, 'name': sess['meta']['name'], 'parents': sess['meta']['parents']}
        self.files[fid] = data
        return FakeResponse(200, {'id': fid})


class FakeGraph(FakeCloud):
    def __init__(self):
        super().__init__()
        self.by_path = {}
        self.sessions = {}

    def handle(self, method, split, params, headers, kw):
        path = unquote(split.path)
        if split.netloc == 'login.microsoftonline.com':
            self.token_requests += 1
            return FakeResponse(200, {'access_token': 'tok-1', 'expires_in': 3600, 'refresh_token': 'rotated'})
        if split.netloc == 'upload.fake':
            assert 'Authorization' not in headers, "Graph upload URLs must not receive the bearer token"
            sess = self.sessions[path.rsplit('/', 1)[1]]
            chunk = _body(kw)
            start, end, total = map(int, re.match(r'bytes (\d+)-(\d+)/(\d+)', headers['Content-Range']).groups())
            assert start == len(sess['data']) and end - start + 1 == len(chunk)
            if end + 1 < total:
                assert len(chunk) % 327680 == 0, "chunks must be multiples of 320 KiB"
            sess['data'] += chunk
            if len(sess['data']) == total:
                return FakeResponse(201, self._store(sess['path'], sess['data']))
            return FakeResponse(202, {'nextExpectedRanges': [f'{end + 1}-']})
        if err := self.require_bearer(headers):
            return err
        path = path.removeprefix('/v1.0')
        if path.startswith('/sites/') and path.endswith('/drive'):
            return FakeResponse(200, {'id': 'drive-from-site'})
        if path.startswith('/sites/'):
            return FakeResponse(200, {'id': 'site-1'})
        m = re.match(r'(/drives/[^/]+|/me/drive)(.*)$', path)
        rest = m.group(2)
        if rest == '':
            return FakeResponse(200, {'id': 'd1', 'name': 'Documents', 'driveType': 'business',
                                      'quota': {'remaining': 5 * 1024 ** 3}})
        m2 = re.match(r'/root:/(.+):/(content|createUploadSession|children)$', rest)
        if m2:
            item_path, op = m2.groups()
            if op == 'content':
                return FakeResponse(201, self._store(item_path, _body(kw)))
            if op == 'createUploadSession':
                sid = str(next(_ids))
                self.sessions[sid] = {'path': item_path, 'data': b''}
                return FakeResponse(200, {'uploadUrl': f'https://upload.fake/session/{sid}'})
            prefix = item_path.rstrip('/') + '/'
            value = [{'id': iid, 'name': p[len(prefix):], 'size': len(self.files[iid]),
                      'createdDateTime': '2026-12-01T10:00:00Z'}
                     for p, iid in self.by_path.items() if p.startswith(prefix) and '/' not in p[len(prefix):]]
            return FakeResponse(200, {'value': value})
        m3 = re.match(r'/items/([^/]+)(/content)?$', rest)
        if m3:
            iid = m3.group(1)
            if iid not in self.files:
                return FakeResponse(404, {'error': {'code': 'itemNotFound'}})
            if method == 'DELETE':
                del self.files[iid]
                self.by_path = {p: i for p, i in self.by_path.items() if i != iid}
                return FakeResponse(204)
            if m3.group(2):
                return FakeResponse(200, self.files[iid])
            return FakeResponse(200, {'id': iid, 'size': len(self.files[iid])})
        return FakeResponse(400, {'error': f'unexpected {method} {path}'})

    def _store(self, path, data):
        iid = self.by_path.get(path) or f'item{next(_ids)}'
        self.by_path[path] = iid
        self.files[iid] = data
        return {'id': iid, 'name': path.rsplit('/', 1)[-1], 'size': len(data)}


class FakeDropbox(FakeCloud):
    def __init__(self):
        super().__init__()
        self.sessions = {}

    def handle(self, method, split, params, headers, kw):
        path = split.path
        if path == '/oauth2/token':
            self.token_requests += 1
            return FakeResponse(200, {'access_token': 'tok-1', 'expires_in': 14400})
        if err := self.require_bearer(headers):
            return err
        arg = json.loads(headers['Dropbox-API-Arg']) if 'Dropbox-API-Arg' in headers else None
        if 'Dropbox-API-Arg' in headers:
            headers['Dropbox-API-Arg'].encode('ascii')  # must be ASCII
        body = _body(kw)
        rpc = json.loads(body) if body and headers.get('Content-Type') == 'application/json' else {}
        if path == '/2/users/get_current_account':
            return FakeResponse(200, {'email': 'it@zivoit.com'})
        if path == '/2/files/upload':
            assert len(body) <= 150 * 1024 * 1024
            return self._store(arg['commit'] if 'commit' in arg else arg, body)
        if path == '/2/files/upload_session/start':
            sid = str(next(_ids))
            self.sessions[sid] = body
            return FakeResponse(200, {'session_id': sid})
        if path == '/2/files/upload_session/append_v2':
            cur = arg['cursor']
            assert len(self.sessions[cur['session_id']]) == cur['offset'], "wrong offset"
            self.sessions[cur['session_id']] += body
            return FakeResponse(200, b'null')
        if path == '/2/files/upload_session/finish':
            cur = arg['cursor']
            assert len(self.sessions[cur['session_id']]) == cur['offset'], "wrong offset"
            return self._store(arg['commit'], self.sessions.pop(cur['session_id']) + body)
        if path == '/2/files/download':
            if arg['path'].lower() not in self.files:
                return FakeResponse(409, {'error_summary': 'path/not_found/'})
            return FakeResponse(200, self.files[arg['path'].lower()][1])
        if path == '/2/files/delete_v2':
            if self.files.pop(rpc['path'].lower(), None) is None:
                return FakeResponse(409, {'error_summary': 'path_lookup/not_found/..'})
            return FakeResponse(200, {'metadata': {}})
        if path == '/2/files/get_metadata':
            item = self.files.get(rpc['path'].lower())
            if not item:
                return FakeResponse(409, {'error_summary': 'path/not_found/'})
            return FakeResponse(200, {'.tag': 'file', 'size': len(item[1])})
        if path == '/2/files/list_folder':
            prefix = rpc['path'].lower().rstrip('/') + '/'
            entries = [{'.tag': 'file', 'path_display': disp, 'id': f'id:{disp}', 'size': len(data),
                        'server_modified': '2026-12-01T10:00:00Z'}
                       for key, (disp, data) in self.files.items() if key.startswith(prefix)]
            return FakeResponse(200, {'entries': entries, 'has_more': False, 'cursor': 'c'})
        return FakeResponse(400, {'error': f'unexpected {method} {path}'})

    def _store(self, commit, data):
        assert commit['mode'] == 'overwrite'
        self.files[commit['path'].lower()] = (commit['path'], data)
        return FakeResponse(200, {'id': f'id:{commit["path"]}', 'size': len(data)})


class FakeAzure(FakeCloud):
    SAS = 'sv=2022-11-02&sig=abc'

    def __init__(self):
        super().__init__()
        self.blocks = {}

    def handle(self, method, split, params, headers, kw):
        if params.get('sig') != 'abc':
            return FakeResponse(403, '<Error><Code>AuthenticationFailed</Code></Error>')
        assert headers.get('x-ms-version')
        key = unquote(split.path).split('/', 2)[2] if split.path.count('/') >= 2 else ''
        if params.get('comp') == 'list':
            prefix = params.get('prefix', '')
            blobs = ''.join(
                f'<Blob><Name>{k}</Name><Properties><Last-Modified>Mon, 01 Dec 2026 10:00:00 GMT</Last-Modified>'
                f'<Content-Length>{len(v)}</Content-Length></Properties></Blob>'
                for k, v in self.files.items() if k.startswith(prefix))
            return FakeResponse(200, f'<?xml version="1.0"?><EnumerationResults><Blobs>{blobs}</Blobs>'
                                     f'<NextMarker/></EnumerationResults>')
        if method == 'PUT' and params.get('comp') == 'block':
            self.blocks.setdefault(key, {})[params['blockid']] = _body(kw)
            return FakeResponse(201)
        if method == 'PUT' and params.get('comp') == 'blocklist':
            ids = re.findall(r'<Latest>(.*?)</Latest>', _body(kw).decode())
            blocks = self.blocks.pop(key)
            self.files[key] = b''.join(blocks[i] for i in ids)
            return FakeResponse(201)
        if method == 'PUT':
            assert headers.get('x-ms-blob-type') == 'BlockBlob'
            self.files[key] = _body(kw)
            return FakeResponse(201)
        if key not in self.files:
            return FakeResponse(404, '<Error><Code>BlobNotFound</Code></Error>')
        if method == 'GET':
            return FakeResponse(200, self.files[key])
        if method == 'HEAD':
            return FakeResponse(200, b'', {'Content-Length': str(len(self.files[key]))})
        if method == 'DELETE':
            del self.files[key]
            return FakeResponse(202)
        return FakeResponse(400, 'unexpected')
