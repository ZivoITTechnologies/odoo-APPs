# Part of ZivoIT Cloud Vault. See LICENSE file for full copyright and licensing details.
import hashlib
import hmac
import os
import secrets
from datetime import timedelta

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError


def _hash_password(password, salt=None):
    salt = salt or os.urandom(16).hex()
    digest = hashlib.pbkdf2_hmac('sha256', password.encode(), bytes.fromhex(salt), 200_000).hex()
    return f'pbkdf2${salt}${digest}'


def _check_password(password, stored):
    try:
        _algo, salt, _digest = stored.split('$')
    except (ValueError, AttributeError):
        return False
    return hmac.compare_digest(_hash_password(password or '', salt), stored)


class ZcvShare(models.Model):
    _name = 'zcv.share'
    _description = 'Cloud Vault Share Link'
    _inherit = ['mail.thread']
    _order = 'id desc'

    name = fields.Char(required=True, default=lambda self: _("Shared files"))
    token = fields.Char(required=True, copy=False, readonly=True, index=True,
                        default=lambda self: secrets.token_urlsafe(24))
    active = fields.Boolean(default=True)
    attachment_ids = fields.Many2many('ir.attachment', string='Files', required=True)
    expiry_date = fields.Datetime(
        'Expires on', tracking=True,
        default=lambda self: fields.Datetime.now() + timedelta(days=self.env['ir.config_parameter'].sudo().get_int(
            'zivoit_cloud_vault.share_default_days', 14)))
    password = fields.Char('Password', store=False, copy=False,
                           help="Optional. Recipients must type it before seeing the files.")
    password_hash = fields.Char(copy=False, groups='zivoit_cloud_vault.group_zcv_manager')
    has_password = fields.Boolean(compute='_compute_has_password', compute_sudo=True)
    max_downloads = fields.Integer('Download limit', help="0 = unlimited")
    download_count = fields.Integer('Downloads', readonly=True, copy=False)
    allow_zip = fields.Boolean('Allow "download all" (ZIP)', default=True)
    note = fields.Text('Message to recipients')
    url = fields.Char('Link', compute='_compute_url')
    state = fields.Selection([('active', 'Active'), ('expired', 'Expired'), ('exhausted', 'Limit reached')],
                             compute='_compute_state')
    log_ids = fields.One2many('zcv.share.log', 'share_id', 'Access log', readonly=True)
    user_id = fields.Many2one('res.users', 'Shared by', default=lambda self: self.env.user, readonly=True)

    _token_uniq = models.Constraint('UNIQUE(token)', 'Share tokens must be unique.')

    def _compute_has_password(self):
        for share in self:
            share.has_password = bool(share.password_hash)

    def _compute_url(self):
        base = self.get_base_url().rstrip('/')
        for share in self:
            share.url = f'{base}/zcv/s/{share.token}'

    def _compute_state(self):
        now = fields.Datetime.now()
        for share in self:
            if share.expiry_date and share.expiry_date < now:
                share.state = 'expired'
            elif share.max_downloads and share.download_count >= share.max_downloads:
                share.state = 'exhausted'
            else:
                share.state = 'active'

    @api.constrains('attachment_ids')
    def _check_attachments(self):
        for share in self:
            if any(a.type != 'binary' for a in share.attachment_ids):
                raise ValidationError(_("Only stored files can be shared (not URLs)."))

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get('password'):
                vals['password_hash'] = _hash_password(vals.pop('password'))
        shares = super().create(vals_list)
        # the creator must be able to read what they share
        shares.attachment_ids.check_access('read')
        return shares

    def write(self, vals):
        if vals.get('password'):
            vals = dict(vals, password_hash=_hash_password(vals.pop('password')))
        res = super().write(vals)
        if 'attachment_ids' in vals:
            self.attachment_ids.check_access('read')
        return res

    def action_clear_password(self):
        self.sudo().password_hash = False

    def action_regenerate_token(self):
        for share in self:
            share.token = secrets.token_urlsafe(24)

    # ------------------------------------------------------------------ public helpers (sudo)
    def _is_usable(self):
        self.ensure_one()
        return self.active and self.state == 'active'

    def _check_password(self, password):
        self.ensure_one()
        stored = self.sudo().password_hash
        return not stored or _check_password(password, stored)

    def _register_download(self, attachment, ip, user_agent):
        self.ensure_one()
        if not self._is_usable():
            raise UserError(_("This link is no longer valid."))
        self.sudo().write({'download_count': self.download_count + 1})
        self.env['zcv.share.log'].sudo().create({
            'share_id': self.id, 'attachment_id': attachment.id if attachment else False,
            'ip': (ip or '')[:64], 'user_agent': (user_agent or '')[:250],
        })

    @api.model
    def _cron_deactivate_expired(self):
        self.search([('expiry_date', '<', fields.Datetime.now() - timedelta(days=30))]).write({'active': False})


class ZcvShareLog(models.Model):
    _name = 'zcv.share.log'
    _description = 'Cloud Vault Share Access'
    _order = 'id desc'

    share_id = fields.Many2one('zcv.share', required=True, ondelete='cascade', index=True)
    attachment_id = fields.Many2one('ir.attachment', 'File', ondelete='set null')
    ip = fields.Char('IP address')
    user_agent = fields.Char()
    create_date = fields.Datetime('Date', readonly=True)


class IrAttachmentShare(models.Model):
    _inherit = 'ir.attachment'

    def action_zcv_share(self):
        files = self.filtered(lambda a: a.type == 'binary')
        if not files:
            raise UserError(_("Select at least one stored file."))
        share = self.env['zcv.share'].create({
            'name': files[0].name if len(files) == 1 else _("%s files", len(files)),
            'attachment_ids': [fields.Command.set(files.ids)],
        })
        return {'type': 'ir.actions.act_window', 'res_model': 'zcv.share', 'res_id': share.id,
                'view_mode': 'form', 'target': 'current'}
