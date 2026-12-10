# Part of ZivoIT Cloud Vault. See LICENSE file for full copyright and licensing details.
import logging
import os
import tempfile
from datetime import timedelta

from dateutil.relativedelta import relativedelta

from odoo import _, api, fields, models
from odoo.exceptions import UserError
from .zcv_tools import hsize

_logger = logging.getLogger(__name__)


class ZcvBackupPolicy(models.Model):
    _name = 'zcv.backup.policy'
    _description = 'Cloud Vault Backup Schedule'
    _inherit = ['mail.thread']
    _order = 'name'

    name = fields.Char(required=True, tracking=True)
    active = fields.Boolean(default=True)
    backend_id = fields.Many2one('zcv.backend', 'Storage', required=True, ondelete='restrict', tracking=True)
    backup_format = fields.Selection([
        ('zip', 'ZIP (SQL dump + filestore, restorable from the database manager)'),
        ('dump', 'PostgreSQL custom dump (database only)'),
    ], default='zip', required=True)
    with_filestore = fields.Boolean(
        'Include filestore', default=True,
        help="Files already offloaded to the cloud are not in the filestore: they stay in the cloud and "
             "remain reachable from a restored database through the Cloud Vault registry.")
    folder = fields.Char('Backup folder', default='backups', required=True)
    interval_number = fields.Integer('Every', default=1, required=True)
    interval_type = fields.Selection([('hours', 'Hours'), ('days', 'Days'), ('weeks', 'Weeks')],
                                     default='days', required=True)
    next_run = fields.Datetime(default=fields.Datetime.now, required=True)
    keep_last = fields.Integer('Keep at least (backups)', default=7,
                               help="The N most recent backups are always kept.")
    keep_days = fields.Integer('Keep backups younger than (days)', default=30,
                               help="Older backups beyond the minimum count are deleted. 0 = keep forever.")
    file_ids = fields.One2many('zcv.backup.file', 'policy_id', 'Backups')
    file_count = fields.Integer(compute='_compute_last')
    last_date = fields.Datetime('Last backup', compute='_compute_last')
    last_size = fields.Char('Last size', compute='_compute_last')
    last_state = fields.Selection([('ok', 'Success'), ('failed', 'Failed')], readonly=True, tracking=True)
    last_error = fields.Text(readonly=True)

    _positive = models.Constraint('CHECK(interval_number > 0 AND keep_last >= 1 AND keep_days >= 0)',
                                  'Interval and retention values must be positive (keep at least one backup).')

    def _compute_last(self):
        for policy in self:
            last = policy.file_ids[:1]
            policy.file_count = len(policy.file_ids)
            policy.last_date = last.date
            policy.last_size = hsize(last.size) if last else ''

    def _delta(self):
        return relativedelta(**{self.interval_type: self.interval_number})

    # ------------------------------------------------------------------ run
    def _run_backup(self):
        self.ensure_one()
        from odoo.modules.db import dump  # noqa: PLC0415

        backend, db = self.backend_id, self.env.cr.dbname
        stamp = fields.Datetime.now().strftime('%Y-%m-%d_%H-%M-%S')
        ext = 'zip' if self.backup_format == 'zip' else 'dump'
        name = f'{db}_{stamp}.{ext}'
        tmp_dir = os.path.join(self.env['zcv.blob']._cache_dir(), 'backups')
        os.makedirs(tmp_dir, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=tmp_dir, suffix=f'.{ext}') as tmp:
            dump(db, tmp, backup_format=self.backup_format, with_filestore=self.with_filestore)
            tmp.flush()
            size = os.path.getsize(tmp.name)
            if not size:
                raise UserError(_("The database dump is empty (is pg_dump installed?)."))
            key, ref, encrypted, _stored = backend._put_path(backend._key(f'{self.folder}/{name}'), tmp.name)
        self.env['zcv.backup.file'].create({
            'policy_id': self.id, 'name': name, 'remote_key': key, 'remote_ref': ref,
            'encrypted': encrypted, 'size': size, 'date': fields.Datetime.now(),
        })
        self.write({'last_state': 'ok', 'last_error': False})
        removed = self._apply_retention()
        message = _("Backup %(name)s (%(size)s) stored on %(storage)s", name=name, size=hsize(size),
                    storage=backend.name)
        if removed:
            message += _(", %s old backup(s) removed", removed)
        self.message_post(body=message)
        return message

    def _apply_retention(self):
        self.ensure_one()
        files = self.file_ids.sorted('date', reverse=True)
        limit = fields.Datetime.now() - timedelta(days=self.keep_days) if self.keep_days else None
        expired = files[self.keep_last:].filtered(lambda f: limit and f.date < limit)
        for backup in expired:
            try:
                self.backend_id._get_provider().delete(backup.remote_key, backup.remote_ref)
            except Exception as e:  # noqa: BLE001
                _logger.warning("Cloud Vault: cannot delete old backup %s: %s", backup.name, e)
                continue
            backup.unlink()
        return len(expired)

    def _notify_failure(self, error):
        self.write({'last_state': 'failed', 'last_error': error})
        self.backend_id._alert(_("Backup %(name)s failed: %(error)s", name=self.name, error=error))

    def action_backup_now(self):
        jobs = self.env['zcv.job'].sudo().create([{
            'job_type': 'backup', 'backup_policy_id': p.id, 'backend_id': p.backend_id.id, 'priority': 1,
            'max_attempts': 3} for p in self])
        return {
            'type': 'ir.actions.client', 'tag': 'display_notification',
            'params': {'title': _("Backup queued"), 'type': 'info',
                       'message': _("%s backup job(s) queued; they run within a few minutes.", len(jobs)),
                       'next': {'type': 'ir.actions.client', 'tag': 'soft_reload'}},
        }

    @api.model
    def _cron_schedule(self):
        Job = self.env['zcv.job'].sudo()
        now = fields.Datetime.now()
        for policy in self.search([('next_run', '<=', now)]):
            if not Job.search_count([('backup_policy_id', '=', policy.id), ('state', 'in', ('pending', 'running'))]):
                Job.create({'job_type': 'backup', 'backup_policy_id': policy.id,
                            'backend_id': policy.backend_id.id, 'priority': 1, 'max_attempts': 3})
            next_run = policy.next_run
            while next_run <= now:
                next_run += policy._delta()
            policy.next_run = next_run


class ZcvBackupFile(models.Model):
    _name = 'zcv.backup.file'
    _description = 'Cloud Vault Backup'
    _order = 'date desc, id desc'

    policy_id = fields.Many2one('zcv.backup.policy', required=True, ondelete='cascade', index=True)
    backend_id = fields.Many2one(related='policy_id.backend_id')
    name = fields.Char(required=True)
    remote_key = fields.Char('Cloud path')
    remote_ref = fields.Char('Cloud ID')
    encrypted = fields.Boolean()
    size = fields.Integer('Size (bytes)')
    size_human = fields.Char('Size', compute='_compute_size_human')
    date = fields.Datetime(required=True)

    def _compute_size_human(self):
        for rec in self:
            rec.size_human = hsize(rec.size)

    def action_download(self):
        self.ensure_one()
        return {'type': 'ir.actions.act_url', 'url': f'/zcv/backup/{self.id}/download', 'target': 'self'}
