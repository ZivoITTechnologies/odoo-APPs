# Part of ZivoIT Cloud Vault. See LICENSE file for full copyright and licensing details.
"""Storage overview and advisor: where the filestore space goes and which rules
would free it, computed from the actual attachments of the database."""
import shutil

from odoo import _, api, fields, models
from .zcv_tools import hsize

from .zcv_rule import EXCLUDED_MODELS

AGE_DAYS = 90
MIN_SAVING = 50 * 1024 * 1024  # do not suggest rules that free less than 50 MB


class ZcvAdvisor(models.TransientModel):
    _name = 'zcv.advisor'
    _description = 'Cloud Vault Overview'

    name = fields.Char(default=lambda self: _("Storage overview"))
    server_files = fields.Integer('Files on the server', readonly=True)
    server_human = fields.Char('Volume on the server', readonly=True)
    cloud_files = fields.Integer('Files in the cloud only', readonly=True)
    cloud_human = fields.Char('Volume freed', readonly=True)
    offload_ratio = fields.Float('Offloaded (%)', readonly=True)
    disk_free_human = fields.Char('Free disk space', readonly=True)
    backend_count = fields.Integer('Storages', readonly=True)
    pending_jobs = fields.Integer(readonly=True)
    failed_jobs = fields.Integer(readonly=True)
    unverified = fields.Integer('Files with integrity issues', readonly=True)
    last_backup = fields.Datetime(readonly=True)
    line_ids = fields.One2many('zcv.advisor.line', 'advisor_id', 'Recommendations', readonly=True)

    @api.model
    def _measure(self):
        self.env.flush_all()
        cr = self.env.cr
        cr.execute("""
            SELECT count(DISTINCT a.store_fname), coalesce(sum(a.file_size), 0)
              FROM ir_attachment a
             WHERE a.type = 'binary' AND a.store_fname IS NOT NULL
               AND NOT EXISTS (SELECT 1 FROM zcv_blob b WHERE b.fname = a.store_fname AND b.local_state = 'cloud')
        """)
        server_files, server_bytes = cr.fetchone()
        cr.execute("SELECT count(*), coalesce(sum(file_size), 0) FROM zcv_blob WHERE local_state = 'cloud'")
        cloud_files, cloud_bytes = cr.fetchone()
        total = server_bytes + cloud_bytes
        try:
            free = shutil.disk_usage(self.env['ir.attachment']._filestore()).free
        except OSError:
            free = 0
        Job = self.env['zcv.job'].sudo()
        backups = self.env['zcv.backup.file'].sudo().search([], limit=1)
        vals = {
            'server_files': server_files, 'server_human': hsize(server_bytes),
            'cloud_files': cloud_files, 'cloud_human': hsize(cloud_bytes),
            'offload_ratio': round(100.0 * cloud_bytes / total, 1) if total else 0.0,
            'disk_free_human': hsize(free) if free else _("unknown"),
            'backend_count': self.env['zcv.backend'].sudo().search_count([]),
            'pending_jobs': Job.search_count([('state', '=', 'pending')]),
            'failed_jobs': Job.search_count([('state', '=', 'failed')]),
            'unverified': self.env['zcv.blob'].sudo().search_count([('verify_state', 'in', ('missing', 'mismatch'))]),
            'last_backup': backups.date,
            'line_ids': [fields.Command.create(v) for v in self._recommendations()],
        }
        return vals

    @api.model
    def _recommendations(self):
        self.env.flush_all()
        cr = self.env.cr
        cr.execute("""
            SELECT a.res_model,
                   count(*) AS files,
                   coalesce(sum(a.file_size), 0) AS total,
                   coalesce(sum(a.file_size) FILTER (WHERE a.create_date < (now() at time zone 'UTC') - %s * interval '1 day'), 0) AS cold,
                   coalesce(sum(a.file_size) FILTER (WHERE a.mimetype LIKE 'video/%%' OR a.mimetype LIKE 'audio/%%'), 0) AS media
              FROM ir_attachment a
             WHERE a.type = 'binary' AND a.store_fname IS NOT NULL AND a.res_field IS NULL
               AND coalesce(a.res_model, '') NOT IN %s
               AND NOT EXISTS (SELECT 1 FROM zcv_blob b WHERE b.fname = a.store_fname)
             GROUP BY a.res_model
             ORDER BY total DESC
             LIMIT 15
        """, [AGE_DAYS, EXCLUDED_MODELS])
        rows = cr.fetchall()
        IrModel = self.env['ir.model'].sudo()
        ruled = set(self.env['zcv.rule'].sudo().search([('model_id', '!=', False)]).mapped('model_name'))
        lines = []
        for res_model, files, total, cold, media in rows:
            model = IrModel._get(res_model) if res_model else IrModel
            label = model.name if model else (res_model or _("Unattached files"))
            covered = res_model in ruled
            if cold >= MIN_SAVING:
                lines.append({
                    'res_model': res_model or False, 'model_id': model.id or False, 'label': label,
                    'files': files, 'total_human': hsize(total), 'saving': cold,
                    'saving_human': hsize(cold), 'min_age_days': AGE_DAYS, 'covered': covered,
                    'advice': _("Offload files older than %(days)s days: frees %(size)s while recent files "
                                "stay on the server.", days=AGE_DAYS, size=hsize(cold)),
                })
            elif total >= MIN_SAVING:
                lines.append({
                    'res_model': res_model or False, 'model_id': model.id or False, 'label': label,
                    'files': files, 'total_human': hsize(total), 'saving': total,
                    'saving_human': hsize(total), 'min_age_days': 0, 'covered': covered,
                    'advice': _("Mostly recent files: offload them all to free %s.", hsize(total)),
                })
            if media >= MIN_SAVING:
                lines.append({
                    'res_model': res_model or False, 'model_id': model.id or False, 'label': label,
                    'files': files, 'total_human': hsize(total), 'saving': media,
                    'saving_human': hsize(media), 'min_age_days': 0, 'mimetypes': 'video/*,audio/*',
                    'covered': covered,
                    'advice': _("Audio and video files weigh %s: store them in the cloud and serve them with "
                                "direct links.", hsize(media)),
                })
        lines.sort(key=lambda v: -v['saving'])
        return lines

    @api.model
    def action_open(self):
        advisor = self.create(self._measure())
        return {'type': 'ir.actions.act_window', 'res_model': self._name, 'res_id': advisor.id,
                'view_mode': 'form', 'target': 'current', 'name': _("Cloud Vault Overview")}

    def action_refresh(self):
        return self.action_open()


class ZcvAdvisorLine(models.TransientModel):
    _name = 'zcv.advisor.line'
    _description = 'Cloud Vault Recommendation'
    _order = 'saving desc'

    advisor_id = fields.Many2one('zcv.advisor', required=True, ondelete='cascade')
    res_model = fields.Char()
    model_id = fields.Many2one('ir.model')
    label = fields.Char('Documents')
    files = fields.Integer()
    total_human = fields.Char('Volume')
    saving = fields.Float()
    saving_human = fields.Char('Potential saving')
    min_age_days = fields.Integer('Older than (days)')
    mimetypes = fields.Char('MIME types')
    covered = fields.Boolean('Rule exists')
    advice = fields.Char()

    def action_create_rule(self):
        self.ensure_one()
        backend = self.env['zcv.backend'].search([('paused', '=', False)], limit=1)
        if not backend:
            return {'type': 'ir.actions.act_window', 'res_model': 'zcv.backend', 'view_mode': 'form',
                    'target': 'current', 'name': _("Create a storage first")}
        rule = self.env['zcv.rule'].create({
            'name': f'{self.label}' + (_(" older than %s days", self.min_age_days) if self.min_age_days else '')
                    + (f' ({self.mimetypes})' if self.mimetypes else ''),
            'model_id': self.model_id.id or False,
            'min_age_days': self.min_age_days,
            'mimetype_include': self.mimetypes or False,
            'backend_id': backend.id,
        })
        return {'type': 'ir.actions.act_window', 'res_model': 'zcv.rule', 'res_id': rule.id,
                'view_mode': 'form', 'target': 'current'}

