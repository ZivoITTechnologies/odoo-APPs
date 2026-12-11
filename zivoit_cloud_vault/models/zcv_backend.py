# Part of ZivoIT Cloud Vault. See LICENSE file for full copyright and licensing details.
import hmac as std_hmac
import logging
import time

import requests

from odoo import _, api, fields, models
from odoo.exceptions import UserError
from odoo.tools.misc import hmac

from ..lib import crypto
from ..lib.providers import PROVIDERS, ProviderError
from ..lib.providers import dropbox as dropbox_lib
from ..lib.providers import gdrive as gdrive_lib
from ..lib.providers import onedrive as onedrive_lib
from .zcv_tools import hsize

_logger = logging.getLogger(__name__)

PROVIDER_SELECTION = [
    ('s3', 'Amazon S3 / S3 compatible (MinIO, Wasabi, B2, R2, Spaces...)'),
    ('gdrive', 'Google Drive / Shared Drive'),
    ('onedrive', 'Microsoft OneDrive / SharePoint'),
    ('dropbox', 'Dropbox'),
    ('azure', 'Azure Blob Storage'),
    ('webdav', 'WebDAV (Nextcloud, ownCloud, Synology, QNAP, TrueNAS)'),
    ('local', 'Server directory / mounted NAS (NFS, SMB)'),
]
OAUTH_PROVIDERS = ('gdrive', 'onedrive', 'dropbox')


class ZcvBackend(models.Model):
    _name = 'zcv.backend'
    _description = 'Cloud Vault Storage'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _order = 'sequence, id'

    name = fields.Char(required=True, tracking=True)
    sequence = fields.Integer(default=10)
    active = fields.Boolean(default=True)
    provider = fields.Selection(PROVIDER_SELECTION, required=True, default='s3', tracking=True)
    paused = fields.Boolean(
        tracking=True, help="Paused storages keep serving existing files but receive no new uploads.")
    company_id = fields.Many2one('res.company', help="Leave empty to use this storage for all companies.")
    root_prefix = fields.Char(
        'Root folder', default=lambda self: f'odoo/{self.env.cr.dbname}',
        help="Every object is stored under this folder / key prefix.")
    color = fields.Integer()

    # behaviour
    encrypt = fields.Boolean(
        'Client-side encryption', tracking=True,
        help="Encrypt files with AES-256-GCM before they leave the Odoo server. "
             "The cloud provider only ever sees ciphertext.")
    encryption_key = fields.Char(
        groups='zivoit_cloud_vault.group_zcv_manager', copy=False,
        help="Base64 AES-256 key. Store a copy of it somewhere safe: without it, encrypted "
             "files cannot be read back.")
    delivery_mode = fields.Selection([
        ('proxy', 'Through Odoo (cached)'),
        ('redirect', 'Direct from the cloud (presigned link)'),
    ], default='proxy', required=True,
        help="Direct delivery redirects downloads to a short-lived signed URL so large files do "
             "not transit through Odoo. Only for S3 compatible storages without client-side "
             "encryption; other cases fall back to proxy mode.")
    presign_ttl = fields.Integer('Signed link lifetime (s)', default=300)
    mirror_backend_id = fields.Many2one(
        'zcv.backend', 'Mirror to', domain="[('id', '!=', id)]", tracking=True,
        help="Every file uploaded to this storage is also copied to the mirror. Reads fail over "
             "to the mirror automatically if this storage is unavailable.")
    delete_remote = fields.Boolean(
        'Delete remote files when unused', default=True,
        help="When the last attachment using a file is deleted in Odoo, remove the object from "
             "the cloud after the grace period.")
    timeout = fields.Integer('Network timeout (s)', default=120)

    # local
    local_path = fields.Char('Directory', groups='zivoit_cloud_vault.group_zcv_manager')
    # s3
    s3_endpoint = fields.Char(
        'Endpoint URL', groups='zivoit_cloud_vault.group_zcv_manager',
        help="Leave empty for Amazon S3. Examples: https://s3.wasabisys.com, "
             "https://<account>.r2.cloudflarestorage.com, https://minio.example.com")
    s3_bucket = fields.Char('Bucket', groups='zivoit_cloud_vault.group_zcv_manager')
    s3_region = fields.Char('Region', default='us-east-1', groups='zivoit_cloud_vault.group_zcv_manager')
    s3_access_key = fields.Char('Access key', groups='zivoit_cloud_vault.group_zcv_manager')
    s3_secret_key = fields.Char('Secret key', groups='zivoit_cloud_vault.group_zcv_manager')
    s3_path_style = fields.Boolean('Path-style addressing', groups='zivoit_cloud_vault.group_zcv_manager')
    s3_storage_class = fields.Selection([
        ('STANDARD', 'Standard'),
        ('STANDARD_IA', 'Standard - Infrequent Access'),
        ('INTELLIGENT_TIERING', 'Intelligent-Tiering'),
        ('ONEZONE_IA', 'One Zone - Infrequent Access'),
        ('GLACIER_IR', 'Glacier Instant Retrieval'),
    ], 'Storage class', groups='zivoit_cloud_vault.group_zcv_manager',
        help="AWS only. Leave empty for S3 compatible providers.")
    s3_sse = fields.Boolean('Server-side encryption (AES256)', groups='zivoit_cloud_vault.group_zcv_manager')
    # webdav
    dav_url = fields.Char('WebDAV URL', groups='zivoit_cloud_vault.group_zcv_manager',
                          help="Nextcloud: https://cloud.example.com/remote.php/dav/files/<user>")
    dav_username = fields.Char('Username', groups='zivoit_cloud_vault.group_zcv_manager')
    dav_password = fields.Char('Password / app password', groups='zivoit_cloud_vault.group_zcv_manager')
    dav_verify_ssl = fields.Boolean('Verify SSL certificate', default=True,
                                    groups='zivoit_cloud_vault.group_zcv_manager')
    # azure
    azure_container_url = fields.Char('Container URL', groups='zivoit_cloud_vault.group_zcv_manager',
                                      help="https://<account>.blob.core.windows.net/<container>")
    azure_sas = fields.Char('SAS token', groups='zivoit_cloud_vault.group_zcv_manager',
                            help="Container SAS with read, add, create, write, delete and list permissions.")
    # oauth (google, microsoft, dropbox)
    oauth_client_id = fields.Char('Client ID / App key', groups='zivoit_cloud_vault.group_zcv_manager')
    oauth_client_secret = fields.Char('Client secret / App secret', groups='zivoit_cloud_vault.group_zcv_manager')
    oauth_refresh_token = fields.Char('Refresh token', copy=False, groups='zivoit_cloud_vault.group_zcv_manager')
    oauth_access_token = fields.Char(copy=False, groups='zivoit_cloud_vault.group_zcv_manager')
    oauth_token_expiry = fields.Float(copy=False, groups='zivoit_cloud_vault.group_zcv_manager')
    oauth_redirect_uri = fields.Char('Redirect URI', compute='_compute_oauth_redirect_uri')
    # google
    gdrive_auth = fields.Selection([
        ('oauth', 'User consent (OAuth)'),
        ('service_account', 'Service account'),
    ], 'Google authentication', default='oauth', groups='zivoit_cloud_vault.group_zcv_manager')
    gdrive_service_json = fields.Text('Service account JSON key', groups='zivoit_cloud_vault.group_zcv_manager')
    gdrive_subject = fields.Char(
        'Impersonate user', groups='zivoit_cloud_vault.group_zcv_manager',
        help="Optional, for domain-wide delegation (Google Workspace).")
    gdrive_folder_id = fields.Char(
        'Parent folder ID', groups='zivoit_cloud_vault.group_zcv_manager',
        help="ID of the Drive folder (or Shared Drive) that will contain the root folder. "
             "Empty = My Drive.")
    # microsoft
    ms_auth = fields.Selection([
        ('delegated', 'User consent (OAuth)'),
        ('app', 'Application (client credentials)'),
    ], 'Microsoft authentication', default='delegated', groups='zivoit_cloud_vault.group_zcv_manager')
    ms_tenant = fields.Char('Tenant ID', default='common', groups='zivoit_cloud_vault.group_zcv_manager')
    ms_drive_id = fields.Char('Drive ID', groups='zivoit_cloud_vault.group_zcv_manager',
                              help="Empty = the signed-in user's OneDrive.")
    ms_site_url = fields.Char('SharePoint site URL', groups='zivoit_cloud_vault.group_zcv_manager',
                              help="e.g. https://contoso.sharepoint.com/sites/Finance - the Drive ID "
                                   "of its document library is resolved automatically.")

    # health & stats
    state = fields.Selection([
        ('draft', 'Not tested'),
        ('ok', 'Connected'),
        ('error', 'Error'),
    ], default='draft', readonly=True, copy=False, tracking=True)
    last_check = fields.Datetime(readonly=True, copy=False)
    last_message = fields.Text(readonly=True, copy=False)
    blob_count = fields.Integer('Files', compute='_compute_stats')
    stored_bytes = fields.Float('Stored bytes', compute='_compute_stats')
    stored_human = fields.Char('Stored', compute='_compute_stats')
    offloaded_human = fields.Char('Freed on server', compute='_compute_stats')
    failed_job_count = fields.Integer('Failed jobs', compute='_compute_stats')
    pending_job_count = fields.Integer('Pending jobs', compute='_compute_stats')

    _check_presign_ttl = models.Constraint('CHECK(presign_ttl BETWEEN 30 AND 604800)',
                                           'The signed link lifetime must be between 30 s and 7 days.')

    # ------------------------------------------------------------------ computes
    def _compute_oauth_redirect_uri(self):
        url = self.get_base_url().rstrip('/') + '/zcv/oauth/callback'
        for rec in self:
            rec.oauth_redirect_uri = url

    def _compute_stats(self):
        Blob = self.env['zcv.blob'].sudo()
        stats = {b.id: (c, s) for b, c, s in Blob._read_group(
            [('backend_id', 'in', self.ids)], ['backend_id'], ['__count', 'file_size:sum'])}
        offloaded = {b.id: s for b, s in Blob._read_group(
            [('backend_id', 'in', self.ids), ('local_state', '=', 'cloud')], ['backend_id'], ['file_size:sum'])}
        Job = self.env['zcv.job'].sudo()
        jobs = {(b.id, st): c for b, st, c in Job._read_group(
            [('backend_id', 'in', self.ids), ('state', 'in', ('pending', 'failed'))],
            ['backend_id', 'state'], ['__count'])}
        for rec in self:
            count, size = stats.get(rec.id, (0, 0))
            rec.blob_count = count
            rec.stored_bytes = size or 0
            rec.stored_human = hsize(size or 0)
            rec.offloaded_human = hsize(offloaded.get(rec.id, 0) or 0)
            rec.failed_job_count = jobs.get((rec.id, 'failed'), 0)
            rec.pending_job_count = jobs.get((rec.id, 'pending'), 0)

    # ------------------------------------------------------------------ onchange
    @api.onchange('encrypt')
    def _onchange_encrypt(self):
        if self.encrypt and not self.encryption_key:
            self.encryption_key = crypto.generate_key()

    @api.onchange('provider')
    def _onchange_provider(self):
        if self.provider != 's3':
            self.delivery_mode = 'proxy'

    # ------------------------------------------------------------------ crud
    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get('encrypt') and not vals.get('encryption_key'):
                vals['encryption_key'] = crypto.generate_key()
        return super().create(vals_list)

    def write(self, vals):
        if 'encryption_key' in vals or vals.get('encrypt') is False:
            if self.env['zcv.blob'].sudo().search_count([('backend_id', 'in', self.ids), ('encrypted', '=', True)],
                                                         limit=1):
                if 'encryption_key' in vals and any(r.encryption_key and r.encryption_key != vals['encryption_key']
                                                    for r in self.sudo()):
                    raise UserError(_("The encryption key cannot be changed while encrypted files exist on "
                                      "this storage: they would become unreadable."))
        if vals.get('encrypt'):
            for rec in self.sudo():
                if not rec.encryption_key and not vals.get('encryption_key'):
                    vals = dict(vals, encryption_key=crypto.generate_key())
        if 'mirror_backend_id' in vals and vals['mirror_backend_id']:
            mirror = self.browse(vals['mirror_backend_id'])
            for rec in self:
                seen, cur = {rec.id}, mirror
                while cur:
                    if cur.id in seen:
                        raise UserError(_("A storage cannot mirror itself, even indirectly."))
                    seen.add(cur.id)
                    cur = cur.mirror_backend_id
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _unlink_except_used(self):
        if self.env['zcv.blob'].sudo().search_count([('backend_id', 'in', self.ids)], limit=1):
            raise UserError(_("This storage still holds files. Restore them to Odoo (or archive the "
                              "storage) before deleting it."))

    # ------------------------------------------------------------------ provider
    def _provider_config(self):
        self.ensure_one()
        r = self.sudo()
        return {
            'timeout': r.timeout,
            'local_path': r.local_path,
            's3_endpoint': r.s3_endpoint, 's3_bucket': r.s3_bucket, 's3_region': r.s3_region,
            's3_access_key': r.s3_access_key, 's3_secret_key': r.s3_secret_key,
            's3_path_style': r.s3_path_style, 's3_storage_class': r.s3_storage_class, 's3_sse': r.s3_sse,
            'dav_url': r.dav_url, 'dav_username': r.dav_username, 'dav_password': r.dav_password,
            'dav_verify_ssl': r.dav_verify_ssl,
            'azure_container_url': r.azure_container_url, 'azure_sas': r.azure_sas,
            'client_id': r.oauth_client_id, 'client_secret': r.oauth_client_secret,
            'refresh_token': r.oauth_refresh_token, 'access_token': r.oauth_access_token,
            'token_expiry': r.oauth_token_expiry,
            'gdrive_auth': r.gdrive_auth, 'gdrive_service_json': r.gdrive_service_json,
            'gdrive_subject': r.gdrive_subject, 'gdrive_folder_id': r.gdrive_folder_id,
            'ms_auth': r.ms_auth, 'ms_tenant': r.ms_tenant, 'ms_drive_id': r.ms_drive_id,
        }

    def _save_token(self, access_token, expiry, refresh_token=None):
        vals = {'oauth_access_token': access_token, 'oauth_token_expiry': expiry}
        if refresh_token:
            vals['oauth_refresh_token'] = refresh_token
        self.sudo().write(vals)

    def _get_provider(self, session=None):
        """Instantiate the storage provider. ``session`` allows tests to inject a mock."""
        self.ensure_one()
        cls = PROVIDERS[self.provider]
        cfg = self._provider_config()
        if self.provider == 'onedrive' and not cfg.get('ms_drive_id') and self.sudo().ms_site_url:
            provider = cls(cfg, session=session, token_callback=self._save_token)
            drive_id = provider.resolve_site_drive(self.sudo().ms_site_url)
            self.sudo().ms_drive_id = drive_id
            cfg['ms_drive_id'] = drive_id
        return cls(cfg, session=session, token_callback=self._save_token)

    def _key(self, relative):
        self.ensure_one()
        return PROVIDERS['local'].join(self.root_prefix or '', relative)

    def _can_presign(self):
        self.ensure_one()
        return (self.delivery_mode == 'redirect' and not self.encrypt
                and PROVIDERS[self.provider].can_presign)

    # ------------------------------------------------------------------ actions
    def action_test_connection(self):
        self.ensure_one()
        try:
            message = self._get_provider().test()
        except (ProviderError, requests.RequestException, ValueError) as e:
            self.write({'state': 'error', 'last_check': fields.Datetime.now(), 'last_message': str(e)})
            return self._notify(_("Connection failed"), str(e), 'danger')
        self.write({'state': 'ok', 'last_check': fields.Datetime.now(), 'last_message': message})
        return self._notify(_("Connection successful"), message, 'success')

    def _notify(self, title, message, kind):
        return {
            'type': 'ir.actions.client', 'tag': 'display_notification',
            'params': {'title': title, 'message': message, 'type': kind, 'sticky': kind == 'danger',
                       'next': {'type': 'ir.actions.client', 'tag': 'soft_reload'}},
        }

    def action_generate_key(self):
        for rec in self:
            if self.env['zcv.blob'].sudo().search_count([('backend_id', '=', rec.id), ('encrypted', '=', True)],
                                                        limit=1):
                raise UserError(_("Encrypted files already exist on %s: the key cannot be replaced.", rec.name))
            rec.sudo().encryption_key = crypto.generate_key()

    def _oauth_state(self):
        self.ensure_one()
        return f'{self.id}.{hmac(self.env(su=True), "zcv-oauth", self.id)}'

    @api.model
    def _check_oauth_state(self, state):
        try:
            backend_id, signature = state.split('.', 1)
            backend = self.browse(int(backend_id)).exists()
        except (ValueError, AttributeError):
            return self.browse()
        if backend and std_hmac.compare_digest(signature, hmac(self.env(su=True), 'zcv-oauth', backend.id)):
            return backend
        return self.browse()

    def action_oauth_connect(self):
        self.ensure_one()
        r = self.sudo()
        if self.provider not in OAUTH_PROVIDERS:
            raise UserError(_("This storage does not use OAuth."))
        if (self.provider == 'gdrive' and r.gdrive_auth == 'service_account') or \
                (self.provider == 'onedrive' and r.ms_auth == 'app'):
            return self.action_test_connection()
        if not (r.oauth_client_id and r.oauth_client_secret):
            raise UserError(_("Fill in the client ID and secret first, then save."))
        state, redirect = self._oauth_state(), self.oauth_redirect_uri
        if self.provider == 'gdrive':
            url = gdrive_lib.authorize_url(r.oauth_client_id, redirect, state)
        elif self.provider == 'onedrive':
            url = onedrive_lib.authorize_url(r.ms_tenant, r.oauth_client_id, redirect, state)
        else:
            url = dropbox_lib.authorize_url(r.oauth_client_id, redirect, state)
        return {'type': 'ir.actions.act_url', 'url': url, 'target': 'self'}

    def _oauth_exchange_code(self, code):
        self.ensure_one()
        r = self.sudo()
        if self.provider == 'gdrive':
            token_url = gdrive_lib.TOKEN_URL
        elif self.provider == 'onedrive':
            token_url = f'{onedrive_lib.LOGIN}/{r.ms_tenant or "common"}/oauth2/v2.0/token'
        else:
            token_url = dropbox_lib.TOKEN_URL
        payload = {'grant_type': 'authorization_code', 'code': code, 'redirect_uri': self.oauth_redirect_uri,
                   'client_id': r.oauth_client_id, 'client_secret': r.oauth_client_secret}
        if self.provider == 'onedrive':
            payload['scope'] = onedrive_lib.DELEGATED_SCOPE
        resp = requests.post(token_url, data=payload, timeout=60)
        if resp.status_code != 200:
            raise UserError(_("Authorization failed: %s", resp.text[:300]))
        data = resp.json()
        if not data.get('refresh_token'):
            raise UserError(_("The provider did not return a refresh token (offline access)."))
        r.write({
            'oauth_refresh_token': data['refresh_token'],
            'oauth_access_token': data.get('access_token'),
            'oauth_token_expiry': time.time() + int(data.get('expires_in', 3600)),
        })
        self.action_test_connection()

    def action_view_blobs(self):
        self.ensure_one()
        action = self.env['ir.actions.act_window']._for_xml_id('zivoit_cloud_vault.action_zcv_blob')
        action['domain'] = [('backend_id', '=', self.id)]
        action['context'] = {}
        return action

    def action_view_jobs(self):
        self.ensure_one()
        action = self.env['ir.actions.act_window']._for_xml_id('zivoit_cloud_vault.action_zcv_job')
        action['domain'] = [('backend_id', '=', self.id)]
        action['context'] = {'search_default_filter_open': 1}
        return action

    def action_restore_all(self):
        """Bring every file of this storage back into the Odoo filestore."""
        self.ensure_one()
        blobs = self.env['zcv.blob'].sudo().search([('backend_id', '=', self.id), ('local_state', '=', 'cloud')])
        blobs.action_restore()
        return self._notify(_("Restore scheduled"),
                            _("%s file(s) will be downloaded back into Odoo by the queue.", len(blobs)), 'info')

    # ------------------------------------------------------------------ cron
    @api.model
    def _cron_health_check(self):
        for backend in self.search([('paused', '=', False)]):
            previous = backend.state
            try:
                message = backend._get_provider().test()
                backend.write({'state': 'ok', 'last_check': fields.Datetime.now(), 'last_message': message})
            except Exception as e:  # noqa: BLE001
                backend.write({'state': 'error', 'last_check': fields.Datetime.now(), 'last_message': str(e)})
                if previous != 'error':
                    backend._alert(_("Storage %(name)s is unreachable: %(error)s", name=backend.name, error=e))

    def _alert(self, message):
        """Post on the storage chatter and create a to-do for the Cloud Vault managers."""
        self.ensure_one()
        self.message_post(body=message)
        group = self.env.ref('zivoit_cloud_vault.group_zcv_manager', raise_if_not_found=False)
        users = group.all_user_ids.filtered(lambda u: u.active and not u.share)[:1] if group else None
        activity_type = self.env.ref('mail.mail_activity_data_todo', raise_if_not_found=False)
        if users and activity_type:
            self.activity_schedule(activity_type_id=activity_type.id, summary=_("Cloud Vault alert"),
                                   note=message, user_id=users.id)
