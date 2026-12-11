# Part of ZivoIT Cloud Vault. See LICENSE file for full copyright and licensing details.
import io
import os
import shutil
import tempfile
import zipfile
from datetime import timedelta

from odoo import fields
from odoo.addons.zivoit_cloud_vault.models.zcv_tools import ODOO_MAJOR, icp_set  # noqa: F401
from odoo.tests import HttpCase, tagged


@tagged('post_install', '-at_install', 'zcv')
class TestShareHttp(HttpCase):
    """Offloaded files served over HTTP: Odoo downloads and public share links."""

    def setUp(self):
        super().setUp()
        self.remote_dir = tempfile.mkdtemp(prefix='zcv-http-')
        self.addCleanup(shutil.rmtree, self.remote_dir, True)
        icp_set(self.env, 'ir_attachment.location', 'file')
        self.backend = self.env['zcv.backend'].create({'name': 'Disk', 'provider': 'local',
                                                       'local_path': self.remote_dir})
        self.env['zcv.backend'].search([('id', '!=', self.backend.id)]).write({'paused': True})
        icp_set(self.env, 'zivoit_cloud_vault.default_backend_id', self.backend.id)
        self.manager = self.env['res.users'].create({
            'name': 'Vault Manager', 'login': 'zcv_manager_test', 'password': 'zcv_manager_pwd_123',
            'group_ids': [fields.Command.set([self.env.ref('zivoit_cloud_vault.group_zcv_manager').id,
                                              self.env.ref('base.group_user').id])]})
        self.partner = self.env['res.partner'].create({'name': 'Share customer'})
        self.data1 = os.urandom(3000)
        self.data2 = b'second file content'
        Att = self.env['ir.attachment']
        self.att1 = Att.create({'name': 'quote.pdf', 'raw': self.data1, 'res_model': 'res.partner',
                                'res_id': self.partner.id, 'mimetype': 'application/pdf'})
        self.att2 = Att.create({'name': 'notes.txt', 'raw': self.data2, 'res_model': 'res.partner',
                                'res_id': self.partner.id})
        (self.att1 | self.att2).action_zcv_offload()
        self.env['zcv.job']._process_queue(commit=False)
        self.env.cr.postcommit.run()
        shutil.rmtree(self.env['zcv.blob']._cache_dir(), ignore_errors=True)
        self.env.invalidate_all()
        self.assertEqual(set((self.att1 | self.att2).mapped('zcv_location')), {'cloud'})

    def test_web_content_download(self):
        self.authenticate('zcv_manager_test', 'zcv_manager_pwd_123')
        res = self.url_open(f'/web/content/{self.att1.id}?download=true')
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.content, self.data1)
        self.assertIn('quote.pdf', res.headers.get('Content-Disposition', ''))
        # conditional request served from the etag (no transfer)
        res2 = self.url_open(f'/web/content/{self.att1.id}', headers={'If-None-Match': res.headers.get('ETag')})
        self.assertEqual(res2.status_code, 304)

    def test_share_link(self):
        share = self.env['zcv.share'].create({
            'name': 'Docs for client', 'attachment_ids': [fields.Command.set((self.att1 | self.att2).ids)],
            'password': 's3cret', 'max_downloads': 3, 'note': 'Hello!'})
        self.assertTrue(share.has_password)
        self.assertNotIn('s3cret', share.sudo().password_hash)
        page = self.url_open(f'/zcv/s/{share.token}')
        self.assertEqual(page.status_code, 200)
        self.assertIn('password', page.text)
        self.assertNotIn('quote.pdf', page.text, "files hidden before unlocking")
        self.assertEqual(self.url_open(f'/zcv/s/{share.token}/file/{self.att1.id}').status_code, 403)
        wrong = self.url_open(f'/zcv/s/{share.token}', data={'password': 'nope'})
        self.assertIn('Wrong password', wrong.text)
        ok = self.url_open(f'/zcv/s/{share.token}', data={'password': 's3cret'})
        self.assertIn('quote.pdf', ok.text)
        self.assertIn('Hello!', ok.text)
        res = self.url_open(f'/zcv/s/{share.token}/file/{self.att1.id}?download=1')
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.content, self.data1)
        zipped = self.url_open(f'/zcv/s/{share.token}/zip')
        self.assertEqual(zipped.status_code, 200)
        with zipfile.ZipFile(io.BytesIO(zipped.content)) as z:
            self.assertEqual(sorted(z.namelist()), ['notes.txt', 'quote.pdf'])
            self.assertEqual(z.read('notes.txt'), self.data2)
        # files not part of the share are refused
        other = self.env['ir.attachment'].create({'name': 'secret.txt', 'raw': b'x'})
        self.assertEqual(self.url_open(f'/zcv/s/{share.token}/file/{other.id}').status_code, 404)
        share.invalidate_recordset()
        self.assertEqual(share.download_count, 2)
        self.assertEqual(len(share.log_ids), 2)
        # download limit
        self.url_open(f'/zcv/s/{share.token}/file/{self.att2.id}')
        share.invalidate_recordset()
        self.assertEqual(share.state, 'exhausted')
        self.assertEqual(self.url_open(f'/zcv/s/{share.token}/file/{self.att2.id}').status_code, 403)
        # expiry and unknown tokens
        share.write({'max_downloads': 0, 'expiry_date': fields.Datetime.now() - timedelta(days=1)})
        self.assertEqual(share.state, 'expired')
        self.assertIn('expired', self.url_open(f'/zcv/s/{share.token}').text)
        self.assertEqual(self.url_open('/zcv/s/does-not-exist').status_code, 404)
        old_token = share.token
        share.action_regenerate_token()
        self.assertEqual(self.url_open(f'/zcv/s/{old_token}').status_code, 404)

    def test_password_bruteforce_throttled(self):
        share = self.env['zcv.share'].create({'attachment_ids': [fields.Command.set(self.att2.ids)],
                                              'password': 'right'})
        for _i in range(10):
            self.url_open(f'/zcv/s/{share.token}', data={'password': 'wrong'})
        res = self.url_open(f'/zcv/s/{share.token}', data={'password': 'right'})
        self.assertIn('Too many attempts', res.text)

    def test_share_access_rights(self):
        user = self.env['res.users'].create({
            'name': 'Employee', 'login': 'zcv_emp', 'password': 'zcv_emp_pwd_123',
            'group_ids': [fields.Command.set([self.env.ref('base.group_user').id])]})
        policy = self.env['zcv.backup.policy'].create({'name': 'Managers only', 'backend_id': self.backend.id})
        private = self.env['ir.attachment'].create({'name': 'secret.pdf', 'raw': b'private',
                                                    'res_model': 'zcv.backup.policy', 'res_id': policy.id})
        Share = self.env['zcv.share'].with_user(user)
        mine = Share.create({'attachment_ids': [fields.Command.set(self.att2.ids)]})
        self.assertEqual(mine.user_id, user)
        with self.assertRaises(Exception):
            Share.create({'attachment_ids': [fields.Command.set(private.ids)]})
        admin_share = self.env['zcv.share'].create({'attachment_ids': [fields.Command.set(self.att2.ids)]})
        self.assertNotIn(admin_share, Share.search([]), "users only see their own links")
