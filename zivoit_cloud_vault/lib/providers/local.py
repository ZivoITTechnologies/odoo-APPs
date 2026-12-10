# Part of ZivoIT Cloud Vault. See LICENSE file for full copyright and licensing details.
import os
import shutil
import uuid

from .base import BaseProvider, ProviderError, RemoteObject


class LocalProvider(BaseProvider):
    """A directory on the server: local disk, NFS/SMB mounted NAS, etc."""
    code = 'local'

    def _root(self):
        root = self.config.get('local_path')
        if not root:
            raise ProviderError('No directory configured.', retryable=False)
        return os.path.abspath(root)

    def _path(self, key):
        root = self._root()
        path = os.path.abspath(os.path.join(root, self.join(key)))
        if not (path == root or path.startswith(root + os.sep)):
            raise ProviderError('Invalid key (path traversal).', retryable=False)
        return path

    def test(self):
        root = self._root()
        os.makedirs(root, exist_ok=True)
        probe = os.path.join(root, f'.zcv-probe-{uuid.uuid4().hex}')
        try:
            with open(probe, 'wb') as f:
                f.write(b'ok')
            os.unlink(probe)
        except OSError as e:
            raise ProviderError(f'Directory not writable: {e}', retryable=False) from e
        usage = shutil.disk_usage(root)
        return f'Directory {root} is writable ({usage.free // (1024 ** 3)} GB free).'

    def put(self, key, fileobj, size):
        path = self._path(key)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = f'{path}.part-{uuid.uuid4().hex[:8]}'
        try:
            with open(tmp, 'wb') as out:
                shutil.copyfileobj(fileobj, out, 1024 * 1024)
                out.flush()
                os.fsync(out.fileno())
            os.replace(tmp, path)
        except OSError as e:
            if os.path.exists(tmp):
                os.unlink(tmp)
            raise ProviderError(f'Write failed: {e}') from e
        return key

    def get(self, key, ref, out):
        try:
            with open(self._path(key), 'rb') as f:
                shutil.copyfileobj(f, out, 1024 * 1024)
        except FileNotFoundError as e:
            raise ProviderError(f'Object {key} not found', retryable=False, status=404) from e

    def delete(self, key, ref):
        try:
            os.unlink(self._path(key))
        except FileNotFoundError:
            pass

    def stat(self, key, ref):
        try:
            return os.path.getsize(self._path(key))
        except OSError:
            return None

    def listdir(self, prefix):
        base = self._path(prefix) if prefix else self._root()
        res = []
        root = self._root()
        for dirpath, _dirs, files in os.walk(base):
            for name in files:
                full = os.path.join(dirpath, name)
                st = os.stat(full)
                rel = os.path.relpath(full, root).replace(os.sep, '/')
                res.append(RemoteObject(rel, rel, st.st_size, st.st_mtime))
        return res
