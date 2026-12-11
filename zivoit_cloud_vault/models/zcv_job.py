# Part of ZivoIT Cloud Vault. See LICENSE file for full copyright and licensing details.
import contextlib
import logging
import os
import time
import traceback
import uuid
from collections import Counter
from datetime import timedelta

from odoo import _, api, fields, models
from odoo.exceptions import UserError

from ..lib.providers import ProviderError
from .zcv_tools import ODOO_MAJOR, hsize, icp_bool, icp_int
from .zcv_blob import sha1_file

_logger = logging.getLogger(__name__)

JOB_TYPES = [
    ('offload', 'Send to cloud'),
    ('restore', 'Restore to server'),
    ('verify', 'Integrity check'),
    ('mirror', 'Mirror copy'),
    ('purge', 'Delete unused cloud file'),
    ('backup', 'Database backup'),
]


class PermanentError(Exception):
    """A job error that retrying will not fix."""


class ZcvJob(models.Model):
    _name = 'zcv.job'
    _description = 'Cloud Vault Job'
    _order = 'id desc'

    name = fields.Char(compute='_compute_name')
    job_type = fields.Selection(JOB_TYPES, required=True, index=True, readonly=True)
    state = fields.Selection([
        ('pending', 'Pending'),
        ('running', 'Running'),
        ('done', 'Done'),
        ('failed', 'Failed'),
        ('cancelled', 'Cancelled'),
    ], default='pending', required=True, index=True, readonly=True)
    priority = fields.Integer(default=10, help="Lower runs first.")
    fname = fields.Char('Filestore name', index=True, readonly=True)
    blob_id = fields.Many2one('zcv.blob', 'Cloud file', ondelete='cascade', index=True, readonly=True)
    attachment_id = fields.Many2one('ir.attachment', ondelete='set null', readonly=True)
    rule_id = fields.Many2one('zcv.rule', ondelete='set null', readonly=True)
    backend_id = fields.Many2one('zcv.backend', 'Storage', ondelete='cascade', index=True, readonly=True)
    target_backend_id = fields.Many2one('zcv.backend', 'Mirror storage', ondelete='cascade', readonly=True)
    backup_policy_id = fields.Many2one('zcv.backup.policy', ondelete='cascade', readonly=True)
    remove_remote = fields.Boolean(readonly=True)
    file_size = fields.Integer(readonly=True)
    size_human = fields.Char('Size', compute='_compute_size_human')
    attempts = fields.Integer(readonly=True)
    max_attempts = fields.Integer(default=6)
    next_try = fields.Datetime(default=fields.Datetime.now, index=True, readonly=True)
    date_started = fields.Datetime(readonly=True)
    date_done = fields.Datetime(readonly=True)
    duration = fields.Float('Duration (s)', readonly=True, aggregator='avg')
    result = fields.Char(readonly=True)
    error = fields.Text(readonly=True)

    def _compute_name(self):
        labels = dict(JOB_TYPES)
        for job in self:
            target = (job.attachment_id.name or job.blob_id.name or job.backup_policy_id.name
                      or job.fname or '')
            job.name = f"{labels.get(job.job_type, '')}: {target}" if target else labels.get(job.job_type, '')

    def _compute_size_human(self):
        for job in self:
            job.size_human = hsize(job.file_size) if job.file_size else ''

    # ------------------------------------------------------------------ queue
    @api.model
    def _next_job(self):
        """Lock the next due job (SKIP LOCKED: several workers can run in parallel)."""
        self.env.flush_all()
        self.env.cr.execute("""
            SELECT id FROM zcv_job
             WHERE state = 'pending' AND next_try <= %s
             ORDER BY priority, id
             LIMIT 1 FOR UPDATE SKIP LOCKED
        """, [fields.Datetime.now()])
        row = self.env.cr.fetchone()
        return self.browse(row[0]) if row else self.browse()

    @api.model
    def _process_queue(self, limit=None, time_budget=None, commit=True):
        """Run due jobs until the queue is empty, ``limit`` jobs ran or the time budget is
        spent. Commits after every job when ``commit`` (cron mode) so the work is resumable."""
        budget = time_budget or icp_int(self.env, 'zivoit_cloud_vault.time_budget', 240)
        deadline = time.monotonic() + budget
        done, failures = 0, Counter()
        while limit is None or done < limit:
            job = self._next_job()
            if not job:
                break
            if not job._execute(commit=commit):
                failures[job.backend_id] += 1
            done += 1
            if commit:
                remaining = self.search_count([('state', '=', 'pending')])
                left = self.env['ir.cron']._commit_progress(1, remaining=remaining)
                if left < 15:
                    break
            if time.monotonic() > deadline:
                break
        for backend, count in failures.items():
            if backend and count:
                backend._alert(_("%(count)s Cloud Vault job(s) failed permanently on %(name)s. "
                                 "Check Cloud Vault > Jobs.", count=count, name=backend.name))
        return done

    @api.model
    def _cron_process_queue(self):
        self._process_queue(commit=True)

    @api.model
    def _cron_cleanup(self):
        days = icp_int(self.env, 'zivoit_cloud_vault.job_retention_days', 30)
        limit = fields.Datetime.now() - timedelta(days=days)
        self.search([('state', 'in', ('done', 'cancelled')), ('date_done', '<', limit)]).unlink()
        # jobs stuck in "running" (worker killed): back to the queue
        stuck = self.search([('state', '=', 'running'), ('date_started', '<', fields.Datetime.now() - timedelta(hours=3))])
        stuck.write({'state': 'pending', 'next_try': fields.Datetime.now()})

    def _execute(self, commit=False):
        """Execute one job. Return True on success."""
        self.ensure_one()
        self.write({'state': 'running', 'date_started': fields.Datetime.now(), 'attempts': self.attempts + 1})
        if commit:
            self.env.cr.commit()
        start = time.monotonic()
        try:
            with self.env.cr.savepoint():
                message, after = getattr(self, f'_run_{self.job_type}')()
        except Exception as e:  # noqa: BLE001
            permanent = isinstance(e, (PermanentError, UserError)) or (
                isinstance(e, ProviderError) and not e.retryable)
            final = permanent or self.attempts >= self.max_attempts
            _logger.warning("Cloud Vault job %s (%s) failed%s: %s", self.id, self.job_type,
                            '' if final else ', will retry', e)
            self.write({
                'state': 'failed' if final else 'pending',
                'error': f'{e}\n\n{traceback.format_exc(limit=4)}' if not permanent else str(e),
                'duration': time.monotonic() - start,
                'next_try': fields.Datetime.now() + timedelta(minutes=min(2 ** self.attempts, 360)),
                'date_done': fields.Datetime.now() if final else False,
            })
            if final and self.job_type == 'backup' and self.backup_policy_id:
                self.backup_policy_id._notify_failure(str(e))
            return False
        for callback in after:
            callback()
        self.write({'state': 'done', 'result': (message or '')[:250], 'error': False,
                    'duration': time.monotonic() - start, 'date_done': fields.Datetime.now()})
        return True

    # ------------------------------------------------------------------ actions
    def action_retry(self):
        self.filtered(lambda j: j.state in ('failed', 'cancelled')).write(
            {'state': 'pending', 'next_try': fields.Datetime.now(), 'attempts': 0, 'error': False})

    def action_cancel(self):
        self.filtered(lambda j: j.state in ('pending', 'failed')).write(
            {'state': 'cancelled', 'date_done': fields.Datetime.now()})

    def action_run_now(self):
        for job in self.filtered(lambda j: j.state == 'pending'):
            job._execute(commit=False)
        return {'type': 'ir.actions.client', 'tag': 'soft_reload'}

    @api.model
    def action_process_queue_now(self):
        count = self._process_queue(limit=200, time_budget=60, commit=False)
        return {
            'type': 'ir.actions.client', 'tag': 'display_notification',
            'params': {'title': _("Cloud Vault"), 'type': 'success',
                       'message': _("%s job(s) processed.", count),
                       'next': {'type': 'ir.actions.client', 'tag': 'soft_reload'}},
        }

    # ------------------------------------------------------------------ runners
    def _attachments_using(self, fname):
        return self.env['ir.attachment'].sudo().with_context(active_test=False).search(
            [('store_fname', '=', fname), '|', ('res_field', '=', False), ('res_field', '!=', False)],
            order='id')

    def _run_offload(self):
        Att = self.env['ir.attachment'].sudo()
        Blob = self.env['zcv.blob'].sudo()
        rule, backend = self.rule_id, self.backend_id
        blob = Blob._find(self.fname)
        if blob:
            if blob.pinned or rule.keep_local or (blob.rule_id and blob.rule_id.keep_local):
                return _("Already replicated in the cloud"), []
            blob.local_state = 'cloud'
            return _("Already in the cloud: server copy released"), [blob._remove_local_after_commit]
        att = self._attachments_using(self.fname)[:1]
        if not att:
            return _("Skipped: no attachment uses this file anymore"), []
        path = Att._full_path(self.fname)
        if not os.path.isfile(path):
            raise PermanentError(_("The file is missing from the Odoo filestore: %s", self.fname))
        if sha1_file(path) != att.checksum:
            raise PermanentError(_("The server copy is corrupted (checksum mismatch): it was not uploaded."))
        if backend.paused or not backend.active:
            raise ProviderError(_("Storage %s is paused.", backend.name), retryable=True)
        rel = rule._render_key(att) if rule else f'{att.checksum[:2]}/{att.checksum}'
        if Blob.search_count([('backend_id', '=', backend.id),
                              ('rel_key', '=', rel)], limit=1):
            head, _sep, tail = rel.rpartition('/')
            rel = f'{head}/{att.checksum[:8]}_{tail}' if head else f'{att.checksum[:8]}_{tail}'
        key, ref, encrypted, remote_size = backend._put_path(backend._key(rel), path)
        keep_local = bool(rule.keep_local)
        blob = Blob.create({
            'fname': self.fname, 'checksum': att.checksum, 'name': att.name, 'mimetype': att.mimetype,
            'file_size': att.file_size, 'res_model': att.res_model, 'res_id': att.res_id,
            'backend_id': backend.id, 'rule_id': rule.id, 'rel_key': rel, 'remote_key': key,
            'remote_ref': ref, 'remote_size': remote_size, 'encrypted': encrypted, 'local_state': 'both' if keep_local else 'cloud',
            'upload_date': fields.Datetime.now(), 'verify_state': 'ok', 'verify_date': fields.Datetime.now(),
        })
        if backend.mirror_backend_id:
            blob._enqueue('mirror', target_backend_id=backend.mirror_backend_id.id, priority=12)
        message = _("Uploaded %(size)s to %(storage)s: %(key)s", size=hsize(att.file_size),
                    storage=backend.name, key=key)
        return message, ([] if keep_local else [blob._remove_local_after_commit])

    def _local_or_download(self, blob):
        """Context manager-like helper: return (path, temporary?)."""
        local = self.env['ir.attachment']._full_path(blob.fname)
        if os.path.isfile(local) and sha1_file(local) == blob.checksum:
            return local, False
        cache_dir = blob._cache_dir()
        os.makedirs(cache_dir, exist_ok=True)
        tmp = os.path.join(cache_dir, f'job-{uuid.uuid4().hex}')
        blob._download_verified(tmp)
        return tmp, True

    def _run_restore(self):
        blob = self.blob_id
        if not blob:
            return _("Nothing to restore"), []
        Att = self.env['ir.attachment'].sudo()
        path = Att._full_path(blob.fname)
        if not os.path.isfile(path):
            src, temporary = self._local_or_download(blob)
            try:
                with open(src, 'rb') as f:
                    if ODOO_MAJOR >= 20:
                        Att._file_write(blob.fname, f)  # (fname, file object)
                    else:
                        Att._file_write(f.read(), blob.checksum)  # (bytes, checksum)
            finally:
                if temporary:
                    with contextlib.suppress(FileNotFoundError):
                        os.unlink(src)
        if sha1_file(path) != blob.checksum:
            raise PermanentError(_("Restored file does not match its checksum."))
        if self.remove_remote:
            name = blob.name
            blob._delete_remote(force=True)
            blob.unlink()
            return _("%s restored to the server and removed from the cloud", name), []
        blob.write({'local_state': 'both', 'pinned': True, 'download_count': 0})
        return _("Restored to the server (cloud copy kept)"), []

    def _run_verify(self):
        blob = self.blob_id
        if not blob:
            return _("Nothing to verify"), []
        deep = icp_bool(self.env, 'zivoit_cloud_vault.verify_deep')
        provider = blob.backend_id._get_provider()
        remote_size = provider.stat(blob.remote_key, blob.remote_ref)
        expected = blob.remote_size or None
        now = fields.Datetime.now()
        if remote_size is None:
            healed = self._heal(blob)
            blob.write({'verify_state': 'ok' if healed else 'missing', 'verify_date': now})
            if not healed:
                blob.backend_id._alert(_("File %(name)s is missing on %(storage)s and no healthy copy exists.",
                                         name=blob.name or blob.fname, storage=blob.backend_id.name))
            return (_("Missing in the cloud: re-uploaded") if healed else _("Missing in the cloud")), []
        if expected is not None and remote_size != expected:
            blob.write({'verify_state': 'mismatch', 'verify_date': now})
            raise PermanentError(_("Size mismatch: %(remote)s bytes in the cloud, %(expected)s expected.",
                                   remote=remote_size, expected=expected))
        if deep:
            src, temporary = self._local_or_download(blob)
            if temporary:
                os.unlink(src)
        blob.write({'verify_state': 'ok', 'verify_date': now})
        return (_("Content verified (SHA-1)") if deep else _("Present, size OK")), []

    def _heal(self, blob):
        """Re-create a missing primary object from the server copy or a mirror."""
        try:
            src, temporary = self._local_or_download(blob)
        except UserError:
            return False
        try:
            backend = blob.backend_id
            key, ref, encrypted, size = backend._put_path(backend._key(blob.rel_key or blob.checksum), src)
            blob.write({'remote_key': key, 'remote_ref': ref, 'encrypted': encrypted, 'remote_size': size})
            return True
        finally:
            if temporary:
                os.unlink(src)

    def _run_mirror(self):
        blob, target = self.blob_id, self.target_backend_id
        if not (blob and target):
            return _("Nothing to mirror"), []
        if target.paused or not target.active:
            raise ProviderError(_("Storage %s is paused.", target.name), retryable=True)
        src, temporary = self._local_or_download(blob)
        try:
            key, ref, encrypted, _size = target._put_path(target._key(blob.rel_key or blob.checksum), src)
        finally:
            if temporary:
                os.unlink(src)
        Replica = self.env['zcv.blob.replica'].sudo()
        replica = Replica.search([('blob_id', '=', blob.id), ('backend_id', '=', target.id)])
        vals = {'remote_key': key, 'remote_ref': ref, 'encrypted': encrypted, 'state': 'ok',
                'date': fields.Datetime.now()}
        if replica:
            replica.write(vals)
        else:
            Replica.create({'blob_id': blob.id, 'backend_id': target.id, **vals})
        return _("Mirrored to %(storage)s: %(key)s", storage=target.name, key=key), []

    def _run_purge(self):
        blob = self.blob_id
        if not blob:
            return _("Already purged"), []
        self.env['ir.attachment'].flush_model(['store_fname'])
        self.env.cr.execute("SELECT 1 FROM ir_attachment WHERE store_fname = %s LIMIT 1", [blob.fname])
        if self.env.cr.fetchone():
            return _("Kept: the file is used again"), []
        name = blob.name
        blob._delete_remote()
        blob.unlink()
        return _("%s removed from the cloud", name), []

    def _run_backup(self):
        return self.backup_policy_id._run_backup(), []
