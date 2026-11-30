# -*- coding: utf-8 -*-
import ast
import base64
import json
import logging

from dateutil.relativedelta import relativedelta

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError

from . import zrs_tools as T
from .zrs_qweb import QwebBuilder
from .zrs_xlsx import XlsxBuilder

_logger = logging.getLogger(__name__)

JSON_VERSION = 1
KEY_PREFIX = 'zivoit_report_studio.zrs_report_'

TEMPLATE_JSON_FIELDS = [
    'name', 'description', 'report_kind', 'layout', 'orientation', 'primary_color', 'secondary_color',
    'text_color', 'font_family', 'base_font_size', 'filename_pattern', 'excel_mode', 'label_layout',
    'label_width_mm', 'label_height_mm', 'label_cols', 'label_gap_mm', 'label_copies', 'label_show_border',
]


class ZrsTemplate(models.Model):
    _name = 'zrs.template'
    _description = 'Report Studio Template'
    _inherit = ['mail.thread']
    _order = 'sequence, name, id'

    name = fields.Char(required=True, tracking=True, translate=True)
    sequence = fields.Integer(default=10)
    active = fields.Boolean(default=True)
    description = fields.Text()
    model_id = fields.Many2one(
        'ir.model', string='Document Model', required=True, ondelete='cascade', tracking=True,
        domain=[('transient', '=', False), ('model', 'not like', 'ir.%'), ('model', 'not like', 'zrs.%')],
        help='The Odoo model this report prints, e.g. Sales Order, Invoice, Contact.')
    model_name = fields.Char(related='model_id.model', store=True, readonly=True, string='Model Name')
    report_kind = fields.Selection([
        ('pdf', 'PDF Document'),
        ('excel', 'Excel Export'),
        ('label', 'Barcode / QR Labels'),
    ], default='pdf', required=True, tracking=True)
    state = fields.Selection([('draft', 'Draft'), ('published', 'Published')], default='draft',
                             required=True, tracking=True, copy=False)
    company_id = fields.Many2one('res.company', string='Company',
                                 help='Leave empty to make the template available in all companies.')
    element_ids = fields.One2many('zrs.element', 'template_id', string='Elements', copy=True)
    element_count = fields.Integer(compute='_compute_counts')
    version_ids = fields.One2many('zrs.template.version', 'template_id', string='Versions', copy=False)
    version_count = fields.Integer(compute='_compute_counts')
    gallery_id = fields.Many2one('zrs.gallery', string='Created From', readonly=True, copy=False)
    ai_generated = fields.Boolean(readonly=True, copy=False)

    # Page & style
    layout = fields.Selection([
        ('external', 'Company Document Layout'),
        ('clean', 'Clean (no company header)'),
        ('internal', 'Internal Layout'),
    ], default='external', required=True,
        help='Company Document Layout uses the header/footer configured in Settings > Document Layout.')
    orientation = fields.Selection([('portrait', 'Portrait'), ('landscape', 'Landscape')],
                                   default='portrait', required=True)
    paperformat_id = fields.Many2one('report.paperformat', string='Paper Format',
                                     help='Leave empty to use the company default paper format.')
    own_paperformat_id = fields.Many2one('report.paperformat', readonly=True, copy=False)
    primary_color = fields.Char(default='#1F3B73')
    secondary_color = fields.Char(default='#EAF0FA')
    text_color = fields.Char(default='#222222')
    font_family = fields.Selection([
        ('default', 'Layout Default'), ('sans', 'Helvetica / Arial'), ('lato', 'Lato'),
        ('roboto', 'Roboto'), ('opensans', 'Open Sans'), ('serif', 'Serif (Georgia)'),
        ('mono', 'Monospace'),
    ], default='default', required=True)
    base_font_size = fields.Integer(default=13)
    filename_pattern = fields.Char(
        string='File Name', help='Name of the downloaded file. Use placeholders such as '
                                 '{{name}} or {{partner_id.name}}. Leave empty to use the template name.')

    # Labels
    label_layout = fields.Selection([('sheet', 'A4 / Letter sheet'), ('roll', 'Label roll (one per page)')],
                                    default='sheet', required=True)
    label_width_mm = fields.Float(default=63.5, string='Label Width (mm)')
    label_height_mm = fields.Float(default=38.1, string='Label Height (mm)')
    label_cols = fields.Integer(default=3, string='Labels per Row')
    label_gap_mm = fields.Float(default=2.5, string='Gap (mm)')
    label_copies = fields.Integer(default=1, string='Copies per Record')
    label_show_border = fields.Boolean(string='Show Cut Lines')

    # Excel
    excel_mode = fields.Selection([
        ('document', 'One sheet per document'),
        ('list', 'One row per record (list export)'),
    ], default='document', required=True)

    # Binding / generated objects
    add_to_print_menu = fields.Boolean(default=True, string='Show in Print / Action Menu')
    view_id = fields.Many2one('ir.ui.view', readonly=True, copy=False, ondelete='set null')
    report_action_id = fields.Many2one('ir.actions.report', readonly=True, copy=False, ondelete='set null')
    server_action_id = fields.Many2one('ir.actions.server', readonly=True, copy=False, ondelete='set null')
    generated_arch = fields.Text(compute='_compute_generated_arch', string='Generated QWeb')
    sample_res_id = fields.Integer(string='Preview Record ID')
    sample_record_name = fields.Char(compute='_compute_sample_record_name')

    # Scheduling
    schedule_active = fields.Boolean(string='Email on a Schedule', tracking=True)
    schedule_interval = fields.Selection([('daily', 'Daily'), ('weekly', 'Weekly'), ('monthly', 'Monthly')],
                                         default='weekly')
    schedule_next_date = fields.Date(string='Next Send Date', default=fields.Date.context_today)
    schedule_domain = fields.Char(string='Records to Include', default='[]',
                                  help='Domain of the records to print, e.g. [("state", "=", "sale")]')
    schedule_limit = fields.Integer(default=50, string='Max Records')
    schedule_partner_ids = fields.Many2many('res.partner', string='Recipients')
    schedule_email_to = fields.Char(string='Extra Emails', help='Comma separated email addresses.')
    schedule_last_sent = fields.Datetime(readonly=True, copy=False)

    _check_label_size = models.Constraint(
        'CHECK(label_width_mm >= 0 AND label_height_mm >= 0)', 'Label size must be positive.')

    # ------------------------------------------------------------------
    # Computes & constraints
    # ------------------------------------------------------------------
    @api.depends('element_ids', 'version_ids')
    def _compute_counts(self):
        for tpl in self:
            tpl.element_count = len(tpl.element_ids)
            tpl.version_count = len(tpl.version_ids)

    @api.depends('view_id')
    def _compute_generated_arch(self):
        for tpl in self:
            tpl.generated_arch = tpl.sudo().view_id.arch_db or False

    @api.depends('sample_res_id', 'model_name')
    def _compute_sample_record_name(self):
        for tpl in self:
            record = tpl._zrs_sample_record()
            tpl.sample_record_name = record.display_name if record else False

    @api.constrains('primary_color', 'secondary_color', 'text_color')
    def _check_colors(self):
        for tpl in self:
            T.check_color(tpl.primary_color, _('Primary colour'), self.env)
            T.check_color(tpl.secondary_color, _('Secondary colour'), self.env)
            T.check_color(tpl.text_color, _('Text colour'), self.env)

    @api.constrains('filename_pattern', 'model_id')
    def _check_filename_pattern(self):
        for tpl in self:
            for path in T.placeholders(tpl.filename_pattern):
                T.resolve_path(self.env, tpl.model_name, path)

    @api.constrains('schedule_domain', 'model_id')
    def _check_schedule_domain(self):
        for tpl in self:
            if tpl.model_name and tpl.schedule_domain:
                T.parse_domain(self.env, tpl.model_name, tpl.schedule_domain)

    @api.onchange('report_kind')
    def _onchange_report_kind(self):
        if self.report_kind == 'label':
            self.layout = 'clean'

    # ------------------------------------------------------------------
    # ORM
    # ------------------------------------------------------------------
    @api.model_create_multi
    def create(self, vals_list):
        templates = super().create(vals_list)
        if not self.env.context.get('zrs_no_sync'):
            templates._zrs_sync()
        return templates

    def write(self, vals):
        res = super().write(vals)
        sync_fields = set(TEMPLATE_JSON_FIELDS) | {'model_id', 'paperformat_id', 'add_to_print_menu', 'state',
                                                   'active', 'element_ids'}
        if not self.env.context.get('zrs_no_sync') and sync_fields & set(vals):
            self._zrs_sync()
        return res

    def unlink(self):
        actions = self.mapped('report_action_id')
        servers = self.mapped('server_action_id')
        views = self.mapped('view_id')
        papers = self.mapped('own_paperformat_id')
        res = super().unlink()
        actions.sudo().unlink()
        servers.sudo().unlink()
        views.sudo().unlink()
        papers.sudo().filtered(lambda p: not self.env['ir.actions.report'].sudo().search_count(
            [('paperformat_id', '=', p.id)])).unlink()
        return res

    def copy_data(self, default=None):
        vals_list = super().copy_data(default=default)
        for tpl, vals in zip(self, vals_list):
            if not (default or {}).get('name'):
                vals['name'] = _('%s (copy)', tpl.name)
        return vals_list

    # ------------------------------------------------------------------
    # Report generation
    # ------------------------------------------------------------------
    def _zrs_key(self):
        self.ensure_one()
        return '%s%s' % (KEY_PREFIX, self.id)

    def _zrs_check_designer(self):
        if not self.env.su and not self.env.user.has_group('zivoit_report_studio.group_zrs_designer'):
            raise AccessError(_('Only Report Studio designers can change report templates.'))

    def _zrs_print_report_name(self):
        self.ensure_one()
        pattern = self.filename_pattern or self.name or 'Report'
        parts = []
        for kind, value in T.split_placeholders(pattern):
            if kind == 'text':
                parts.append(repr(value))
            else:
                T.resolve_path(self.env, self.model_name, value)
                parts.append("str(%s or '')" % T.path_expr('object', value))
        return ' + '.join(parts) if parts else repr('Report')

    def _zrs_paperformat(self):
        self.ensure_one()
        Paper = self.env['report.paperformat'].sudo()
        if self.report_kind == 'label':
            if self.label_layout == 'roll':
                vals = {
                    'format': 'custom', 'page_width': int(round(self.label_width_mm or 63.5)),
                    'page_height': int(round(self.label_height_mm or 38.1)), 'orientation': 'Portrait',
                    'margin_top': 0, 'margin_bottom': 0, 'margin_left': 0, 'margin_right': 0,
                    'header_spacing': 0, 'header_line': False, 'dpi': 96, 'disable_shrinking': True,
                }
            else:
                vals = {
                    'format': 'A4', 'orientation': 'Portrait', 'margin_top': 8, 'margin_bottom': 8,
                    'margin_left': 5, 'margin_right': 5, 'header_spacing': 0, 'header_line': False,
                    'dpi': 96, 'disable_shrinking': True,
                }
        elif self.orientation == 'landscape' or self.layout == 'clean':
            base = self.paperformat_id or self.env.company.paperformat_id or self.env.ref(
                'base.paperformat_euro', raise_if_not_found=False)
            vals = {
                'format': base.format if base else 'A4',
                'page_width': base.page_width if base else 0,
                'page_height': base.page_height if base else 0,
                'orientation': 'Landscape' if self.orientation == 'landscape' else 'Portrait',
                'margin_top': (base.margin_top if base else 40) if self.layout != 'clean' else 10,
                'margin_bottom': (base.margin_bottom if base else 32) if self.layout != 'clean' else 10,
                'margin_left': base.margin_left if base else 7,
                'margin_right': base.margin_right if base else 7,
                'header_spacing': (base.header_spacing if base else 35) if self.layout != 'clean' else 0,
                'header_line': False, 'dpi': base.dpi if base else 90,
            }
        else:
            own = self.own_paperformat_id
            if own:
                self.with_context(zrs_no_sync=True).sudo().own_paperformat_id = False
                if self.report_action_id:
                    self.report_action_id.sudo().paperformat_id = self.paperformat_id
                if not self.env['ir.actions.report'].sudo().search_count([('paperformat_id', '=', own.id)]):
                    own.sudo().unlink()
            return self.paperformat_id
        vals['name'] = 'Report Studio: %s' % self.name
        if self.own_paperformat_id:
            self.own_paperformat_id.write(vals)
        else:
            paper = Paper.create(vals)
            self.with_context(zrs_no_sync=True).sudo().own_paperformat_id = paper
        return self.own_paperformat_id

    def _zrs_build_arch(self):
        self.ensure_one()
        return QwebBuilder(self).build(self._zrs_key())

    def _zrs_sync(self):
        """Create or update the QWeb view and the report / server action of each template.

        Runs with superuser rights on the technical records: the arch is built only from
        validated pieces (see zrs_tools), so designers never write raw QWeb.
        """
        for tpl in self.sudo().with_context(zrs_no_sync=True):
            if not tpl.model_id:
                continue
            arch = tpl._zrs_build_arch()
            key = tpl._zrs_key()
            if tpl.view_id:
                if tpl.view_id.arch_db != arch:
                    tpl.view_id.write({'arch_db': arch, 'name': 'Report Studio: %s' % tpl.name})
            else:
                tpl.view_id = self.env['ir.ui.view'].sudo().create({
                    'name': 'Report Studio: %s' % tpl.name, 'type': 'qweb', 'key': key, 'arch_db': arch})
            binding = tpl.model_id.id if (tpl.state == 'published' and tpl.add_to_print_menu and tpl.active) else False
            paper = tpl._zrs_paperformat()
            report_vals = {
                'name': tpl.name,
                'model': tpl.model_name,
                'report_type': 'qweb-pdf',
                'report_name': key,
                'report_file': key,
                'print_report_name': tpl._zrs_print_report_name(),
                'binding_model_id': binding if tpl.report_kind != 'excel' else False,
                'binding_type': 'report',
                'paperformat_id': paper.id if paper else False,
            }
            if tpl.report_action_id:
                tpl.report_action_id.write(report_vals)
            else:
                tpl.report_action_id = self.env['ir.actions.report'].sudo().create(report_vals)
            tpl._zrs_sync_server_action(binding if tpl.report_kind == 'excel' else False)

    @api.model
    def _zrs_request_resync(self):
        self.env['ir.config_parameter'].sudo().set_param('zivoit_report_studio.resync_needed', '1')
        return True

    def _register_hook(self):
        res = super()._register_hook()
        params = self.env['ir.config_parameter'].sudo()
        try:
            needed = params.get_param('zivoit_report_studio.resync_needed')
        except Exception:  # noqa: BLE001 - table may not exist yet during the very first install
            needed = False
        if needed:
            self._zrs_resync_all()
            params.set_param('zivoit_report_studio.resync_needed', False)
        return res

    @api.model
    def _zrs_resync_all(self):
        templates = self.with_context(active_test=False).sudo().search([])
        for tpl in templates:
            try:
                with self.env.cr.savepoint():
                    tpl._zrs_sync()
            except Exception:  # noqa: BLE001 - a template using a removed field must not block the upgrade
                _logger.warning('Report Studio: could not rebuild template %s', tpl.id, exc_info=True)
        return True

    def _zrs_sync_server_action(self, binding):
        self.ensure_one()
        Server = self.env['ir.actions.server'].sudo()
        if not binding:
            if self.server_action_id:
                self.server_action_id.binding_model_id = False
            return
        vals = {
            'name': _('%s (Excel)', self.name),
            'model_id': self.model_id.id,
            'state': 'code',
            'code': "action = env['zrs.template'].browse(%d).action_download_xlsx(records.ids)" % self.id,
            'binding_model_id': binding,
            'binding_type': 'action',
        }
        if self.server_action_id:
            self.server_action_id.write(vals)
        else:
            self.with_context(zrs_no_sync=True).sudo().server_action_id = Server.create(vals)

    # ------------------------------------------------------------------
    # Actions
    # ------------------------------------------------------------------
    def action_publish(self):
        self._zrs_check_designer()
        for tpl in self:
            if not tpl.element_ids:
                raise UserError(_('Add at least one element to "%s" before publishing.', tpl.name))
            tpl.with_context(zrs_no_sync=True).state = 'published'
            tpl._zrs_sync()
            tpl._zrs_create_version(_('Published'))
            tpl.message_post(body=_('Template published. It is now available in the Print menu of %s.',
                                    tpl.model_id.name))
        return True

    def action_unpublish(self):
        self._zrs_check_designer()
        self.write({'state': 'draft'})
        return True

    def action_open_designer(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.client',
            'tag': 'zrs_designer',
            'name': _('Designer: %s', self.name),
            'params': {'template_id': self.id},
            'context': {'active_id': self.id},
        }

    def _zrs_sample_record(self):
        self.ensure_one()
        if not self.model_name or self.model_name not in self.env:
            return self.env['res.partner'].browse()
        Model = self.env[self.model_name]
        if self.sample_res_id:
            record = Model.browse(self.sample_res_id).exists()
            if record and record.has_access('read'):
                return record
        try:
            return Model.search([], limit=1, order='id desc')
        except AccessError:
            return Model.browse()

    def action_preview(self):
        self.ensure_one()
        record = self._zrs_sample_record()
        if not record:
            raise UserError(_('There is no %s record to preview yet.', self.model_id.name))
        return {
            'type': 'ir.actions.act_url',
            'url': '/zivoit_report_studio/preview/%s?res_id=%s' % (self.id, record.id),
            'target': 'new',
        }

    def action_print_sample(self):
        self.ensure_one()
        record = self._zrs_sample_record()
        if not record:
            raise UserError(_('There is no %s record to print yet.', self.model_id.name))
        if self.report_kind == 'excel':
            return self.action_download_xlsx(record.ids)
        return self.report_action_id.report_action(record, config=False)

    def action_download_xlsx(self, res_ids=None):
        self.ensure_one()
        ids = ','.join(str(int(i)) for i in (res_ids or self._zrs_sample_record().ids))
        return {
            'type': 'ir.actions.act_url',
            'url': '/zivoit_report_studio/xlsx/%s?res_ids=%s' % (self.id, ids),
            'target': 'download' if self.env.context.get('zrs_download_target') else 'self',
        }

    def action_export_json(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_url',
            'url': '/zivoit_report_studio/export/%s' % self.id,
            'target': 'self',
        }

    def action_view_versions(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': _('Versions'),
            'res_model': 'zrs.template.version',
            'view_mode': 'list,form',
            'domain': [('template_id', '=', self.id)],
            'context': {'default_template_id': self.id},
        }

    def action_save_version(self):
        for tpl in self:
            tpl._zrs_create_version(_('Manual save'))
        return True

    def action_open_ai_wizard(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': _('Generate with AI'),
            'res_model': 'zrs.ai.wizard',
            'view_mode': 'form',
            'target': 'new',
            'context': {'default_template_id': self.id, 'default_model_id': self.model_id.id},
        }

    def render_xlsx(self, records):
        self.ensure_one()
        return XlsxBuilder(self).build(records)

    def render_html(self, res_ids):
        self.ensure_one()
        html, _fmt = self.env['ir.actions.report'].with_context(zrs_preview=True)._render_qweb_html(
            self.report_action_id, res_ids)
        return html

    # ------------------------------------------------------------------
    # Versions & JSON
    # ------------------------------------------------------------------
    def _zrs_create_version(self, note):
        self.ensure_one()
        return self.env['zrs.template.version'].sudo().create({
            'template_id': self.id,
            'name': note,
            'snapshot': json.dumps(self.export_json_dict(), indent=1),
        })

    def export_json_dict(self):
        self.ensure_one()
        data = {'zrs_version': JSON_VERSION, 'model': self.model_name}
        for name in TEMPLATE_JSON_FIELDS:
            data[name] = self[name]
        data['elements'] = [el._zrs_to_dict() for el in self.element_ids.sorted(lambda e: (e.sequence, e.id))]
        return data

    @api.model
    def _zrs_template_vals_from_dict(self, data):
        vals = {}
        for name in TEMPLATE_JSON_FIELDS:
            if name in data and data[name] not in (None,):
                field = self._fields[name]
                value = data[name]
                if field.type == 'selection':
                    allowed = [k for k, _v in field._description_selection(self.env)]
                    if value not in allowed:
                        continue
                if field.type == 'char' and name.endswith('color') and value and not T.COLOR_RE.match(str(value)):
                    continue
                vals[name] = value
        return vals

    def _zrs_load_dict(self, data, replace=True, strict=False):
        """Load template settings and elements from a dict (gallery, import, AI, version).

        :returns: list of warnings (dropped elements / fields)
        """
        self.ensure_one()
        warnings = []
        if not isinstance(data, dict):
            raise UserError(_('Invalid template data.'))
        if data.get('model') and data['model'] != self.model_name:
            raise UserError(_('This layout is for model %(src)s, the template uses %(dst)s.',
                              src=data['model'], dst=self.model_name))
        vals = self._zrs_template_vals_from_dict(data) if replace else {}
        vals.pop('name', None)
        commands = [(5, 0, 0)] if replace else []
        start = 0 if replace else (max(self.element_ids.mapped('sequence') or [0]) + 1)
        for index, el_data in enumerate(data.get('elements') or []):
            el_vals, el_warnings = self.env['zrs.element']._zrs_vals_from_dict(self.model_name, el_data)
            warnings += el_warnings
            if el_vals is None:
                if strict:
                    raise UserError('\n'.join(el_warnings))
                continue
            el_vals['sequence'] = start + index * 10
            commands.append((0, 0, el_vals))
        vals['element_ids'] = commands
        self.with_context(zrs_no_sync=True).write(vals)
        self._zrs_sync()
        if warnings:
            self.message_post(body=_('Some items were skipped while loading the layout:\n%s', '\n'.join(warnings)))
        return warnings

    @api.model
    def zrs_create_from_dict(self, data, name=None, extra_vals=None):
        model_name = data.get('model')
        model = self.env['ir.model']._get(model_name) if model_name else None
        if not model:
            raise UserError(_('Model %s is not installed in this database.', model_name))
        vals = {'name': name or data.get('name') or _('New Report'), 'model_id': model.id}
        vals.update(extra_vals or {})
        template = self.with_context(zrs_no_sync=True).create(vals)
        template._zrs_load_dict(data)
        return template

    # ------------------------------------------------------------------
    # Designer API (called from the OWL client action)
    # ------------------------------------------------------------------
    def designer_load(self):
        self.ensure_one()
        record = self._zrs_sample_record()
        data = self.export_json_dict()
        data.update({
            'id': self.id,
            'state': self.state,
            'model_label': self.model_id.name,
            'sample_res_id': record.id if record else False,
            'sample_record_name': record.display_name if record else False,
            'is_designer': self.env.user.has_group('zivoit_report_studio.group_zrs_designer'),
        })
        for el_data, el in zip(data['elements'], self.element_ids.sorted(lambda e: (e.sequence, e.id))):
            el_data['id'] = el.id
            el_data['table_model'] = el.table_model or False
        selections = self.env['zrs.element']._zrs_selection_options()
        for name in ('layout', 'orientation', 'font_family', 'label_layout', 'excel_mode', 'report_kind'):
            selections['tpl_' + name] = self._fields[name]._description_selection(self.env)
        data['selections'] = selections
        return data

    def designer_save(self, payload):
        self.ensure_one()
        self._zrs_check_designer()
        if not isinstance(payload, dict):
            raise UserError(_('Invalid designer payload.'))
        payload = dict(payload, model=self.model_name)
        if payload.get('name') and payload['name'] != self.name:
            self.with_context(zrs_no_sync=True).name = payload['name']
        warnings = self._zrs_load_dict(payload, replace=True, strict=True)
        if 'sample_res_id' in payload:
            self.with_context(zrs_no_sync=True).sample_res_id = T.safe_int(payload.get('sample_res_id'), 0)
        return {'warnings': warnings, 'template': self.designer_load()}

    def designer_sample_records(self, search=''):
        self.ensure_one()
        Model = self.env[self.model_name]
        domain = [('display_name', 'ilike', search)] if search else []
        try:
            records = Model.search(domain, limit=20, order='id desc')
        except Exception:  # noqa: BLE001 - some models do not support display_name search
            records = Model.search([], limit=20, order='id desc')
        return [{'id': r.id, 'name': r.display_name} for r in records]

    def designer_field_info(self, model_name, path):
        """Return the relation of a path (used to know the comodel of a table)."""
        field, _owner, _chain = T.resolve_path(self.env, model_name, path)
        return {'type': field.type, 'relation': field.comodel_name if field.type in T.RELATIONAL_TYPES else False,
                'string': field.string}

    # ------------------------------------------------------------------
    # Scheduled emails
    # ------------------------------------------------------------------
    def _zrs_next_date(self, date):
        delta = {'daily': relativedelta(days=1), 'weekly': relativedelta(weeks=1),
                 'monthly': relativedelta(months=1)}[self.schedule_interval or 'weekly']
        return date + delta

    def _zrs_send_scheduled(self):
        self.ensure_one()
        domain = T.parse_domain(self.env, self.model_name, self.schedule_domain)
        records = self.env[self.model_name].search(ast.literal_eval(domain) if domain else [],
                                                   limit=T.safe_int(self.schedule_limit, 50, 1, 1000))
        if not records:
            return False
        if self.report_kind == 'excel':
            content = self.render_xlsx(records)
            filename = '%s.xlsx' % self.name
            mimetype = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
        else:
            content, _fmt = self.env['ir.actions.report']._render_qweb_pdf(self.report_action_id, records.ids)
            filename = '%s.pdf' % self.name
            mimetype = 'application/pdf'
        attachment = self.env['ir.attachment'].create({
            'name': filename, 'datas': base64.b64encode(content), 'mimetype': mimetype,
            'res_model': self._name, 'res_id': self.id,
        })
        emails = [p.email_formatted for p in self.schedule_partner_ids if p.email]
        emails += [e.strip() for e in (self.schedule_email_to or '').split(',') if e.strip()]
        if not emails:
            return False
        mail = self.env['mail.mail'].sudo().create({
            'subject': _('%(name)s - %(date)s', name=self.name, date=fields.Date.context_today(self)),
            'body_html': _('<p>Please find attached the scheduled report <b>%(name)s</b> '
                           '(%(count)s records).</p><p>-- Sent by ZivoIT Report Studio</p>',
                           name=self.name, count=len(records)),
            'email_to': ','.join(emails),
            'email_from': self.env.company.email_formatted or self.env.user.email_formatted,
            'attachment_ids': [(4, attachment.id)],
            'auto_delete': True,
        })
        return mail

    @api.model
    def _cron_send_scheduled_reports(self):
        today = fields.Date.context_today(self)
        templates = self.search([('schedule_active', '=', True), ('schedule_next_date', '<=', today),
                                 ('report_kind', 'in', ('pdf', 'excel'))])
        for tpl in templates:
            try:
                with self.env.cr.savepoint():
                    tpl._zrs_send_scheduled()
                    tpl.with_context(zrs_no_sync=True).write({
                        'schedule_next_date': tpl._zrs_next_date(max(tpl.schedule_next_date or today, today)),
                        'schedule_last_sent': fields.Datetime.now(),
                    })
            except Exception:  # noqa: BLE001 - one broken template must not block the others
                _logger.exception('Report Studio: scheduled report %s failed', tpl.id)
        return True
