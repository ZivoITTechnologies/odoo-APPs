# Part of ZivoIT Cloud Vault. See LICENSE file for full copyright and licensing details.
import os
import shutil
import tempfile

from odoo.addons.zivoit_cloud_vault.models.zcv_tools import ODOO_MAJOR, icp_set  # noqa: F401
from odoo.tests.common import TransactionCase


class ZcvCase(TransactionCase):
    """Base class: a 'local directory' storage standing in for a cloud."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.remote_dir = tempfile.mkdtemp(prefix='zcv-remote-')
        cls.mirror_dir = tempfile.mkdtemp(prefix='zcv-mirror-')
        cls.addClassCleanup(shutil.rmtree, cls.remote_dir, True)
        cls.addClassCleanup(shutil.rmtree, cls.mirror_dir, True)
        # tests need the file storage, whatever the database is configured with
        icp_set(cls.env, 'ir_attachment.location', 'file')
        cls.Att = cls.env['ir.attachment']
        cls.Blob = cls.env['zcv.blob']
        cls.Job = cls.env['zcv.job']
        cls.backend = cls.env['zcv.backend'].create({
            'name': 'Test storage', 'provider': 'local', 'local_path': cls.remote_dir, 'root_prefix': 'odoo/test',
        })
        # never touch storages the customer configured in this database
        cls.env['zcv.backend'].search([('id', '!=', cls.backend.id)]).write({'paused': True})
        icp_set(cls.env, 'zivoit_cloud_vault.default_backend_id', cls.backend.id)
        cls.partner = cls.env['res.partner'].create({'name': 'Cloud Customer'})
        cls.rule = cls.env['zcv.rule'].create({
            'name': 'Partners', 'backend_id': cls.backend.id,
            'model_id': cls.env['ir.model']._get('res.partner').id,
            'record_domain': f"[('id', '=', {cls.partner.id})]",
        })

    def make_attachment(self, data, name='doc.pdf', res=None, **vals):
        res = res or self.partner
        return self.Att.create({'name': name, 'raw': data, 'res_model': res._name, 'res_id': res.id, **vals})

    def run_queue(self):
        done = self.Job._process_queue(commit=False, time_budget=120)
        self.env.cr.postcommit.run()  # simulate the commit: release server copies
        self.env.invalidate_all()
        return done

    def offload(self, attachment):
        self.rule._plan()
        self.run_queue()
        blob = self.Blob._find(attachment.store_fname)
        self.assertTrue(blob, "the file should be registered in the cloud")
        return blob

    def remote_path(self, blob, base=None):
        return os.path.join(base or self.remote_dir, blob.remote_key)

    def clear_cache(self):
        shutil.rmtree(self.Blob._cache_dir(), ignore_errors=True)
