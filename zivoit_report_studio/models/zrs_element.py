# -*- coding: utf-8 -*-
from odoo import _, api, fields, models
from odoo.exceptions import ValidationError

from . import zrs_tools as T

ELEMENT_TYPES = [
    ('heading', 'Heading'),
    ('text', 'Text'),
    ('field', 'Field'),
    ('fields_block', 'Fields Block / Totals'),
    ('table', 'Lines Table'),
    ('address', 'Address Block'),
    ('image', 'Image / Logo'),
    ('barcode', 'Barcode / QR Code'),
    ('signature', 'Signature'),
    ('html', 'Terms / Rich Text'),
    ('separator', 'Separator'),
    ('spacer', 'Spacer'),
    ('page_break', 'Page Break'),
]

ELEMENT_JSON_FIELDS = [
    'element_type', 'name', 'col_span', 'align', 'font_size', 'bold', 'italic', 'text_color', 'bg_color',
    'padding', 'margin_top', 'border', 'condition_domain', 'content', 'content_html', 'heading_level',
    'field_path', 'label', 'label_position', 'block_style', 'block_columns', 'table_style', 'show_header',
    'show_row_number', 'handle_sections', 'line_domain', 'total_label', 'image', 'image_height',
    'barcode_type', 'barcode_width', 'barcode_height', 'barcode_human', 'addr_show_phone',
    'addr_show_email', 'addr_show_vat',
]
LINE_JSON_FIELDS = ['label', 'field_path', 'width', 'align', 'sum_total']


class ZrsElement(models.Model):
    _name = 'zrs.element'
    _description = 'Report Studio Element'
    _order = 'sequence, id'

    template_id = fields.Many2one('zrs.template', required=True, ondelete='cascade', index=True)
    model_name = fields.Char(related='template_id.model_name')
    sequence = fields.Integer(default=10)
    element_type = fields.Selection(ELEMENT_TYPES, required=True, default='text')
    name = fields.Char(string='Note', help='Internal note shown in the designer.')
    summary = fields.Char(compute='_compute_summary')

    # common style
    col_span = fields.Selection([
        ('12', 'Full width'), ('9', '3/4'), ('8', '2/3'), ('6', '1/2'), ('4', '1/3'), ('3', '1/4'),
    ], default='12', required=True, string='Width')
    align = fields.Selection([('left', 'Left'), ('center', 'Center'), ('right', 'Right'),
                              ('justify', 'Justify')], default='left')
    font_size = fields.Integer(string='Font Size (px)', help='0 = template default')
    bold = fields.Boolean()
    italic = fields.Boolean()
    text_color = fields.Char()
    bg_color = fields.Char(string='Background')
    padding = fields.Integer()
    margin_top = fields.Integer()
    border = fields.Boolean()
    condition_domain = fields.Char(
        string='Show Only When', default='[]',
        help="Domain on the document. The block is printed only when the document matches, "
             "e.g. [('state', '=', 'sale')] or [('partner_id.country_id.code', '=', 'IN')].")

    # content
    content = fields.Text(help='Text. Insert values with placeholders, e.g. Order {{name}} for {{partner_id.name}}')
    content_html = fields.Html(string='Rich Text', sanitize=True)
    heading_level = fields.Selection([('h1', 'H1'), ('h2', 'H2'), ('h3', 'H3'), ('h4', 'H4'), ('h5', 'H5')],
                                     default='h2')
    field_path = fields.Char(help='Dotted field path, e.g. partner_id.name')
    label = fields.Char()
    label_position = fields.Selection([('inline', 'Inline'), ('above', 'Above'), ('none', 'Hidden')],
                                      default='inline')
    line_ids = fields.One2many('zrs.element.line', 'element_id', string='Columns / Rows', copy=True)

    # fields block
    block_style = fields.Selection([('list', 'Label / value list'), ('grid', 'Grid of boxes'),
                                    ('totals', 'Totals (right aligned)')], default='list')
    block_columns = fields.Integer(default=3)

    # table
    table_style = fields.Selection([('striped', 'Striped'), ('bordered', 'Bordered'), ('minimal', 'Minimal')],
                                   default='striped')
    table_model = fields.Char(compute='_compute_table_model', string='Line Model')
    show_header = fields.Boolean(default=True)
    show_row_number = fields.Boolean(string='Row Numbers')
    handle_sections = fields.Boolean(default=True, string='Show Sections & Notes')
    line_domain = fields.Char(string='Filter Lines', default='[]')
    total_label = fields.Char(default='Total')

    # image / barcode
    image = fields.Binary(attachment=True)
    image_height = fields.Integer(string='Height (px)', default=60)
    barcode_type = fields.Selection([
        ('Code128', 'Code 128'), ('EAN13', 'EAN-13'), ('EAN8', 'EAN-8'), ('UPCA', 'UPC-A'),
        ('Standard39', 'Code 39'), ('QR', 'QR Code'),
    ], default='Code128')
    barcode_width = fields.Integer(default=600)
    barcode_height = fields.Integer(default=150)
    barcode_human = fields.Boolean(string='Human Readable', default=True)

    # address
    addr_show_phone = fields.Boolean(string='Phone', default=True)
    addr_show_email = fields.Boolean(string='Email', default=True)
    addr_show_vat = fields.Boolean(string='Tax ID')

    # ------------------------------------------------------------------
    @api.depends('field_path', 'element_type', 'template_id.model_name')
    def _compute_table_model(self):
        for el in self:
            el.table_model = False
            if el.element_type == 'table' and el.field_path and el.template_id.model_name:
                try:
                    field, _o, _c = T.resolve_path(self.env, el.template_id.model_name, el.field_path)
                    if field.type in T.X2MANY_TYPES:
                        el.table_model = field.comodel_name
                except ValidationError:
                    pass

    @api.depends('element_type', 'content', 'field_path', 'line_ids')
    def _compute_summary(self):
        labels = dict(ELEMENT_TYPES)
        for el in self:
            detail = el.name or (el.content or '').split('\n')[0][:60] or el.field_path or ''
            if el.element_type in ('table', 'fields_block'):
                detail = '%s (%s)' % (el.field_path or ', '.join(el.line_ids.mapped('label'))[:60],
                                      len(el.line_ids))
            el.summary = '%s%s' % (labels.get(el.element_type, ''), (': ' + detail) if detail else '')

    @api.constrains('field_path', 'element_type', 'content', 'condition_domain', 'line_domain',
                    'text_color', 'bg_color')
    def _check_element(self):
        for el in self:
            model = el.template_id.model_name
            if not model:
                continue
            T.check_color(el.text_color, _('Text colour'), self.env)
            T.check_color(el.bg_color, _('Background colour'), self.env)
            T.parse_domain(self.env, model, el.condition_domain)
            for path in T.placeholders(el.content):
                T.resolve_path(self.env, model, path)
            if el.field_path:
                field, _o, _c = T.resolve_path(self.env, model, el.field_path)
                if el.element_type == 'table' and field.type not in T.X2MANY_TYPES:
                    raise ValidationError(_('A lines table needs a one2many / many2many field, '
                                            '%s is not one.', el.field_path))
                if el.element_type == 'address' and field.type != 'many2one':
                    raise ValidationError(_('An address block needs a contact (many2one) field.'))
                if el.element_type == 'image' and field.type not in T.BINARY_TYPES:
                    raise ValidationError(_('An image block needs an image field, %s is not one.', el.field_path))
            elif el.element_type in ('table', 'address', 'barcode', 'field'):
                raise ValidationError(_('Element "%s" needs a field.', dict(ELEMENT_TYPES)[el.element_type]))
            if el.element_type == 'table':
                T.parse_domain(self.env, el.table_model, el.line_domain)

    # ------------------------------------------------------------------
    @api.model_create_multi
    def create(self, vals_list):
        elements = super().create(vals_list)
        if not self.env.context.get('zrs_no_sync'):
            elements.mapped('template_id')._zrs_sync()
        return elements

    def write(self, vals):
        res = super().write(vals)
        if not self.env.context.get('zrs_no_sync'):
            self.mapped('template_id')._zrs_sync()
        return res

    def unlink(self):
        templates = self.mapped('template_id')
        res = super().unlink()
        if not self.env.context.get('zrs_no_sync'):
            templates.exists()._zrs_sync()
        return res

    # ------------------------------------------------------------------
    def _zrs_to_dict(self):
        self.ensure_one()
        data = {}
        for name in ELEMENT_JSON_FIELDS:
            value = self[name]
            if name == 'image':
                value = value.decode() if isinstance(value, bytes) else (value or False)
            data[name] = value
        data['type'] = data.pop('element_type')
        data['col_span'] = int(self.col_span or 12)
        data['lines'] = [{n: line[n] for n in LINE_JSON_FIELDS} for line in self.line_ids.sorted('sequence')]
        return data

    @api.model
    def _zrs_selection_options(self):
        options = {}
        for name in ELEMENT_JSON_FIELDS + ['col_span']:
            field = self._fields[name]
            if field.type == 'selection':
                options[name] = field._description_selection(self.env)
        options['line_align'] = self.env['zrs.element.line']._fields['align']._description_selection(self.env)
        return options

    @api.model
    def _zrs_vals_from_dict(self, model_name, data):
        """Convert a dict to create values. Invalid paths are dropped (with a warning).

        :returns: (vals or None, warnings)
        """
        warnings = []
        if not isinstance(data, dict):
            return None, [_('Ignored an invalid element.')]
        etype = data.get('type') or data.get('element_type')
        if etype not in dict(ELEMENT_TYPES):
            return None, [_('Ignored unknown element type %s.', etype)]
        vals = {'element_type': etype}
        for name in ELEMENT_JSON_FIELDS:
            if name == 'element_type' or name not in data:
                continue
            field = self._fields[name]
            value = data[name]
            if value is None:
                continue
            if field.type == 'selection':
                value = str(value) if name == 'col_span' else value
                if name == 'col_span' and value not in dict(field._description_selection(self.env)):
                    value = min(['12', '9', '8', '6', '4', '3'], key=lambda v: abs(int(v) - T.safe_int(value, 12)))
                if value not in dict(field._description_selection(self.env)):
                    continue
            elif field.type == 'integer':
                value = T.safe_int(value, 0)
            elif field.type == 'float':
                try:
                    value = float(value)
                except (TypeError, ValueError):
                    continue
            elif field.type == 'boolean':
                value = bool(value)
            elif field.type in ('char', 'text', 'html'):
                value = value if isinstance(value, str) else (False if value is False else str(value))
            if name in ('text_color', 'bg_color') and value and not T.COLOR_RE.match(value):
                warnings.append(_('Ignored invalid colour %s.', value))
                continue
            vals[name] = value
        # validate paths
        path = vals.get('field_path')
        if path:
            try:
                field, _o, _c = T.resolve_path(self.env, model_name, path)
            except ValidationError as e:
                warnings.append(str(e.args[0]))
                return None, warnings
            if etype == 'table' and field.type not in T.X2MANY_TYPES:
                warnings.append(_('Ignored table on %s (not a list of lines).', path))
                return None, warnings
            if etype == 'address' and field.type != 'many2one':
                warnings.append(_('Ignored address block on %s.', path))
                return None, warnings
            if etype == 'image' and field.type not in T.BINARY_TYPES:
                warnings.append(_('Ignored image on %s (not an image field).', path))
                return None, warnings
        elif etype in ('table', 'address', 'barcode', 'field'):
            warnings.append(_('Ignored %s without field.', etype))
            return None, warnings
        for text_path in T.placeholders(vals.get('content')):
            if not T.is_valid_path(self.env, model_name, text_path):
                warnings.append(_('Removed unknown placeholder {{%s}}.', text_path))
                vals['content'] = vals['content'].replace('{{%s}}' % text_path, '').replace(
                    '{{ %s }}' % text_path, '')
        for domain_field, domain_model in (('condition_domain', model_name), ('line_domain', None)):
            if vals.get(domain_field):
                target = domain_model
                if domain_field == 'line_domain':
                    target = T.resolve_path(self.env, model_name, path)[0].comodel_name \
                        if (etype == 'table' and path) else None
                try:
                    if target:
                        T.parse_domain(self.env, target, vals[domain_field])
                except ValidationError as e:
                    warnings.append(str(e.args[0]))
                    vals[domain_field] = '[]'
        line_model = None
        if etype == 'table':
            line_model = T.resolve_path(self.env, model_name, path)[0].comodel_name
        elif etype == 'fields_block':
            line_model = model_name
        lines = []
        for seq, line in enumerate(data.get('lines') or []):
            if not isinstance(line, dict) or not line.get('field_path') or not line_model:
                continue
            if not T.is_valid_path(self.env, line_model, line['field_path']):
                warnings.append(_('Removed unknown field %(path)s from %(model)s.', path=line['field_path'],
                                  model=line_model))
                continue
            align = line.get('align') if line.get('align') in ('left', 'center', 'right') else False
            lines.append((0, 0, {
                'sequence': seq * 10,
                'label': line.get('label') or False,
                'field_path': line['field_path'],
                'width': T.safe_int(line.get('width'), 0, 0, 100),
                'align': align,
                'sum_total': bool(line.get('sum_total')),
            }))
        if etype in ('table', 'fields_block'):
            if not lines:
                warnings.append(_('Ignored %s without valid columns.', etype))
                return None, warnings
            vals['line_ids'] = lines
        return vals, warnings


class ZrsElementLine(models.Model):
    _name = 'zrs.element.line'
    _description = 'Report Studio Table Column / Block Row'
    _order = 'sequence, id'

    element_id = fields.Many2one('zrs.element', required=True, ondelete='cascade', index=True)
    sequence = fields.Integer(default=10)
    label = fields.Char()
    field_path = fields.Char(required=True)
    width = fields.Integer(string='Width (%)')
    align = fields.Selection([('left', 'Left'), ('center', 'Center'), ('right', 'Right')])
    sum_total = fields.Boolean(string='Sum')
    target_model = fields.Char(compute='_compute_target_model')

    @api.depends('element_id.element_type', 'element_id.table_model', 'element_id.template_id.model_name')
    def _compute_target_model(self):
        for line in self:
            el = line.element_id
            line.target_model = el.table_model if el.element_type == 'table' else el.template_id.model_name

    @api.constrains('field_path')
    def _check_field_path(self):
        for line in self:
            if line.target_model:
                T.resolve_path(self.env, line.target_model, line.field_path)

    @api.model_create_multi
    def create(self, vals_list):
        lines = super().create(vals_list)
        if not self.env.context.get('zrs_no_sync'):
            lines.mapped('element_id.template_id')._zrs_sync()
        return lines

    def write(self, vals):
        res = super().write(vals)
        if not self.env.context.get('zrs_no_sync'):
            self.mapped('element_id.template_id')._zrs_sync()
        return res

    def unlink(self):
        templates = self.mapped('element_id.template_id')
        res = super().unlink()
        if not self.env.context.get('zrs_no_sync'):
            templates.exists()._zrs_sync()
        return res
