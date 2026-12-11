# Part of ZivoIT Cloud Vault. See LICENSE file for full copyright and licensing details.
import os
import re
import string
from datetime import timedelta

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError
from odoo.fields import Domain
from odoo.tools import SQL
from odoo.tools.safe_eval import safe_eval
from .zcv_tools import column_domain, hsize

# attachments that must never leave the server
EXCLUDED_MODELS = ('ir.ui.view', 'ir.ui.menu', 'ir.module.module', 'ir.qweb', 'ir.actions.report',
                   'res.lang', 'web_editor.assets', 'website', 'theme.ir.attachment')
PLACEHOLDERS = ('model', 'model_name', 'record_id', 'record_name', 'year', 'month', 'day',
                'filename', 'ext', 'checksum', 'checksum8', 'company', 'db')
DEFAULT_TEMPLATE = '{model}/{year}/{month}/{checksum8}_{filename}'
_UNSAFE = re.compile(r'[\x00-\x1f<>:"\\|?*]+')


def clean_segment(value, max_len=100):
    value = _UNSAFE.sub('_', str(value or '')).replace('/', '_').strip(' .')
    if len(value) > max_len:
        root, ext = os.path.splitext(value)
        value = root[:max_len - len(ext)] + ext
    return value or '_'


class _Formatter(string.Formatter):
    def get_value(self, key, args, kwargs):
        return kwargs.get(key, '')


class ZcvRule(models.Model):
    _name = 'zcv.rule'
    _description = 'Cloud Vault Tiering Rule'
    _order = 'sequence, id'

    name = fields.Char(required=True)
    sequence = fields.Integer(default=10, help="Rules are evaluated in this order; the first matching rule wins.")
    active = fields.Boolean(default=True)
    backend_id = fields.Many2one('zcv.backend', 'Storage', required=True, ondelete='restrict')
    company_id = fields.Many2one('res.company', help="Only offload attachments of this company. Empty = all.")
    model_id = fields.Many2one(
        'ir.model', 'Document model', ondelete='cascade',
        domain=[('transient', '=', False)],
        help="Only offload attachments of this model (e.g. Sales Order). Empty = any model.")
    model_name = fields.Char(related='model_id.model')
    record_domain = fields.Char(
        'Record filter', default='[]',
        help="Only attachments whose document matches this filter (e.g. confirmed orders).")
    min_age_days = fields.Integer(
        'Older than (days)', default=0,
        help="Keep fresh files local, offload only files created more than N days ago (hot/cold tiering).")
    min_size_kb = fields.Integer('Min size (KB)', default=0)
    max_size_mb = fields.Integer('Max size (MB)', default=0, help="0 = unlimited")
    mimetype_include = fields.Char(
        'Only MIME types', help="Comma separated, wildcards allowed: application/pdf, image/*, video/*")
    mimetype_exclude = fields.Char('Exclude MIME types', help="Comma separated, wildcards allowed.")
    include_field_files = fields.Boolean(
        'Include field files', help="Also offload files stored in binary fields (product images, "
                                    "avatars, signatures...). Off by default: they are read very often.")
    include_public = fields.Boolean('Include public files', help="Website images and other public files.")
    keep_local = fields.Boolean(
        'Keep a local copy (replicate only)',
        help="Copy files to the cloud but keep them on the server too: a continuous off-site replica "
             "for disaster recovery rather than offloading.")
    path_template = fields.Char(
        'Cloud path', default=DEFAULT_TEMPLATE, required=True,
        help="Folder structure in the cloud. Placeholders: {model} {model_name} {record_id} "
             "{record_name} {year} {month} {day} {filename} {ext} {checksum} {checksum8} "
             "{company} {db}")
    batch_size = fields.Integer('Files per planning run', default=500)

    blob_count = fields.Integer('Files stored', compute='_compute_stats')
    stored_human = fields.Char('Volume stored', compute='_compute_stats')
    candidate_count = fields.Integer('Waiting files', compute='_compute_candidates')
    candidate_human = fields.Char('Waiting volume', compute='_compute_candidates')
    last_run = fields.Datetime(readonly=True)

    _check_sizes = models.Constraint(
        'CHECK(min_size_kb >= 0 AND max_size_mb >= 0 AND min_age_days >= 0 AND batch_size > 0)',
        'Sizes, age and batch size must be positive.')

    # ------------------------------------------------------------------ constraints
    @api.constrains('path_template')
    def _check_path_template(self):
        for rule in self:
            try:
                names = {f for _l, f, _s, _c in _Formatter().parse(rule.path_template) if f}
            except ValueError as e:
                raise ValidationError(_("Invalid cloud path: %s", e)) from e
            unknown = names - set(PLACEHOLDERS)
            if unknown:
                raise ValidationError(_("Unknown placeholder(s) in cloud path: %s", ', '.join(sorted(unknown))))
            if not names & {'checksum', 'checksum8', 'filename'}:
                raise ValidationError(_("The cloud path must contain {filename}, {checksum} or {checksum8}."))

    @api.constrains('record_domain', 'model_id')
    def _check_record_domain(self):
        for rule in self:
            if rule.model_id:
                try:
                    rule._record_domain()
                except Exception as e:  # noqa: BLE001
                    raise ValidationError(_("Invalid record filter: %s", e)) from e

    # ------------------------------------------------------------------ domains
    def _record_domain(self):
        self.ensure_one()
        domain = safe_eval(self.record_domain or '[]', {'context_today': fields.Date.context_today(self),
                                                         'uid': self.env.uid})
        self.env[self.model_name].sudo().search_count(domain, limit=1)  # validate
        return domain

    @staticmethod
    def _mime_domain(patterns, negate=False):
        terms = [p.strip() for p in (patterns or '').split(',') if p.strip()]
        if not terms:
            return Domain.TRUE
        parts = [Domain('mimetype', '=like', t.replace('*', '%')) for t in terms]
        dom = Domain.OR(parts)
        return ~dom if negate else dom

    def _candidate_domain(self):
        """ir.attachment domain of files this rule wants to (still) send to the cloud."""
        self.ensure_one()
        # the raw SQL conditions below read these tables: write pending ORM changes first
        self.env['zcv.blob'].flush_model()
        self.env['zcv.job'].flush_model()
        self.env['zcv.rule'].flush_model(['keep_local'])
        dom = Domain([
            ('type', '=', 'binary'),
            ('store_fname', '!=', False),
            ('res_model', 'not in', EXCLUDED_MODELS),
            ('file_size', '>=', self.min_size_kb * 1024),
        ])
        dom &= Domain('url', '=', False) | Domain('url', 'not like', '/web/assets/%')
        if self.max_size_mb:
            dom &= Domain('file_size', '<=', self.max_size_mb * 1024 * 1024)
        if self.min_age_days:
            dom &= Domain('create_date', '<=', fields.Datetime.now() - timedelta(days=self.min_age_days))
        if self.company_id:
            dom &= Domain('company_id', '=', self.company_id.id)
        if self.model_id:
            dom &= Domain('res_model', '=', self.model_name)
            record_domain = self._record_domain()
            if record_domain:
                ids_query = self.env[self.model_name].sudo().with_context(active_test=False)._search(record_domain)
                dom &= Domain('res_id', 'in', ids_query)
        if self.include_field_files:
            dom &= Domain('res_field', '!=', False) | Domain('res_field', '=', False)
        else:
            dom &= Domain('res_field', '=', False)
        if not self.include_public:
            dom &= Domain('public', '=', False)
        dom &= self._mime_domain(self.mimetype_include)
        dom &= self._mime_domain(self.mimetype_exclude, negate=True)
        # skip files already in the cloud (or pinned locally / replicated) and files already queued
        dom &= column_domain('store_fname', lambda col: SQL(
            "NOT EXISTS (SELECT 1 FROM zcv_blob b LEFT JOIN zcv_rule r ON r.id = b.rule_id "
            "WHERE b.fname = %s AND (b.local_state = 'cloud' OR b.pinned OR r.keep_local))", col))
        dom &= column_domain('store_fname', lambda col: SQL(
            "NOT EXISTS (SELECT 1 FROM zcv_job j WHERE j.fname = %s AND j.job_type = 'offload' "
            "AND j.state IN ('pending', 'running'))", col))
        return dom

    def _compute_stats(self):
        data = {r.id: (c, s) for r, c, s in self.env['zcv.blob'].sudo()._read_group(
            [('rule_id', 'in', self.ids)], ['rule_id'], ['__count', 'file_size:sum'])}
        for rule in self:
            count, size = data.get(rule.id, (0, 0))
            rule.blob_count = count
            rule.stored_human = hsize(size or 0)

    def _compute_candidates(self):
        Att = self.env['ir.attachment'].sudo()
        for rule in self:
            if not rule.id or not rule.active:
                rule.candidate_count, rule.candidate_human = 0, hsize(0)
                continue
            try:
                [(count, size)] = Att._read_group(rule._candidate_domain(), [], ['__count', 'file_size:sum'])
            except Exception:  # noqa: BLE001 - never break the form because of a bad filter
                count, size = 0, 0
            rule.candidate_count = count
            rule.candidate_human = hsize(size or 0)

    # ------------------------------------------------------------------ path
    def _render_key(self, attachment):
        """Relative cloud key of the file behind ``attachment``."""
        self.ensure_one()
        att = attachment
        name = att.name or 'file'
        ext = os.path.splitext(name)[1].lower()
        record_name = ''
        if att.res_model and att.res_id and att.res_model in self.env:
            try:
                record_name = self.env[att.res_model].sudo().browse(att.res_id).display_name
            except Exception:  # noqa: BLE001
                record_name = ''
        date = att.create_date or fields.Datetime.now()
        checksum = att.checksum or ''
        values = {
            'model': att.res_model or 'unattached',
            'model_name': self.env['ir.model']._get(att.res_model).name if att.res_model else 'Unattached',
            'record_id': att.res_id or 0,
            'record_name': record_name or str(att.res_id or ''),
            'year': f'{date.year:04d}', 'month': f'{date.month:02d}', 'day': f'{date.day:02d}',
            'filename': name, 'ext': ext.lstrip('.'),
            'checksum': checksum, 'checksum8': checksum[:8],
            'company': att.company_id.name or '', 'db': self.env.cr.dbname,
        }
        rendered = _Formatter().vformat(self.path_template, (), values)
        parts = [clean_segment(p) for p in rendered.split('/') if p.strip()]
        return '/'.join(parts) or clean_segment(checksum or name)

    # ------------------------------------------------------------------ planning
    def _plan(self):
        """Queue offload jobs for the next batch of matching files. Returns the number queued."""
        Job = self.env['zcv.job'].sudo()
        Att = self.env['ir.attachment'].sudo().with_context(active_test=False)
        queued = 0
        for rule in self.filtered(lambda r: r.active and not r.backend_id.paused and r.backend_id.active):
            seen = set()
            vals_list = []
            for att in Att.search(rule._candidate_domain(), limit=rule.batch_size, order='file_size desc, id'):
                if att.store_fname in seen:
                    continue
                seen.add(att.store_fname)
                vals_list.append({'job_type': 'offload', 'fname': att.store_fname, 'attachment_id': att.id,
                                  'rule_id': rule.id, 'backend_id': rule.backend_id.id,
                                  'file_size': att.file_size})
            if vals_list:
                Job.create(vals_list)
            queued += len(vals_list)
            rule.last_run = fields.Datetime.now()
        return queued

    def action_plan_now(self):
        count = self._plan()
        return {
            'type': 'ir.actions.client', 'tag': 'display_notification',
            'params': {'title': _("Rules applied"), 'type': 'success',
                       'message': _("%s file(s) queued for the cloud.", count),
                       'next': {'type': 'ir.actions.client', 'tag': 'soft_reload'}},
        }

    def action_view_candidates(self):
        self.ensure_one()
        att_ids = self.env['ir.attachment'].sudo().search(self._candidate_domain(), limit=5000).ids
        return {
            'type': 'ir.actions.act_window', 'name': _("Files waiting for %s", self.name),
            'res_model': 'ir.attachment', 'view_mode': 'list,form',
            'domain': [('id', 'in', att_ids)],
            'context': {'search_default_zcv_any': 1},
        }

    def action_view_blobs(self):
        self.ensure_one()
        action = self.env['ir.actions.act_window']._for_xml_id('zivoit_cloud_vault.action_zcv_blob')
        action['domain'] = [('rule_id', '=', self.id)]
        action['context'] = {}
        return action

    @api.model
    def _cron_plan(self):
        self.search([])._plan()
