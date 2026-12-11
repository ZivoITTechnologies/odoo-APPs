# Part of ZivoIT Cloud Vault. See LICENSE file for full copyright and licensing details.
import base64
import os
from datetime import timedelta
from unittest.mock import MagicMock, patch

from odoo import fields
from odoo.fields import Domain
from odoo.addons.zivoit_cloud_vault.models.zcv_tools import ODOO_MAJOR, icp_set  # noqa: F401
from odoo.tests import tagged

from ..lib import crypto
from .common import ZcvCase


@tagged('post_install', '-at_install', 'zcv')
class TestOffload(ZcvCase):

    def test_01_offload_is_transparent(self):
        data = os.urandom(5000)
        att = self.make_attachment(data)
        local = self.Att._full_path(att.store_fname)
        self.assertTrue(os.path.isfile(local))
        self.assertEqual(att.zcv_location, 'local')

        blob = self.offload(att)
        self.assertFalse(os.path.isfile(local), "server copy must be released after commit")
        self.assertTrue(os.path.isfile(self.remote_path(blob)))
        self.assertEqual(blob.local_state, 'cloud')
        self.assertEqual(blob.verify_state, 'ok')
        self.assertEqual(blob.remote_size, len(data))
        self.assertTrue(blob.remote_key.startswith('odoo/test/res.partner/'))
        self.assertTrue(blob.remote_key.endswith('_doc.pdf'))

        # Odoo still sees a normal binary attachment
        self.clear_cache()
        att.invalidate_recordset()
        self.assertEqual(att.type, 'binary')
        self.assertEqual(att.file_size, len(data))
        if ODOO_MAJOR >= 20:
            self.assertEqual(att.raw.size, len(data), "size is known without downloading")
        self.assertEqual(bytes(att.raw), data)
        self.assertEqual(base64.b64decode(base64.b64encode(bytes(att.raw))), data)
        self.assertEqual(att.zcv_location, 'cloud')
        self.assertEqual(att.zcv_backend_id, self.backend)
        self.assertEqual(blob.download_count, 1, "one cloud read, then served from the cache")
        att.invalidate_recordset()
        self.assertEqual(bytes(att.raw), data)
        blob.invalidate_recordset()
        self.assertEqual(blob.download_count, 1)

        # searchable location
        self.assertIn(att, self.Att.search([('zcv_location', '=', 'cloud')]))
        self.assertNotIn(att, self.Att.search([('zcv_location', '=', 'local')]))
        self.assertIn(att, self.Att.search([('zcv_location', 'in', ('cloud', 'both'))]))

        # copying and reading through a binary field keep working
        copy = att.copy()
        self.assertEqual(bytes(copy.raw), data)

    def test_02_http_stream_proxy_and_presign(self):
        data = b'%PDF-1.4 cloud invoice'
        att = self.make_attachment(data, mimetype='application/pdf')
        self.offload(att)
        stream = att._to_http_stream()
        self.assertEqual(stream.type, 'path')
        self.assertEqual(stream.read(), data)
        self.assertEqual(stream.etag, att.checksum)

        # direct delivery from an S3 compatible storage: redirect to a signed link
        s3 = self.env['zcv.backend'].create({
            'name': 'S3', 'provider': 's3', 's3_bucket': 'bucket', 's3_access_key': 'AK',
            's3_secret_key': 'SK', 's3_endpoint': 'https://s3.example.com', 'delivery_mode': 'redirect'})
        blob = self.Blob._find(att.store_fname)
        blob.sudo().write({'backend_id': s3.id})
        fake_request = MagicMock()
        fake_request.httprequest.environ = {}
        stream_module = 'odoo.http.stream' if ODOO_MAJOR >= 20 else 'odoo.http'
        with patch('odoo.addons.zivoit_cloud_vault.models.ir_attachment.request', new=fake_request), \
                patch(f'{stream_module}.request', new=fake_request):
            stream = att._to_http_stream()
        self.assertEqual(stream.type, 'url')
        self.assertTrue(stream.url.startswith('https://s3.example.com/bucket/odoo/test/'))
        self.assertIn('X-Amz-Signature=', stream.url)
        self.assertEqual(stream.max_age, 0, "signed links must never be cached as permanent redirects")
        # images are always proxied (Odoo resizes them)
        att.mimetype = 'image/png'
        with patch.object(type(blob), '_ensure_cached', return_value=self.Att._full_path('nope')):
            with self.assertRaises(FileNotFoundError):
                att._to_http_stream()

    def test_03_encryption(self):
        self.backend.encrypt = True
        self.assertTrue(self.backend.encryption_key)
        data = b'Confidential payroll ' * 200
        att = self.make_attachment(data, name='payroll.xlsx')
        blob = self.offload(att)
        self.assertTrue(blob.encrypted)
        self.assertTrue(blob.remote_key.endswith('.zcv'))
        with open(self.remote_path(blob), 'rb') as f:
            stored = f.read()
        self.assertTrue(stored.startswith(crypto.MAGIC))
        self.assertNotIn(b'Confidential', stored)
        self.assertEqual(blob.remote_size, len(stored))
        self.clear_cache()
        att.invalidate_recordset()
        self.assertEqual(bytes(att.raw), data)
        # the key cannot be replaced while encrypted files exist
        with self.assertRaises(Exception):
            self.backend.action_generate_key()

    def test_04_mirror_and_failover(self):
        mirror = self.env['zcv.backend'].create({
            'name': 'Mirror', 'provider': 'local', 'local_path': self.mirror_dir, 'root_prefix': 'dr', 'encrypt': True})
        self.backend.mirror_backend_id = mirror
        data = os.urandom(3000)
        att = self.make_attachment(data)
        blob = self.offload(att)
        self.assertEqual(len(blob.replica_ids), 1)
        replica = blob.replica_ids
        self.assertEqual(replica.backend_id, mirror)
        self.assertTrue(replica.encrypted)
        self.assertTrue(os.path.isfile(os.path.join(self.mirror_dir, replica.remote_key)))
        # primary loses the object: reads fail over to the mirror transparently
        os.unlink(self.remote_path(blob))
        self.clear_cache()
        att.invalidate_recordset()
        self.assertEqual(bytes(att.raw), data)
        # verification heals the primary from the mirror
        blob._enqueue('verify')
        self.run_queue()
        self.assertEqual(blob.verify_state, 'ok')
        self.assertTrue(os.path.isfile(self.remote_path(blob)))
        # mirror loops are refused
        with self.assertRaises(Exception):
            mirror.mirror_backend_id = self.backend

    def test_05_restore_and_remove(self):
        data = os.urandom(2048)
        att = self.make_attachment(data)
        blob = self.offload(att)
        local = self.Att._full_path(att.store_fname)
        blob.action_restore()
        self.run_queue()
        self.assertTrue(os.path.isfile(local))
        self.assertEqual(blob.local_state, 'both')
        self.assertTrue(blob.pinned)
        self.assertEqual(att.zcv_location, 'both')
        # pinned files are not offloaded again
        self.assertFalse(self.rule._plan())
        # restore and delete from the cloud
        remote = self.remote_path(blob)
        blob.action_unpin()
        blob.action_offload_now()
        self.env.cr.postcommit.run()
        self.assertFalse(os.path.isfile(local))
        blob.action_restore_and_remove()
        self.run_queue()
        self.assertFalse(blob.exists())
        self.assertFalse(os.path.isfile(remote))
        self.assertTrue(os.path.isfile(local))
        self.assertEqual(bytes(att.raw), data)

    def test_06_dedup_and_rewrite(self):
        data = os.urandom(1500)
        a1 = self.make_attachment(data, name='a.bin')
        a2 = self.make_attachment(data, name='b.bin')
        self.assertEqual(a1.store_fname, a2.store_fname)
        self.assertEqual(self.rule._plan(), 1, "one job per file, not per attachment")
        self.run_queue()
        blob = self.Blob._find(a1.store_fname)
        self.assertEqual(blob.attachment_count, 2)
        self.clear_cache()
        a2.invalidate_recordset()
        self.assertEqual(bytes(a2.raw), data)
        # the same content uploaded again: the server has a copy again, the planner releases it
        self.make_attachment(data, name='c.bin')
        self.assertEqual(self.Blob._sync_local_state(), 1)
        self.assertEqual(blob.local_state, 'both')
        self.assertTrue(os.path.isfile(self.Att._full_path(a1.store_fname)))
        self.assertEqual(self.rule._plan(), 1)
        self.run_queue()
        self.assertEqual(blob.local_state, 'cloud')
        self.assertFalse(os.path.isfile(self.Att._full_path(a1.store_fname)))

    def test_07_rule_filters(self):
        other = self.env['res.partner'].create({'name': 'Other'})
        pdf = self.make_attachment(b'%PDF-1.4 a', name='a.pdf', mimetype='application/pdf')
        png = self.make_attachment(b'\x89PNG\r\n\x1a\n fake', name='b.png', mimetype='image/png')
        not_matching = self.make_attachment(b'other record', res=other)
        field_file = self.Att.create({'name': 'image_1920', 'raw': b'field data', 'res_model': 'res.partner',
                                      'res_id': self.partner.id, 'res_field': 'image_1920'})
        domain = self.rule._candidate_domain()
        found = self.Att.search(domain)
        self.assertIn(pdf, found)
        self.assertIn(png, found)
        self.assertNotIn(not_matching, found, "record filter")
        self.assertNotIn(field_file, self.Att.search(domain & Domain('res_field', '!=', False)),
                         "binary field files are excluded by default")
        self.rule.mimetype_exclude = 'image/*'
        self.assertNotIn(png, self.Att.search(self.rule._candidate_domain()))
        self.rule.write({'mimetype_exclude': False, 'mimetype_include': 'image/*'})
        found = self.Att.search(self.rule._candidate_domain())
        self.assertIn(png, found)
        self.assertNotIn(pdf, found)
        self.rule.write({'mimetype_include': False, 'min_age_days': 30})
        self.assertNotIn(pdf, self.Att.search(self.rule._candidate_domain()))
        self.env.cr.execute("UPDATE ir_attachment SET create_date = %s WHERE id = %s",
                            [fields.Datetime.now() - timedelta(days=40), pdf.id])
        self.env.invalidate_all()
        self.assertIn(pdf, self.Att.search(self.rule._candidate_domain()))
        self.rule.write({'min_age_days': 0, 'min_size_kb': 1})
        self.assertNotIn(pdf, self.Att.search(self.rule._candidate_domain()))
        self.rule.write({'min_size_kb': 0, 'include_field_files': True})
        self.assertIn(field_file, self.Att.search(self.rule._candidate_domain() & Domain('res_field', '!=', False)))
        self.assertGreaterEqual(self.rule.candidate_count, 1)

    def test_08_path_template_and_collisions(self):
        with self.assertRaises(Exception):
            self.rule.path_template = '{model}/{unknown}/{filename}'
        with self.assertRaises(Exception):
            self.rule.path_template = '{model}/{year}'
        self.rule.path_template = '{model_name}/{record_name}/{filename}'
        a1 = self.make_attachment(b'first content', name='report: Q1/2026?.pdf')
        a2 = self.make_attachment(b'second content', name='report: Q1/2026?.pdf')
        self.rule._plan()
        self.run_queue()
        b1, b2 = self.Blob._find(a1.store_fname), self.Blob._find(a2.store_fname)
        self.assertNotEqual(b1.remote_key, b2.remote_key, "different files never overwrite each other")
        self.assertIn('Contact/Cloud Customer/', b1.remote_key)
        for blob in (b1, b2):
            self.assertNotIn('?', blob.remote_key)
            self.assertNotIn(':', blob.remote_key)
        self.clear_cache()
        a1.invalidate_recordset()
        a2.invalidate_recordset()
        self.assertEqual(bytes(a1.raw), b'first content')
        self.assertEqual(bytes(a2.raw), b'second content')

    def test_09_corruption_and_retry(self):
        att = self.make_attachment(b'will be corrupted')
        path = self.Att._full_path(att.store_fname)
        os.chmod(path, 0o644)
        with open(path, 'wb') as f:
            f.write(b'tampered!')
        self.rule._plan()
        self.run_queue()
        job = self.Job.search([('fname', '=', att.store_fname)])
        self.assertEqual(job.state, 'failed')
        self.assertIn('corrupted', job.error)
        self.assertFalse(self.Blob._find(att.store_fname))
        self.assertTrue(os.path.isfile(path), "never delete a file that was not uploaded")
        # temporary error: the job is retried later with backoff
        att2 = self.make_attachment(b'storage is down')
        self.backend.paused = True
        self.env['zcv.job'].create({'job_type': 'offload', 'fname': att2.store_fname, 'attachment_id': att2.id,
                                    'rule_id': self.rule.id, 'backend_id': self.backend.id})
        self.run_queue()
        job2 = self.Job.search([('fname', '=', att2.store_fname)])
        self.assertEqual(job2.state, 'pending')
        self.assertEqual(job2.attempts, 1)
        self.assertGreater(job2.next_try, fields.Datetime.now())
        self.assertTrue(os.path.isfile(self.Att._full_path(att2.store_fname)))
        job2.action_cancel()
        self.assertEqual(job2.state, 'cancelled')
        job2.action_retry()
        self.assertEqual(job2.state, 'pending')

    def test_10_verify_purge_and_hot_files(self):
        data = os.urandom(700)
        att = self.make_attachment(data)
        blob = self.offload(att)
        # missing object without any other copy: reported, never "healed" with wrong data
        os.unlink(self.remote_path(blob))
        blob.action_verify()
        with patch.object(type(self.backend), '_alert') as alert:
            self.run_queue()
            self.assertTrue(alert.called)
        self.assertEqual(blob.verify_state, 'missing')
        # keep-local replica: verification re-uploads from the server copy
        att2 = self.make_attachment(os.urandom(800))
        self.rule.keep_local = True
        blob2 = self.offload(att2)
        self.assertEqual(blob2.local_state, 'both')
        self.assertTrue(os.path.isfile(self.Att._full_path(att2.store_fname)))
        os.unlink(self.remote_path(blob2))
        blob2.action_verify()
        self.run_queue()
        self.assertEqual(blob2.verify_state, 'ok')
        self.assertTrue(os.path.isfile(self.remote_path(blob2)))
        # purge: the attachment is deleted, after the grace period the cloud object goes too
        remote2 = self.remote_path(blob2)
        att2.unlink()
        self.env.flush_all()
        self.env.cr.execute("UPDATE zcv_blob SET write_date = now() - interval '2 days' WHERE id = %s", [blob2.id])
        self.Blob._cron_schedule_maintenance()
        self.run_queue()
        self.assertFalse(blob2.exists())
        self.assertFalse(os.path.isfile(remote2))
        # hot files come back on the server automatically
        icp_set(self.env, 'zivoit_cloud_vault.hot_read_threshold', 3)
        att3 = self.make_attachment(os.urandom(900))
        self.rule.keep_local = False
        blob3 = self.offload(att3)
        blob3.sudo().download_count = 5
        self.Blob._cron_schedule_maintenance()
        self.run_queue()
        self.assertTrue(blob3.pinned)
        self.assertTrue(os.path.isfile(self.Att._full_path(att3.store_fname)))

    def test_11_attachment_actions_and_cache(self):
        atts = self.make_attachment(os.urandom(100), name='x1') | self.make_attachment(os.urandom(120), name='x2')
        icp_set(self.env, 'zivoit_cloud_vault.default_backend_id', self.backend.id)
        atts.action_zcv_offload()
        self.run_queue()
        self.assertEqual(set(atts.mapped('zcv_location')), {'cloud'})
        self.clear_cache()
        for att in atts:
            att.invalidate_recordset()
            self.assertTrue(bytes(att.raw))
        icp_set(self.env, 'zivoit_cloud_vault.cache_max_mb', 0)
        self.assertEqual(self.Blob._cron_trim_cache(), 2)
        atts.action_zcv_restore()
        self.run_queue()
        self.assertEqual(set(atts.mapped('zcv_location')), {'both'})
        # stats & overview
        self.assertEqual(self.backend.blob_count, 2)
        self.assertEqual(self.rule.blob_count, 2)
        action = self.backend.action_test_connection()
        self.assertEqual(action['params']['type'], 'success')
        self.assertEqual(self.backend.state, 'ok')

    def test_12_users_cannot_move_files(self):
        user = self.env['res.users'].create({
            'name': 'Basic', 'login': 'zcv_basic', 'group_ids': [(6, 0, [self.env.ref('base.group_user').id])]})
        att = self.make_attachment(b'user file', res=self.env['res.partner'].create({'name': 'mine'}))
        with self.assertRaises(Exception):
            att.with_user(user).action_zcv_offload()
        # but they can read offloaded files transparently
        self.rule.record_domain = '[]'
        self.rule._plan()
        self.run_queue()
        self.clear_cache()
        att.invalidate_recordset()
        self.assertEqual(bytes(att.with_user(user).raw), b'user file')
        self.assertEqual(att.with_user(user).zcv_location, 'cloud')
