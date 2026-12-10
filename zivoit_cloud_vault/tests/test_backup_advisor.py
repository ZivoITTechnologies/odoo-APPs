# Part of ZivoIT Cloud Vault. See LICENSE file for full copyright and licensing details.
import os
from datetime import timedelta
from unittest.mock import patch

from odoo import fields
from odoo.tools.misc import find_pg_tool
from odoo.tests import tagged

from ..models import zcv_advisor
from .common import ZcvCase


@tagged('post_install', '-at_install', 'zcv')
class TestBackup(ZcvCase):

    def setUp(self):
        super().setUp()
        try:
            find_pg_tool('pg_dump')
        except Exception:  # noqa: BLE001
            self.skipTest("pg_dump is not available on this server")

    def test_backup_and_retention(self):
        policy = self.env['zcv.backup.policy'].create({
            'name': 'Nightly', 'backend_id': self.backend.id, 'backup_format': 'dump',
            'keep_last': 2, 'keep_days': 5})
        policy.action_backup_now()
        self.run_queue()
        self.assertEqual(policy.last_state, 'ok')
        self.assertEqual(len(policy.file_ids), 1)
        backup = policy.file_ids
        path = os.path.join(self.remote_dir, backup.remote_key)
        self.assertTrue(os.path.isfile(path))
        self.assertGreater(backup.size, 1000)
        with open(path, 'rb') as f:
            self.assertEqual(f.read(5), b'PGDMP', "a real PostgreSQL custom dump")
        # retention: 2 most recent kept, older than 5 days removed
        old_files = []
        for days in (10, 20):
            key = f'odoo/test/backups/old-{days}.dump'
            full = os.path.join(self.remote_dir, key)
            os.makedirs(os.path.dirname(full), exist_ok=True)
            with open(full, 'wb') as f:
                f.write(b'old')
            old_files.append(full)
            self.env['zcv.backup.file'].create({
                'policy_id': policy.id, 'name': f'old-{days}', 'remote_key': key, 'remote_ref': key,
                'size': 3, 'date': fields.Datetime.now() - timedelta(days=days)})
        self.assertEqual(policy._apply_retention(), 1)
        self.assertEqual(len(policy.file_ids), 2)
        self.assertTrue(os.path.isfile(old_files[0]))
        self.assertFalse(os.path.isfile(old_files[1]))

    def test_schedule_and_failure(self):
        policy = self.env['zcv.backup.policy'].create({
            'name': 'Hourly', 'backend_id': self.backend.id, 'interval_type': 'hours', 'interval_number': 6,
            'next_run': fields.Datetime.now() - timedelta(hours=13)})
        self.env['zcv.backup.policy']._cron_schedule()
        jobs = self.Job.search([('backup_policy_id', '=', policy.id)])
        self.assertEqual(len(jobs), 1)
        self.assertGreater(policy.next_run, fields.Datetime.now())
        self.env['zcv.backup.policy']._cron_schedule()
        self.assertEqual(len(self.Job.search([('backup_policy_id', '=', policy.id)])), 1, "no duplicate job")
        # a backup that fails permanently alerts the administrators
        blocker = os.path.join(self.remote_dir, 'not-a-directory')
        with open(blocker, 'w') as f:
            f.write('x')
        self.backend.local_path = os.path.join(blocker, 'sub')  # a file cannot contain folders
        jobs.max_attempts = 1
        with patch.object(type(self.backend), '_alert') as alert:
            self.run_queue()
        self.assertEqual(jobs.state, 'failed')
        self.assertEqual(policy.last_state, 'failed')
        self.assertTrue(alert.called)


@tagged('post_install', '-at_install', 'zcv')
class TestAdvisor(ZcvCase):

    def test_overview_and_recommendations(self):
        self.make_attachment(os.urandom(3 * 1024 * 1024), name='big.bin')
        att = self.make_attachment(os.urandom(2 * 1024 * 1024), name='video.mp4', mimetype='video/mp4')
        tracked = self.env['ir.model']._get('res.partner')
        self.env.flush_all()
        self.env.cr.execute("UPDATE ir_attachment SET create_date = now() - interval '200 days' WHERE id = %s",
                            [att.id])
        # only rank the test documents: other apps of this database may hold bigger files
        with patch.object(zcv_advisor, 'MIN_SAVING', 1), \
                patch.object(zcv_advisor, 'EXCLUDED_MODELS',
                             tuple(self.env['ir.model'].search([('id', '!=', tracked.id)]).mapped('model'))):
            action = self.env['zcv.advisor'].action_open()
        advisor = self.env['zcv.advisor'].browse(action['res_id'])
        self.assertGreater(advisor.server_files, 0)
        lines = advisor.line_ids.filtered(lambda l: l.res_model == 'res.partner')
        self.assertTrue(lines)
        self.assertTrue(any(l.mimetypes == 'video/*,audio/*' for l in lines))
        self.assertTrue(any(l.min_age_days == zcv_advisor.AGE_DAYS for l in lines))
        res = lines[0].action_create_rule()
        rule = self.env['zcv.rule'].browse(res['res_id'])
        self.assertEqual(rule.model_name, 'res.partner')
        self.assertEqual(rule.backend_id, self.backend)
        # after offloading, the overview reports the freed volume
        self.offload(self.make_attachment(os.urandom(5000), name='x.bin'))
        advisor2 = self.env['zcv.advisor'].browse(self.env['zcv.advisor'].action_open()['res_id'])
        self.assertGreaterEqual(advisor2.cloud_files, 1)
        self.assertGreater(advisor2.offload_ratio, 0)
