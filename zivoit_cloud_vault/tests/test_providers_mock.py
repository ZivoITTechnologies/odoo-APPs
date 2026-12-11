# Part of ZivoIT Cloud Vault. See LICENSE file for full copyright and licensing details.
import base64
import io
import json
import os
from unittest.mock import patch

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from odoo.tests import BaseCase, tagged

from ..lib.providers import PROVIDERS, ProviderError
from ..lib.providers import azure as azure_lib
from ..lib.providers import dropbox as dropbox_lib
from ..lib.providers import gdrive as gdrive_lib
from ..lib.providers import onedrive as onedrive_lib
from . import fake_clouds
from .common import ZcvCase


def roundtrip(test, provider, key, size):
    data = os.urandom(size)
    ref = provider.put(key, io.BytesIO(data), size)
    test.assertEqual(provider.stat(key, ref), size)
    out = io.BytesIO()
    provider.get(key, ref, out)
    test.assertEqual(out.getvalue(), data)
    return ref


@tagged('post_install', '-at_install', 'zcv')
class TestProviders(BaseCase):

    def _check(self, provider, prefix, sizes):
        refs = {}
        for size in sizes:
            key = f'{prefix}/sub dir/f\u00efle {size}.bin'
            refs[key] = roundtrip(self, provider, key, size)
        listed = {o.key: o for o in provider.listdir(f'{prefix}/sub dir')}
        self.assertEqual(set(listed), set(refs))
        for key, ref in refs.items():
            provider.delete(key, ref)
            self.assertIsNone(provider.stat(key, ref))
            provider.delete(key, ref)  # deleting twice is harmless

    def test_google_drive_oauth(self):
        fake = fake_clouds.FakeGoogleDrive()
        saved = []
        cfg = {'client_id': 'id', 'client_secret': 's', 'refresh_token': 'r'}
        p = PROVIDERS['gdrive'](cfg, session=fake, token_callback=lambda *a: saved.append(a))
        self.assertIn('My Drive', p.test())
        self.assertEqual(saved[0][0], 'tok-1')
        with patch.object(gdrive_lib, 'CHUNK', 256 * 1024):
            self._check(p, 'odoo/db', [0, 10, 256 * 1024 * 3 + 5])
        self.assertEqual(fake.token_requests, 1, "the access token is cached")
        # folders are reused, not duplicated
        p2 = PROVIDERS['gdrive'](dict(cfg, access_token='tok-1', token_expiry=9e12), session=fake)
        roundtrip(self, p2, "odoo/db/sub dir/it's.txt", 3)
        folders = [i for i in fake.items.values() if i.get('folder') and i['name'] == 'sub dir']
        self.assertEqual(len(folders), 1)

    def test_google_service_account_jwt(self):
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                serialization.NoEncryption()).decode()
        info = {'client_email': 'svc@proj.iam.gserviceaccount.com', 'private_key': pem,
                'token_uri': 'https://oauth2.googleapis.com/token'}
        jwt = gdrive_lib.service_account_assertion(info, subject='admin@zivoit.com', now=1_800_000_000)
        header, claims, sig = jwt.split('.')
        pad = lambda s: base64.urlsafe_b64decode(s + '=' * (-len(s) % 4))  # noqa: E731
        decoded = json.loads(pad(claims))
        self.assertEqual(decoded['iss'], info['client_email'])
        self.assertEqual(decoded['sub'], 'admin@zivoit.com')
        self.assertEqual(decoded['exp'] - decoded['iat'], 3600)
        key.public_key().verify(pad(sig), f'{header}.{claims}'.encode(), padding.PKCS1v15(), hashes.SHA256())
        fake = fake_clouds.FakeGoogleDrive()
        p = PROVIDERS['gdrive']({'gdrive_auth': 'service_account', 'gdrive_service_json': json.dumps(info)},
                                session=fake)
        p.test()
        self.assertEqual(fake.token_requests, 1)
        with self.assertRaises(ProviderError):
            PROVIDERS['gdrive']({'gdrive_auth': 'service_account', 'gdrive_service_json': '{bad'},
                                session=fake).test()

    def test_onedrive(self):
        fake = fake_clouds.FakeGraph()
        saved = []
        p = PROVIDERS['onedrive']({'client_id': 'i', 'client_secret': 's', 'refresh_token': 'r',
                                   'ms_auth': 'delegated'}, session=fake,
                                  token_callback=lambda *a: saved.append(a))
        self.assertIn('Documents', p.test())
        self.assertEqual(saved[0][2], 'rotated', "rotated refresh tokens are persisted")
        with patch.object(onedrive_lib, 'SIMPLE_LIMIT', 1000), patch.object(onedrive_lib, 'CHUNK', 327680):
            self._check(p, 'odoo/db', [5, 999, 327680 * 2 + 77])
        # app-only access needs a drive: resolved from the SharePoint site URL
        app = PROVIDERS['onedrive']({'client_id': 'i', 'client_secret': 's', 'ms_auth': 'app', 'ms_tenant': 't'},
                                    session=fake)
        with self.assertRaises(ProviderError):
            app.test()
        self.assertEqual(app.resolve_site_drive('https://contoso.sharepoint.com/sites/Finance'), 'drive-from-site')

    def test_dropbox(self):
        fake = fake_clouds.FakeDropbox()
        p = PROVIDERS['dropbox']({'client_id': 'k', 'client_secret': 's', 'refresh_token': 'r'}, session=fake)
        self.assertIn('it@zivoit.com', p.test())
        with patch.object(dropbox_lib, 'SIMPLE_LIMIT', 100), patch.object(dropbox_lib, 'CHUNK', 64):
            self._check(p, 'Odoo/db', [0, 50, 64 * 3, 64 * 3 + 1])
        not_connected = PROVIDERS['dropbox']({'client_id': 'k'}, session=fake)
        with self.assertRaises(ProviderError) as ctx:
            not_connected.test()
        self.assertFalse(ctx.exception.retryable)

    def test_azure(self):
        fake = fake_clouds.FakeAzure()
        p = PROVIDERS['azure']({'azure_container_url': 'https://acct.blob.core.windows.net/odoo?' + fake.SAS},
                               session=fake)
        self.assertIn('reachable', p.test())
        with patch.object(azure_lib, 'BLOCK_THRESHOLD', 100), patch.object(azure_lib, 'BLOCK_SIZE', 40):
            self._check(p, 'odoo/db', [0, 99, 205])
        bad = PROVIDERS['azure']({'azure_container_url': 'https://acct.blob.core.windows.net/odoo',
                                  'azure_sas': 'sig=wrong'}, session=fake)
        with self.assertRaises(ProviderError):
            bad.test()

    def test_local_path_traversal(self):
        p = PROVIDERS['local']({'local_path': '/tmp/zcv-root-test'})
        self.assertEqual(p.join('../../etc/passwd'), 'etc/passwd')
        self.assertTrue(p._path('../../etc/passwd').startswith('/tmp/zcv-root-test/'))

    def test_retry_on_throttling(self):
        class Flaky(fake_clouds.FakeAzure):
            failures = 2

            def handle(self, method, split, params, headers, kw):
                if self.failures:
                    self.failures -= 1
                    return fake_clouds.FakeResponse(503, 'busy', {'Retry-After': '0'})
                return super().handle(method, split, params, headers, kw)

        fake = Flaky()
        p = PROVIDERS['azure']({'azure_container_url': 'https://a.blob.core.windows.net/c', 'azure_sas': fake.SAS},
                               session=fake)
        with patch('time.sleep'):
            p.test()
        self.assertEqual(len(fake.calls), 3)


@tagged('post_install', '-at_install', 'zcv')
class TestCloudBackendsEndToEnd(ZcvCase):
    """Complete offload / read / restore cycles through the emulated APIs."""

    def _cycle(self, backend, fake):
        self.rule.backend_id = backend
        data = os.urandom(4096)
        att = self.make_attachment(data, name='contract.pdf')
        with patch('odoo.addons.zivoit_cloud_vault.lib.providers.base.requests.Session', return_value=fake):
            blob = self.offload(att)
            self.assertFalse(os.path.isfile(self.Att._full_path(att.store_fname)))
            self.clear_cache()
            att.invalidate_recordset()
            self.assertEqual(bytes(att.raw), data)
            blob.action_verify()
            self.run_queue()
            self.assertEqual(blob.verify_state, 'ok')
            blob.action_restore_and_remove()
            self.run_queue()
        self.assertFalse(blob.exists())
        self.assertFalse(fake.files, "cloud copies removed")
        self.assertEqual(bytes(att.raw), data)

    def test_gdrive_cycle(self):
        backend = self.env['zcv.backend'].create({
            'name': 'Drive', 'provider': 'gdrive', 'oauth_client_id': 'i', 'oauth_client_secret': 's',
            'oauth_refresh_token': 'r', 'encrypt': True})
        self._cycle(backend, fake_clouds.FakeGoogleDrive())
        self.assertEqual(backend.sudo().oauth_access_token, 'tok-1', "token persisted on the storage")

    def test_onedrive_cycle(self):
        backend = self.env['zcv.backend'].create({
            'name': 'OneDrive', 'provider': 'onedrive', 'oauth_client_id': 'i', 'oauth_client_secret': 's',
            'oauth_refresh_token': 'r'})
        self._cycle(backend, fake_clouds.FakeGraph())
        self.assertEqual(backend.sudo().oauth_refresh_token, 'rotated')

    def test_dropbox_cycle(self):
        backend = self.env['zcv.backend'].create({
            'name': 'Dropbox', 'provider': 'dropbox', 'oauth_client_id': 'i', 'oauth_client_secret': 's',
            'oauth_refresh_token': 'r', 'root_prefix': 'Apps/Odoo'})
        self._cycle(backend, fake_clouds.FakeDropbox())

    def test_azure_cycle(self):
        fake = fake_clouds.FakeAzure()
        backend = self.env['zcv.backend'].create({
            'name': 'Azure', 'provider': 'azure', 'azure_container_url': 'https://a.blob.core.windows.net/c',
            'azure_sas': fake.SAS, 'encrypt': True})
        self._cycle(backend, fake)

    def test_oauth_state_and_urls(self):
        backend = self.env['zcv.backend'].create({
            'name': 'Drive', 'provider': 'gdrive', 'oauth_client_id': 'cid', 'oauth_client_secret': 's'})
        action = backend.action_oauth_connect()
        self.assertIn('accounts.google.com', action['url'])
        self.assertIn('access_type=offline', action['url'])
        state = backend._oauth_state()
        self.assertEqual(self.env['zcv.backend']._check_oauth_state(state), backend)
        self.assertFalse(self.env['zcv.backend']._check_oauth_state(state[:-2] + 'xx'))
        self.assertFalse(self.env['zcv.backend']._check_oauth_state('garbage'))
        backend.write({'provider': 'dropbox'})
        self.assertIn('token_access_type=offline', backend.action_oauth_connect()['url'])
        backend.write({'provider': 'onedrive', 'ms_tenant': 'contoso'})
        self.assertIn('/contoso/oauth2/v2.0/authorize', backend.action_oauth_connect()['url'])
