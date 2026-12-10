# Part of ZivoIT Cloud Vault. See LICENSE file for full copyright and licensing details.
import contextlib
import hashlib
import logging
import os
import tempfile
import time
import uuid

from odoo import _, api, fields, models
from odoo.modules import module as odoo_module
from odoo.exceptions import UserError
from odoo.tools import config

from ..lib import crypto
from ..lib.providers import ProviderError
from .zcv_tools import hsize

_logger = logging.getLogger(__name__)
ENCRYPTED_SUFFIX = '.zcv'


class IntegrityError(Exception):
    pass


def sha1_file(path):
    sha = hashlib.sha1()
    with open(path, 'rb') as f:
        while chunk := f.read(1024 * 1024):
            sha.update(chunk)
    return sha.hexdigest()


class ZcvBackendTransfer(models.Model):
    """Upload / download primitives shared by offload, mirror and backups."""
    _inherit = 'zcv.backend'

    def _put_path(self, key, path):
        """Upload the local file ``path`` to ``key`` (encrypting it when enabled).

        :return: (remote key, remote ref, encrypted, stored size)
        """
        self.ensure_one()
        provider = self._get_provider()
        encrypted = bool(self.encrypt)
        if encrypted:
            key = key + ENCRYPTED_SUFFIX
            with tempfile.TemporaryFile() as tmp, open(path, 'rb') as src:
                size = crypto.encrypt_stream(self.sudo().encryption_key, src, tmp)
                tmp.seek(0)
                ref = provider.put(key, tmp, size)
        else:
            size = os.path.getsize(path)
            with open(path, 'rb') as src:
                ref = provider.put(key, src, size)
        remote_size = provider.stat(key, ref)
        if remote_size is not None and remote_size != size:
            raise ProviderError(f'Size mismatch after upload of {key}: {remote_size} != {size}')
        return key, ref, encrypted, size

    def _get_into(self, key, ref, encrypted, out):
        """Download ``key`` into the writable binary file ``out`` (decrypting when needed)."""
        self.ensure_one()
        provider = self._get_provider()
        if not encrypted:
            provider.get(key, ref, out)
            return
        with tempfile.TemporaryFile() as tmp:
            provider.get(key, ref, tmp)
            tmp.seek(0)
            crypto.decrypt_stream(self.sudo().encryption_key, tmp, out)


class ZcvBlob(models.Model):
    _name = 'zcv.blob'
    _description = 'Cloud Vault File'
    _order = 'id desc'
    _rec_name = 'name'

    fname = fields.Char('Filestore name', required=True, index=True, readonly=True)
    checksum = fields.Char('SHA-1', required=True, readonly=True)
    name = fields.Char('File name', readonly=True)
    mimetype = fields.Char(readonly=True)
    file_size = fields.Integer('Size (bytes)', readonly=True)
    size_human = fields.Char('Size', compute='_compute_size_human')
    res_model = fields.Char('Model', index=True, readonly=True)
    res_id = fields.Many2oneReference('Record ID', model_field='res_model', readonly=True)
    backend_id = fields.Many2one('zcv.backend', 'Storage', required=True, ondelete='restrict', index=True,
                                 readonly=True)
    rule_id = fields.Many2one('zcv.rule', ondelete='set null', readonly=True)
    rel_key = fields.Char('Relative path', readonly=True, index=True)
    remote_key = fields.Char('Cloud path', readonly=True)
    remote_size = fields.Integer('Size in the cloud (bytes)', readonly=True,
                                 help="Size of the stored object (slightly larger than the file when encrypted).")
    remote_ref = fields.Char('Cloud ID', readonly=True)
    encrypted = fields.Boolean(readonly=True)
    local_state = fields.Selection([
        ('both', 'Cloud + server'),
        ('cloud', 'Cloud only'),
    ], 'Location', default='both', required=True, readonly=True, index=True)
    pinned = fields.Boolean('Pinned on server', readonly=True,
                            help="Pinned files are kept in the Odoo filestore and never offloaded again.")
    upload_date = fields.Datetime(readonly=True)
    verify_state = fields.Selection(string='Integrity', selection=[
        ('unverified', 'Not verified'),
        ('ok', 'Verified'),
        ('missing', 'Missing in cloud'),
        ('mismatch', 'Size mismatch'),
    ], default='unverified', readonly=True, index=True)
    verify_date = fields.Datetime('Last verification', readonly=True)
    download_count = fields.Integer('Cloud reads', default=0, readonly=True)
    last_download = fields.Datetime('Last cloud read', readonly=True)
    replica_ids = fields.One2many('zcv.blob.replica', 'blob_id', 'Mirror copies', readonly=True)
    replica_count = fields.Integer(compute='_compute_replica_count')
    attachment_count = fields.Integer('Attachments', compute='_compute_attachment_count')
    local_present = fields.Boolean('On server', compute='_compute_local_present')

    _fname_uniq = models.Constraint('UNIQUE(fname)', 'A file can only be registered once.')

    # ------------------------------------------------------------------ computes
    def _compute_size_human(self):
        for blob in self:
            blob.size_human = hsize(blob.file_size)

    def _compute_replica_count(self):
        for blob in self:
            blob.replica_count = len(blob.replica_ids)

    def _compute_attachment_count(self):
        data = dict(self.env['ir.attachment'].sudo().with_context(active_test=False)._read_group(
            [('store_fname', 'in', self.mapped('fname')), '|', ('res_field', '=', False), ('res_field', '!=', False)],
            ['store_fname'], ['__count']))
        for blob in self:
            blob.attachment_count = data.get(blob.fname, 0)

    def _compute_local_present(self):
        Att = self.env['ir.attachment']
        for blob in self:
            blob.local_present = os.path.isfile(Att._full_path(blob.fname))

    # ------------------------------------------------------------------ lookup
    @api.model
    def _find(self, fname):
        if not fname:
            return self.browse()
        return self.sudo().search([('fname', '=', fname)], limit=1)

    def _attachments(self):
        self.ensure_one()
        return self.env['ir.attachment'].sudo().with_context(active_test=False).search(
            [('store_fname', '=', self.fname), '|', ('res_field', '=', False), ('res_field', '!=', False)])

    # ------------------------------------------------------------------ cache
    @api.model
    def _cache_dir(self):
        return os.path.join(config['data_dir'], 'zcv_cache', self.env.cr.dbname)

    def _cache_path(self):
        self.ensure_one()
        safe = self.fname.replace('..', '').strip('/\\')
        return os.path.join(self._cache_dir(), safe)

    def _download_verified(self, out_path):
        """Download the file into ``out_path`` from the storage or, on failure, from a
        mirror. The SHA-1 is verified: a corrupted or tampered file is never served."""
        self.ensure_one()
        sources = [(self.backend_id, self.remote_key, self.remote_ref, self.encrypted)]
        sources += [(r.backend_id, r.remote_key, r.remote_ref, r.encrypted)
                    for r in self.replica_ids.filtered(lambda r: r.state == 'ok')]
        errors = []
        for backend, key, ref, encrypted in sources:
            tmp = f'{out_path}.dl-{uuid.uuid4().hex[:8]}'
            try:
                with open(tmp, 'wb') as out:
                    backend.sudo()._get_into(key, ref, encrypted, out)
                if sha1_file(tmp) != self.checksum:
                    raise IntegrityError(_("checksum mismatch"))
                os.replace(tmp, out_path)
                return backend
            except Exception as e:  # noqa: BLE001 - try the next source
                errors.append(f'{backend.name}: {e}')
                _logger.warning("Cloud Vault: cannot read %s from %s: %s", self.fname, backend.name, e)
            finally:
                with contextlib.suppress(FileNotFoundError):
                    os.unlink(tmp)
        raise UserError(_("The file %(name)s cannot be read from the cloud.\n%(errors)s",
                          name=self.name or self.fname, errors='\n'.join(errors)))

    def _ensure_cached(self):
        """Return the path of a verified local copy (filestore or read cache)."""
        self.ensure_one()
        local = self.env['ir.attachment']._full_path(self.fname)
        if os.path.isfile(local):
            return local
        path = self._cache_path()
        if os.path.isfile(path):
            with contextlib.suppress(OSError):
                os.utime(path)
            return path
        os.makedirs(os.path.dirname(path), exist_ok=True)
        self._download_verified(path)
        self._register_download()
        return path

    def _register_download(self):
        """Count cloud reads in an independent transaction (never blocks the request)."""
        self.ensure_one()
        query = "UPDATE zcv_blob SET download_count = coalesce(download_count, 0) + 1, last_download = now() at time zone 'UTC' WHERE id = %s"
        try:
            if odoo_module.current_test:
                if not self.env.cr.readonly:
                    with self.env.cr.savepoint():
                        self.env.cr.execute(query, [self.id])
                return
            with self.env.registry.cursor() as cr:
                cr.execute("SET LOCAL lock_timeout = '2s'")
                cr.execute(query, [self.id])
        except Exception:  # noqa: BLE001 - statistics only
            _logger.debug("Cloud Vault: cannot update read statistics", exc_info=True)
        finally:
            self.invalidate_recordset(['download_count', 'last_download'])

    @api.model
    def _cache_size_limit(self):
        return self.env['ir.config_parameter'].sudo().get_int('zivoit_cloud_vault.cache_max_mb', 1024) * 1024 * 1024

    @api.model
    def _cron_trim_cache(self):
        """Evict least recently used files from the read cache above the size limit."""
        root = self._cache_dir()
        if not os.path.isdir(root):
            return 0
        files = []
        for dirpath, _dirs, names in os.walk(root):
            for name in names:
                path = os.path.join(dirpath, name)
                with contextlib.suppress(OSError):
                    st = os.stat(path)
                    if '.dl-' in name and st.st_mtime < time.time() - 3600:
                        os.unlink(path)  # stale partial download
                        continue
                    files.append((st.st_atime if st.st_atime > st.st_mtime else st.st_mtime, st.st_size, path))
        total, limit, removed = sum(f[1] for f in files), self._cache_size_limit(), 0
        for _ts, size, path in sorted(files):
            if total <= limit:
                break
            with contextlib.suppress(OSError):
                os.unlink(path)
                total -= size
                removed += 1
        return removed

    # ------------------------------------------------------------------ remote
    def _remove_local_after_commit(self):
        """Delete the filestore copies once the transaction that registered the
        cloud copies is committed (never before: a rollback would lose data)."""
        Att = self.env['ir.attachment']
        paths = [Att._full_path(b.fname) for b in self]

        def unlink():
            for path in paths:
                with contextlib.suppress(FileNotFoundError):
                    os.unlink(path)
        self.env.cr.postcommit.add(unlink)

    def _delete_remote(self, force=False):
        for blob in self:
            for backend, key, ref in [(blob.backend_id, blob.remote_key, blob.remote_ref)] + [
                    (r.backend_id, r.remote_key, r.remote_ref) for r in blob.replica_ids]:
                if force or backend.delete_remote:
                    backend._get_provider().delete(key, ref)

    # ------------------------------------------------------------------ actions
    def _enqueue(self, job_type, **extra):
        Job = self.env['zcv.job'].sudo()
        open_jobs = Job.search([('blob_id', 'in', self.ids), ('job_type', '=', job_type),
                                ('state', 'in', ('pending', 'running'))])
        todo = self - open_jobs.blob_id
        Job.create([{'job_type': job_type, 'blob_id': b.id, 'fname': b.fname, 'backend_id': b.backend_id.id,
                     'file_size': b.file_size, **extra} for b in todo])
        return len(todo)

    def action_restore(self):
        """Download back into the Odoo filestore and keep the cloud copy (pinned)."""
        count = self._enqueue('restore')
        return self._notify(_("%s file(s) queued for restore.", count))

    def action_restore_and_remove(self):
        """Download back into Odoo and delete the cloud copies."""
        count = self._enqueue('restore', remove_remote=True)
        return self._notify(_("%s file(s) queued for restore and cloud removal.", count))

    def action_verify(self):
        count = self._enqueue('verify')
        return self._notify(_("%s file(s) queued for verification.", count))

    def action_offload_now(self):
        """Remove the server copy of files that are safely stored in the cloud."""
        blobs = self.filtered(lambda b: b.verify_state != 'missing')
        blobs.write({'local_state': 'cloud', 'pinned': False})
        blobs._remove_local_after_commit()
        return self._notify(_("%s file(s) will be removed from the server.", len(blobs)))

    def action_unpin(self):
        self.write({'pinned': False})

    def action_view_attachments(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window', 'name': _("Attachments"), 'res_model': 'ir.attachment',
            'view_mode': 'list,form', 'domain': [('id', 'in', self._attachments().ids)],
        }

    def action_open_record(self):
        self.ensure_one()
        if not (self.res_model and self.res_id and self.res_model in self.env):
            raise UserError(_("This file is not linked to a document."))
        return {'type': 'ir.actions.act_window', 'res_model': self.res_model, 'res_id': self.res_id,
                'view_mode': 'form'}

    def _notify(self, message):
        return {
            'type': 'ir.actions.client', 'tag': 'display_notification',
            'params': {'title': _("Cloud Vault"), 'message': message, 'type': 'info',
                       'next': {'type': 'ir.actions.client', 'tag': 'soft_reload'}},
        }

    # ------------------------------------------------------------------ cron
    @api.model
    def _sync_local_state(self, limit=20000):
        """Detect cloud-only files that were written again on the server (same content
        uploaded anew): mark them 'both' so the tiering rules release the copy again.
        Done here rather than in ir.attachment._file_write to keep core writes query-free."""
        Att = self.env['ir.attachment']
        blobs = self.search([('local_state', '=', 'cloud')], order='id', limit=limit)
        back = blobs.filtered(lambda b: os.path.isfile(Att._full_path(b.fname)))
        back.write({'local_state': 'both'})
        return len(back)

    @api.model
    def _cron_schedule_maintenance(self):
        """Queue integrity audits and garbage collection of unused cloud files."""
        ICP = self.env['ir.config_parameter'].sudo()
        self._sync_local_state()
        # 1. orphans: no attachment references the file anymore (grace period: 1 day)
        self.env.flush_all()
        self.env.cr.execute("""
            SELECT b.id FROM zcv_blob b
             WHERE b.write_date < (now() at time zone 'UTC') - interval '1 day'
               AND NOT EXISTS (SELECT 1 FROM ir_attachment a WHERE a.store_fname = b.fname)
               AND NOT EXISTS (SELECT 1 FROM zcv_job j WHERE j.blob_id = b.id AND j.job_type = 'purge'
                               AND j.state IN ('pending', 'running'))
             LIMIT 5000
        """)
        orphans = self.browse([r[0] for r in self.env.cr.fetchall()])
        orphans._enqueue('purge')
        # 2. integrity audit of a sample of the oldest verified files
        days = ICP.get_int('zivoit_cloud_vault.verify_interval_days', 30)
        if days > 0:
            batch = ICP.get_int('zivoit_cloud_vault.verify_batch', 200)
            due = self.search(['|', ('verify_date', '=', False),
                               ('verify_date', '<', fields.Datetime.subtract(fields.Datetime.now(), days=days))],
                              order='verify_date asc nulls first, id', limit=batch)
            due._enqueue('verify', priority=20)
        # 3. hot files: automatically pinned back on the server
        hot = ICP.get_int('zivoit_cloud_vault.hot_read_threshold', 0)
        if hot > 0:
            hot_blobs = self.search([('local_state', '=', 'cloud'), ('download_count', '>=', hot)], limit=200)
            hot_blobs._enqueue('restore', priority=15)


class ZcvBlobReplica(models.Model):
    _name = 'zcv.blob.replica'
    _description = 'Cloud Vault Mirror Copy'

    blob_id = fields.Many2one('zcv.blob', required=True, ondelete='cascade', index=True)
    backend_id = fields.Many2one('zcv.backend', 'Storage', required=True, ondelete='restrict')
    remote_key = fields.Char('Cloud path')
    remote_ref = fields.Char('Cloud ID')
    encrypted = fields.Boolean()
    state = fields.Selection([('ok', 'In sync'), ('failed', 'Failed')], default='ok')
    date = fields.Datetime(default=fields.Datetime.now)

    _blob_backend_uniq = models.Constraint('UNIQUE(blob_id, backend_id)', 'One copy per storage.')
