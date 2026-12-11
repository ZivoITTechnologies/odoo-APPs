# Part of ZivoIT Cloud Vault. See LICENSE file for full copyright and licensing details.
import logging
import os
import tempfile
import zipfile

from werkzeug.exceptions import Forbidden, NotFound

from odoo import _, http
from odoo.exceptions import UserError
from odoo.http import request

from ..models.zcv_tools import Stream, open_attachment

_logger = logging.getLogger(__name__)


class ZcvController(http.Controller):

    # ------------------------------------------------------------------ OAuth
    @http.route('/zcv/oauth/callback', type='http', auth='user')
    def oauth_callback(self, state=None, code=None, error=None, error_description=None, **kw):
        if not request.env.user.has_group('zivoit_cloud_vault.group_zcv_manager'):
            raise Forbidden()
        backend = request.env['zcv.backend']._check_oauth_state(state or '')
        if not backend:
            raise Forbidden()
        if error or not code:
            backend.write({'state': 'error', 'last_message': error_description or error or _("Authorization cancelled")})
        else:
            try:
                backend._oauth_exchange_code(code)
            except UserError as e:
                backend.write({'state': 'error', 'last_message': str(e)})
        return request.redirect(f'/odoo/cloud-vault-storages/{backend.id}')

    # ------------------------------------------------------------------ backups
    @http.route('/zcv/backup/<int:backup_id>/download', type='http', auth='user')
    def backup_download(self, backup_id, **kw):
        if not request.env.user.has_group('zivoit_cloud_vault.group_zcv_manager'):
            raise Forbidden()
        backup = request.env['zcv.backup.file'].browse(backup_id).exists()
        if not backup:
            raise NotFound()
        backend = backup.policy_id.backend_id
        tmp = tempfile.NamedTemporaryFile(prefix='zcv-backup-', delete=False)  # noqa: SIM115
        try:
            with tmp:
                backend._get_into(backup.remote_key, backup.remote_ref, backup.encrypted, tmp)
            stream = Stream(type='path', path=tmp.name, mimetype='application/octet-stream',
                            download_name=backup.name, size=os.path.getsize(tmp.name), as_attachment=True,
                            conditional=False, etag=False)
            response = stream.get_response()
            response.call_on_close(lambda: os.unlink(tmp.name))
            return response
        except Exception:
            os.unlink(tmp.name)
            raise

    # ------------------------------------------------------------------ shares
    def _get_share(self, token):
        share = request.env['zcv.share'].sudo().search([('token', '=', token)], limit=1)
        if not share or not share.active:
            raise NotFound()
        return share

    def _unlocked(self, share):
        return not share.has_password or request.session.get(f'zcv_share_{share.id}') == share.token

    @http.route('/zcv/s/<string:token>', type='http', auth='public', methods=['GET', 'POST'],
                csrf=False)
    def share_page(self, token, password=None, **kw):
        share = self._get_share(token)
        error = None
        if request.httprequest.method == 'POST' and share.has_password:
            fails_key = f'zcv_share_fails_{share.id}'
            fails = request.session.get(fails_key, 0)
            if fails >= 10:
                error = _("Too many attempts. Please contact the sender.")
            elif share._check_password(password):
                request.session[f'zcv_share_{share.id}'] = share.token
                request.session.pop(fails_key, None)
            else:
                request.session[fails_key] = fails + 1
                error = _("Wrong password.")
        values = {
            'share': share,
            'locked': not self._unlocked(share),
            'usable': share._is_usable(),
            'error': error,
            'files': share.attachment_ids.filtered(lambda a: a.type == 'binary'),
        }
        return request.render('zivoit_cloud_vault.share_page', values)

    def _check_share_download(self, share):
        if not self._unlocked(share):
            raise Forbidden()
        if not share._is_usable():
            raise Forbidden()

    @http.route('/zcv/s/<string:token>/file/<int:attachment_id>', type='http', auth='public')
    def share_file(self, token, attachment_id, download=None, **kw):
        share = self._get_share(token)
        self._check_share_download(share)
        attachment = share.attachment_ids.filtered(lambda a: a.id == attachment_id)
        if not attachment:
            raise NotFound()
        share._register_download(attachment, request.httprequest.remote_addr,
                                 request.httprequest.user_agent.string)
        stream = attachment.sudo()._to_http_stream()
        return stream.get_response(as_attachment=bool(download))

    @http.route('/zcv/s/<string:token>/zip', type='http', auth='public')
    def share_zip(self, token, **kw):
        share = self._get_share(token)
        self._check_share_download(share)
        if not share.allow_zip:
            raise Forbidden()
        files = share.attachment_ids.filtered(lambda a: a.type == 'binary').sudo()
        share._register_download(None, request.httprequest.remote_addr, request.httprequest.user_agent.string)
        tmp = tempfile.NamedTemporaryFile(prefix='zcv-share-', suffix='.zip', delete=False)  # noqa: SIM115
        try:
            used = set()
            with tmp, zipfile.ZipFile(tmp, 'w', zipfile.ZIP_DEFLATED) as archive:
                for att in files:
                    name, n = att.name or f'file-{att.id}', 1
                    while name in used:
                        root, ext = os.path.splitext(att.name or 'file')
                        name, n = f'{root} ({n}){ext}', n + 1
                    used.add(name)
                    with open_attachment(att) as src, archive.open(name, 'w') as dst:
                        while chunk := src.read(1024 * 1024):
                            dst.write(chunk)
            stream = Stream(type='path', path=tmp.name, mimetype='application/zip',
                            download_name=f'{share.name}.zip', size=os.path.getsize(tmp.name),
                            as_attachment=True, conditional=False, etag=False)
            response = stream.get_response()
            response.call_on_close(lambda: os.unlink(tmp.name))
            return response
        except Exception:
            os.unlink(tmp.name)
            raise
