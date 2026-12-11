# Part of ZivoIT Cloud Vault. See LICENSE file for full copyright and licensing details.
import logging
import os

from odoo import _, fields, models
from odoo.exceptions import UserError
from odoo.fields import Domain
from odoo.http import request
from odoo.tools import SQL

from .zcv_tools import ODOO_MAJOR, Stream, column_domain, icp_int

try:  # Odoo 20: lazy binary values
    from odoo.tools.binary import BinaryValue
    from odoo.tools.mimetypes import guess_file_mimetype
except ImportError:  # Odoo 19: attachments are read as bytes
    BinaryValue = object
    guess_file_mimetype = None

_logger = logging.getLogger(__name__)


class CloudBinaryFile(BinaryValue):
    """Lazy value of an attachment whose bytes live in the cloud.

    Size, checksum and mimetype are known without any network access; the
    content is fetched (and verified) only when somebody really reads it.
    """
    __slots__ = ('__blob', '__content', '__mimetype', '__path', 'filename')

    def __init__(self, attachment, blob):
        self.__blob = blob
        self.__path = None
        self.__content = None
        self.__mimetype = attachment.mimetype
        self.filename = attachment.name

    def _path(self):
        if self.__path is None:
            self.__path = self.__blob._ensure_cached()
        return self.__path

    def open(self):
        if self.__content is not None:
            return super().open()
        return open(self._path(), 'rb')

    @property
    def content(self):
        if self.__content is None:
            with self.open() as f:
                self.__content = f.read()
        return self.__content

    @property
    def mimetype(self):
        if self.__mimetype is None:
            self.__mimetype = guess_file_mimetype(self._path())
        return self.__mimetype

    @property
    def size(self):
        return self.__blob.file_size

    @property
    def checksum(self):
        return self.__blob.checksum

    def __bool__(self):
        return bool(self.__blob.file_size)

    def __repr__(self):
        return f'CloudBinaryFile({self.__blob.fname!r})'


class IrAttachment(models.Model):
    _inherit = 'ir.attachment'

    zcv_blob_id = fields.Many2one('zcv.blob', 'Cloud file', compute='_compute_zcv', compute_sudo=True)
    zcv_location = fields.Selection([
        ('local', 'Server'),
        ('both', 'Server + Cloud'),
        ('cloud', 'Cloud'),
    ], 'Storage location', compute='_compute_zcv', compute_sudo=True, search='_search_zcv_location')
    zcv_backend_id = fields.Many2one('zcv.backend', 'Cloud storage', compute='_compute_zcv', compute_sudo=True)

    # ------------------------------------------------------------------ computes
    def _compute_zcv(self):
        fnames = [f for f in self.mapped('store_fname') if f]
        blobs = {b.fname: b for b in self.env['zcv.blob'].sudo().search([('fname', 'in', fnames)])} if fnames else {}
        for att in self:
            blob = blobs.get(att.store_fname) if att.store_fname else None
            att.zcv_blob_id = blob
            att.zcv_backend_id = blob.backend_id if blob else False
            if att.type != 'binary' or not att.store_fname:
                att.zcv_location = False
            elif not blob:
                att.zcv_location = 'local'
            else:
                att.zcv_location = blob.local_state

    def _search_zcv_location(self, operator, value):
        if operator not in ('in', 'not in'):
            return NotImplemented
        self.env['zcv.blob'].flush_model(['fname', 'local_state'])
        values = set(value)
        states = [v for v in ('cloud', 'both') if v in values]
        builders = []
        if states:
            builders.append(lambda col: SQL(
                "EXISTS (SELECT 1 FROM zcv_blob b WHERE b.fname = %s AND b.local_state IN %s)",
                col, tuple(states)))
        if 'local' in values:
            builders.append(lambda col: SQL(
                "(%s IS NOT NULL AND NOT EXISTS (SELECT 1 FROM zcv_blob b WHERE b.fname = %s))", col, col))
        if not builders:
            domain = Domain.FALSE
        else:
            domain = column_domain('store_fname', lambda col: SQL(
                "(%s)", SQL(" OR ").join(b(col) for b in builders)))
        return ~domain if operator == 'not in' else domain

    # ------------------------------------------------------------------ storage hooks
    def _zcv_cloud_blob(self):
        """Blob to read from when the filestore copy is absent, else an empty recordset."""
        self.ensure_one()
        if not self.store_fname or os.path.isfile(self._full_path(self.store_fname)):
            return self.env['zcv.blob']
        return self.env['zcv.blob'].sudo()._find(self.store_fname)

    def _file_read(self, *args, **kwargs):
        if ODOO_MAJOR >= 20:
            # Odoo 20: record method returning a lazy BinaryValue
            blob = self._zcv_cloud_blob() if self.store_fname else None
            if blob:
                return CloudBinaryFile(self, blob)
            return super()._file_read(*args, **kwargs)
        # Odoo 19: _file_read(fname, size=None) returns bytes
        fname = args[0] if args else kwargs.get('fname')
        size = args[1] if len(args) > 1 else kwargs.get('size')
        if fname and not os.path.isfile(self._full_path(fname)):
            blob = self.env['zcv.blob'].sudo()._find(fname)
            if blob:
                with open(blob._ensure_cached(), 'rb') as f:
                    return f.read(size)
        return super()._file_read(*args, **kwargs)

    def _to_http_stream(self):
        self.ensure_one()
        blob = self._zcv_cloud_blob() if self.type == 'binary' and self.store_fname else None
        if not blob:
            return super()._to_http_stream()
        kw = {
            'mimetype': self.mimetype, 'download_name': self.name, 'etag': self.checksum,
            'public': self.public or self.env.user._is_public(),
        }
        backend = blob.backend_id
        if request and backend._can_presign() and not (self.mimetype or '').startswith('image/'):
            try:
                url = backend._get_provider().presign(blob.remote_key, blob.remote_ref,
                                                      expires=backend.presign_ttl, filename=self.name,
                                                      mimetype=self.mimetype)
            except Exception:  # noqa: BLE001 - fall back to proxy mode
                _logger.warning("Cloud Vault: presign failed for %s", blob.fname, exc_info=True)
                url = None
            if url:
                return Stream(type='url', url=url, max_age=0, **kw)
        path = blob._ensure_cached()
        st = os.stat(path)
        return Stream(type='path', path=path, last_modified=st.st_mtime, size=st.st_size, **kw)

    # ------------------------------------------------------------------ actions
    def _zcv_check_manager(self):
        if not self.env.user.has_group('zivoit_cloud_vault.group_zcv_manager'):
            raise UserError(_("Only Cloud Vault managers can move files between storages."))

    def action_zcv_offload(self):
        """Send the selected attachments to the default storage now."""
        self._zcv_check_manager()
        backend = self.env['zcv.backend'].browse(
            icp_int(self.env, 'zivoit_cloud_vault.default_backend_id', 0))
        if not backend.exists():
            backend = self.env['zcv.backend'].search([('paused', '=', False)], limit=1)
        if not backend:
            raise UserError(_("Configure a cloud storage first."))
        rule = self.env['zcv.rule'].search([('backend_id', '=', backend.id)], limit=1)
        Job = self.env['zcv.job'].sudo()
        seen, vals_list = set(), []
        for att in self.filtered(lambda a: a.type == 'binary' and a.store_fname):
            if att.store_fname in seen or att.zcv_location == 'cloud':
                continue
            seen.add(att.store_fname)
            blob = att.zcv_blob_id
            if blob:
                blob.pinned = False
            vals_list.append({'job_type': 'offload', 'fname': att.store_fname, 'attachment_id': att.id,
                              'rule_id': rule.id, 'backend_id': (blob.backend_id or backend).id,
                              'file_size': att.file_size, 'priority': 5})
        jobs = Job.create(vals_list)
        return {
            'type': 'ir.actions.client', 'tag': 'display_notification',
            'params': {'title': _("Cloud Vault"), 'type': 'info',
                       'message': _("%(count)s file(s) queued for %(storage)s.", count=len(jobs),
                                    storage=backend.name)},
        }

    def action_zcv_restore(self):
        self._zcv_check_manager()
        return self.mapped('zcv_blob_id').filtered(lambda b: b.local_state == 'cloud').action_restore()
