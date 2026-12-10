# Part of ZivoIT Cloud Vault. See LICENSE file for full copyright and licensing details.
"""Amazon S3 and every S3 compatible storage (MinIO, Wasabi, Backblaze B2,
Cloudflare R2, DigitalOcean Spaces, Scaleway, OVH, IDrive e2, ...)."""
import base64
import calendar
import hashlib
import time
import xml.etree.ElementTree as ET
from urllib.parse import quote

from .. import sigv4
from .base import BaseProvider, ProviderError, RemoteObject

NS = '{http://s3.amazonaws.com/doc/2006-03-01/}'
MULTIPART_THRESHOLD = 64 * 1024 * 1024
PART_SIZE = 16 * 1024 * 1024


def _find(el, tag):
    found = el.find(NS + tag)
    if found is None:
        found = el.find(tag)
    return found


def _findall(el, tag):
    return el.findall(NS + tag) or el.findall(tag)


class S3Provider(BaseProvider):
    code = 's3'
    can_presign = True

    def __init__(self, config, session=None, token_callback=None):
        super().__init__(config, session, token_callback)
        self.bucket = config.get('s3_bucket')
        self.region = config.get('s3_region') or 'us-east-1'
        self.access_key = config.get('s3_access_key')
        self.secret_key = config.get('s3_secret_key')
        endpoint = (config.get('s3_endpoint') or '').strip().rstrip('/')
        self.path_style = bool(config.get('s3_path_style')) or bool(endpoint)
        if not endpoint:
            endpoint = f'https://s3.{self.region}.amazonaws.com'
        self.endpoint = endpoint
        if not (self.bucket and self.access_key and self.secret_key):
            raise ProviderError('Bucket, access key and secret key are required.', retryable=False)

    def _url(self, key=''):
        path = quote(key, safe='/-_.~') if key else ''
        if self.path_style:
            return f'{self.endpoint}/{self.bucket}/{path}' if key else f'{self.endpoint}/{self.bucket}'
        scheme, host = self.endpoint.split('://', 1)
        return f'{scheme}://{self.bucket}.{host}/{path}'

    def _call(self, method, key='', params=None, headers=None, data=b'', expected=(200,), stream=False):
        params = list(params or [])
        payload_hash = hashlib.sha256(data).hexdigest() if isinstance(data, bytes) else sigv4.UNSIGNED
        url = self._url(key)
        signed = sigv4.sign_headers(method, url, params, headers or {}, payload_hash,
                                    self.access_key, self.secret_key, self.region)
        query = sigv4.canonical_query(params)
        full = f'{url}?{query}' if query else url
        return self._request(method, full, expected=expected, headers=signed,
                             data=data if data else None, stream=stream)

    def _put_headers(self):
        h = {}
        if self.config.get('s3_storage_class'):
            h['x-amz-storage-class'] = self.config['s3_storage_class']
        if self.config.get('s3_sse'):
            h['x-amz-server-side-encryption'] = 'AES256'
        return h

    # ------------------------------------------------------------------
    def test(self):
        self._call('GET', params=[('list-type', '2'), ('max-keys', '1')])
        return f'Bucket "{self.bucket}" reachable at {self.endpoint}.'

    def put(self, key, fileobj, size):
        if size > MULTIPART_THRESHOLD:
            return self._put_multipart(key, fileobj)
        data = fileobj.read()
        headers = self._put_headers()
        headers['Content-Type'] = 'application/octet-stream'
        headers['Content-MD5'] = base64.b64encode(hashlib.md5(data).digest()).decode()  # noqa: S324
        self._call('PUT', key, headers=headers, data=data)
        return key

    def _put_multipart(self, key, fileobj):
        resp = self._call('POST', key, params=[('uploads', '')], headers=self._put_headers())
        upload_id = _find(ET.fromstring(resp.content), 'UploadId').text
        parts = []
        try:
            number = 1
            while True:
                chunk = fileobj.read(PART_SIZE)
                if not chunk:
                    break
                r = self._call('PUT', key, params=[('partNumber', str(number)), ('uploadId', upload_id)], data=chunk)
                parts.append((number, r.headers.get('ETag')))
                number += 1
            body = '<CompleteMultipartUpload>' + ''.join(
                f'<Part><PartNumber>{n}</PartNumber><ETag>{e}</ETag></Part>' for n, e in parts
            ) + '</CompleteMultipartUpload>'
            r = self._call('POST', key, params=[('uploadId', upload_id)], data=body.encode())
            if b'<Error>' in r.content:
                raise ProviderError(f'Multipart completion failed: {r.text[:300]}')
        except Exception:
            try:
                self._call('DELETE', key, params=[('uploadId', upload_id)], expected=(204, 200, 404))
            except ProviderError:
                pass
            raise
        return key

    def get(self, key, ref, out):
        resp = self._call('GET', key, stream=True)
        self._stream_to(resp, out)

    def delete(self, key, ref):
        self._call('DELETE', key, expected=(200, 204, 404))

    def stat(self, key, ref):
        try:
            resp = self._call('HEAD', key, expected=(200,))
        except ProviderError as e:
            if e.status == 404:
                return None
            raise
        return int(resp.headers.get('Content-Length', 0))

    def listdir(self, prefix):
        res, token = [], None
        prefix = self.join(prefix) + '/' if prefix else ''
        while True:
            params = [('list-type', '2'), ('prefix', prefix)]
            if token:
                params.append(('continuation-token', token))
            root = ET.fromstring(self._call('GET', params=params).content)
            for c in _findall(root, 'Contents'):
                modified = _find(c, 'LastModified').text
                ts = calendar.timegm(time.strptime(modified[:19], '%Y-%m-%dT%H:%M:%S'))
                key = _find(c, 'Key').text
                res.append(RemoteObject(key, key, int(_find(c, 'Size').text), ts))
            truncated = _find(root, 'IsTruncated')
            if truncated is not None and truncated.text == 'true':
                token = _find(root, 'NextContinuationToken').text
            else:
                return res

    def presign(self, key, ref, expires=300, filename=None, mimetype=None):
        extra = []
        if filename:
            extra.append(('response-content-disposition',
                          "inline; filename*=UTF-8''" + quote(filename, safe='')))
        if mimetype:
            extra.append(('response-content-type', mimetype))
        return sigv4.presign_url('GET', self._url(key), self.access_key, self.secret_key,
                                 self.region, expires=expires, extra_params=extra)
