# -*- coding: utf-8 -*-
"""Compile a ``zrs.template`` (and its elements) into a QWeb report template.

The arch is built with lxml so every piece of user text is an escaped text node. The only
python expressions written into the template are produced here from validated field paths,
parsed domains and integers (see ``zrs_tools``).
"""
import base64
from html import escape

from lxml import etree, html as lxml_html

from odoo.tools import html_sanitize
from odoo.tools.mimetypes import guess_mimetype

from . import zrs_tools as T

ALIGN = {'left': 'left', 'center': 'center', 'right': 'right', 'justify': 'justify'}
FONT_FAMILIES = {
    'default': '',
    'sans': "'Helvetica Neue', Helvetica, Arial, sans-serif",
    'lato': "Lato, 'Helvetica Neue', Arial, sans-serif",
    'roboto': "Roboto, Arial, sans-serif",
    'opensans': "'Open Sans', Arial, sans-serif",
    'serif': "Georgia, 'Times New Roman', Times, serif",
    'mono': "'DejaVu Sans Mono', 'Courier New', monospace",
}


def _esc(text):
    """QWeb outputs the static text of a template as markup, so user text is escaped once
    more here: it is then shown literally and can never become HTML or a directive."""
    return escape(text, quote=False) if text else text


def _sub(parent, tag, attrib=None, text=None, raw=False):
    node = etree.SubElement(parent, tag)
    for key, value in (attrib or {}).items():
        if value is not None:
            node.set(key, str(value))
    if text:
        node.text = text if raw else _esc(text)
    return node


def _append_text(parent, text):
    """Append (escaped) text at the end of ``parent`` (after the last child, if any)."""
    if not text:
        return
    text = _esc(text)
    if len(parent):
        last = parent[-1]
        last.tail = (last.tail or '') + text
    else:
        parent.text = (parent.text or '') + text


class QwebBuilder:
    def __init__(self, template):
        self.template = template
        self.env = template.env
        self.model_name = template.model_name
        self.uid = template.id
        self.primary = template.primary_color or '#1F3B73'
        self.secondary = template.secondary_color or '#EAF0FA'

    # ------------------------------------------------------------------
    # Value helpers
    # ------------------------------------------------------------------
    def _value_node(self, parent, var, model_name, path, options=None, tag='span'):
        """Render the value of ``var.path`` inside ``parent``."""
        field, owner, chain = T.resolve_path(self.env, model_name, path)
        expr = T.path_expr(var, path)
        guard = T.parent_expr(var, path) if len(chain) > 1 else None
        if field.type in T.X2MANY_TYPES:
            node = _sub(parent, tag, {'t-out': "', '.join(%s.mapped('display_name'))" % expr})
        elif field.type in T.BINARY_TYPES:
            node = _sub(parent, 'img', {
                't-if': expr,
                't-att-src': 'image_data_uri(%s)' % expr,
                'style': 'max-height: %spx; max-width: 100%%;' % ((options or {}).get('max_height') or 80),
            })
            return node
        elif field.type == 'boolean':
            node = _sub(parent, tag, {'t-out': "'%s' if %s else '%s'" % ('Yes', expr, 'No')})
        else:
            node = _sub(parent, tag, {'t-field': expr})
            if field.type == 'many2one' and field.comodel_name == 'res.partner' and (options or {}).get('contact'):
                node.set('t-options', "{'widget': 'contact', 'fields': ['name'], 'no_marker': True}")
        if guard:
            node.set('t-if', guard)
        return node

    def _tokens_into(self, parent, var, model_name, text):
        """Write a text with {{ placeholders }} into parent. Newlines become <br/>."""
        for kind, value in T.split_placeholders(text or ''):
            if kind == 'text':
                parts = value.split('\n')
                for index, part in enumerate(parts):
                    if index:
                        _sub(parent, 'br')
                    _append_text(parent, part)
            else:
                self._value_node(parent, var, model_name, value)

    def _style(self, el, extra=''):
        styles = []
        if el.align and el.align in ALIGN:
            styles.append('text-align: %s' % ALIGN[el.align])
        if el.font_size:
            styles.append('font-size: %spx' % T.safe_int(el.font_size, 0, 6, 72))
        if el.bold:
            styles.append('font-weight: bold')
        if el.italic:
            styles.append('font-style: italic')
        if el.text_color:
            styles.append('color: %s' % T.check_color(el.text_color, 'Text colour', self.env))
        if el.bg_color:
            styles.append('background-color: %s' % T.check_color(el.bg_color, 'Background colour', self.env))
        if el.padding:
            styles.append('padding: %spx' % T.safe_int(el.padding, 0, 0, 60))
        if el.margin_top:
            styles.append('margin-top: %spx' % T.safe_int(el.margin_top, 0, 0, 200))
        if el.border:
            styles.append('border: 1px solid %s' % self.primary)
        if extra:
            styles.append(extra)
        return '; '.join(styles)

    # ------------------------------------------------------------------
    # Elements
    # ------------------------------------------------------------------
    def render_element(self, parent, el, var='o', model_name=None):
        model_name = model_name or self.model_name
        wrapper = _sub(parent, 'div', {
            'class': 'zrs-el zrs-el-%s' % el.element_type,
            'style': self._style(el) or None,
        })
        domain = T.parse_domain(self.env, model_name, el.condition_domain)
        if domain:
            wrapper.set('t-if', '%s.filtered_domain(%s)' % (var, domain))
        method = getattr(self, '_render_%s' % el.element_type, None)
        if method:
            method(wrapper, el, var, model_name)
        return wrapper

    def _render_heading(self, wrapper, el, var, model_name):
        level = el.heading_level if el.heading_level in ('h1', 'h2', 'h3', 'h4', 'h5') else 'h2'
        color = T.check_color(el.text_color, 'Text colour', self.env) if el.text_color else self.primary
        node = _sub(wrapper, level, {'class': 'zrs-heading', 'style': 'color: %s' % color})
        self._tokens_into(node, var, model_name, el.content or '')

    def _render_text(self, wrapper, el, var, model_name):
        node = _sub(wrapper, 'div', {'class': 'zrs-text'})
        self._tokens_into(node, var, model_name, el.content or '')

    def _render_field(self, wrapper, el, var, model_name):
        if not el.field_path:
            return
        field, _owner, _chain = T.resolve_path(self.env, model_name, el.field_path)
        label = el.label if el.label else field.string
        position = el.label_position or 'inline'
        if position == 'above':
            _sub(wrapper, 'div', {'class': 'zrs-label zrs-label-above'}, label)
            box = _sub(wrapper, 'div', {'class': 'zrs-value'})
        elif position == 'inline':
            box = _sub(wrapper, 'div', {'class': 'zrs-value'})
            _sub(box, 'strong', {'class': 'zrs-label'}, '%s: ' % label)
        else:
            box = _sub(wrapper, 'div', {'class': 'zrs-value'})
        self._value_node(box, var, model_name, el.field_path, {'max_height': el.image_height})

    def _render_fields_block(self, wrapper, el, var, model_name):
        lines = el.line_ids.sorted('sequence')
        if not lines:
            return
        style = el.block_style or 'list'
        if style == 'grid':
            cols = T.safe_int(el.block_columns, 3, 1, 6)
            table = _sub(wrapper, 'table', {'class': 'zrs-grid', 'style': 'width: 100%;'})
            row = None
            for index, line in enumerate(lines):
                if index % cols == 0:
                    row = _sub(table, 'tr')
                cell = _sub(row, 'td', {'style': 'width: %s%%; vertical-align: top;' % (100 // cols)})
                field, _o, _c = T.resolve_path(self.env, model_name, line.field_path)
                _sub(cell, 'div', {'class': 'zrs-label zrs-label-above',
                                   'style': 'color: %s' % self.primary}, line.label or field.string)
                value = _sub(cell, 'div', {'class': 'zrs-value'})
                self._value_node(value, var, model_name, line.field_path)
            return
        totals = style == 'totals'
        table = _sub(wrapper, 'table', {
            'class': 'zrs-kv %s' % ('zrs-totals' if totals else 'zrs-list'),
            'style': 'width: 100%%;%s' % (' margin-left: auto;' if totals else ''),
        })
        tbody = _sub(table, 'tbody')
        count = len(lines)
        for index, line in enumerate(lines):
            field, _o, _c = T.resolve_path(self.env, model_name, line.field_path)
            last = totals and index == count - 1
            tr = _sub(tbody, 'tr', {'class': 'zrs-total-final' if last else None,
                                    'style': ('border-top: 2px solid %s; color: %s; font-weight: bold;'
                                              % (self.primary, self.primary)) if last else None})
            _sub(tr, 'td', {'class': 'zrs-label', 'style': 'padding: 2px 6px;'
                            + (' text-align: right;' if totals else ' font-weight: bold;')},
                 line.label or field.string)
            td = _sub(tr, 'td', {'class': 'zrs-value', 'style': 'padding: 2px 6px; text-align: %s;'
                                 % ('right' if totals or field.type in T.NUMERIC_TYPES else 'left')})
            self._value_node(td, var, model_name, line.field_path)

    def _render_table(self, wrapper, el, var, model_name):
        if not el.field_path:
            return
        field, _owner, _chain = T.resolve_path(self.env, model_name, el.field_path)
        if field.type not in T.X2MANY_TYPES:
            return
        comodel = field.comodel_name
        columns = el.line_ids.sorted('sequence')
        if not columns:
            return
        lines_var = 'zrs_lines_%s' % el.id
        line_var = 'zrs_line_%s' % el.id
        lines_expr = T.path_expr(var, el.field_path)
        line_domain = T.parse_domain(self.env, comodel, el.line_domain)
        if line_domain:
            lines_expr = '%s.filtered_domain(%s)' % (lines_expr, line_domain)
        _sub(wrapper, 't', {'t-set': lines_var, 't-value': lines_expr})
        table = _sub(wrapper, 'table', {
            'class': 'table table-sm zrs-table zrs-table-%s' % (el.table_style or 'striped'),
            'style': 'width: 100%;',
        })
        has_sections = 'display_type' in self.env[comodel]._fields and el.handle_sections
        ncols = len(columns) + (1 if el.show_row_number else 0)
        if el.show_header:
            thead = _sub(table, 'thead')
            tr = _sub(thead, 'tr')
            if el.show_row_number:
                _sub(tr, 'th', {'style': 'width: 4%; text-align: center;'}, '#')
            for col in columns:
                cfield, _o, _c = T.resolve_path(self.env, comodel, col.field_path)
                style = 'text-align: %s;' % (col.align or ('right' if cfield.type in T.NUMERIC_TYPES else 'left'))
                if col.width:
                    style += ' width: %s%%;' % T.safe_int(col.width, 0, 1, 100)
                _sub(tr, 'th', {'style': style}, col.label or cfield.string)
        tbody = _sub(table, 'tbody')
        loop = _sub(tbody, 't', {'t-foreach': lines_var, 't-as': line_var})
        if has_sections:
            section = _sub(loop, 'tr', {
                't-if': "%s.display_type in ('line_section', 'line_subsection')" % line_var,
                'class': 'zrs-section-row',
                'style': 'background-color: %s; font-weight: bold;' % self.secondary,
            })
            td = _sub(section, 'td', {'colspan': str(ncols)})
            _sub(td, 'span', {'t-field': '%s.name' % line_var})
            note = _sub(loop, 'tr', {'t-elif': "%s.display_type == 'line_note'" % line_var,
                                     'class': 'zrs-note-row'})
            td = _sub(note, 'td', {'colspan': str(ncols), 'style': 'font-style: italic;'})
            _sub(td, 'span', {'t-field': '%s.name' % line_var})
            row = _sub(loop, 'tr', {'t-else': ''})
        else:
            row = _sub(loop, 'tr')
        if el.show_row_number:
            _sub(row, 'td', {'style': 'text-align: center;', 't-out': '%s_index + 1' % line_var})
        for col in columns:
            cfield, _o, _c = T.resolve_path(self.env, comodel, col.field_path)
            align = col.align or ('right' if cfield.type in T.NUMERIC_TYPES else 'left')
            td = _sub(row, 'td', {'style': 'text-align: %s;' % align})
            self._value_node(td, line_var, comodel, col.field_path, {'max_height': 40})
        sums = [c for c in columns if c.sum_total]
        if sums:
            tfoot = _sub(table, 'tfoot')
            tr = _sub(tfoot, 'tr', {'class': 'zrs-table-total',
                                    'style': 'font-weight: bold; border-top: 2px solid %s;' % self.primary})
            if el.show_row_number:
                _sub(tr, 'td')
            first = True
            for col in columns:
                cfield, owner, _c = T.resolve_path(self.env, comodel, col.field_path)
                if col.sum_total and cfield.type in T.NUMERIC_TYPES:
                    td = _sub(tr, 'td', {'style': 'text-align: right;'})
                    sum_expr = "sum(%s.mapped('%s'))" % (lines_var, col.field_path)
                    node = _sub(td, 'span', {'t-out': sum_expr})
                    if cfield.type == 'monetary':
                        currency_field = cfield.get_currency_field(self.env[owner])
                        currency_expr = '%s[:1]' % lines_var
                        parent = col.field_path.rsplit('.', 1)[0] if '.' in col.field_path else ''
                        if parent:
                            currency_expr += '.' + parent
                        currency_expr += '.' + (currency_field or 'currency_id')
                        node.set('t-options', "{'widget': 'monetary', 'display_currency': %s}" % currency_expr)
                    elif cfield.type == 'float':
                        node.set('t-options', "{'widget': 'float', 'precision': 2}")
                else:
                    _sub(tr, 'td', {}, (el.total_label or 'Total') if first else None)
                first = False

    def _render_address(self, wrapper, el, var, model_name):
        if not el.field_path:
            return
        field, _o, chain = T.resolve_path(self.env, model_name, el.field_path)
        if el.content:
            _sub(wrapper, 'div', {'class': 'zrs-label zrs-label-above',
                                  'style': 'color: %s' % self.primary}, el.content)
        expr = T.path_expr(var, el.field_path)
        if field.type == 'many2one' and field.comodel_name == 'res.partner':
            fields_list = ['address', 'name']
            if el.addr_show_phone:
                fields_list.append('phone')
            if el.addr_show_email:
                fields_list.append('email')
            if el.addr_show_vat:
                fields_list.append('vat')
            node = _sub(wrapper, 'div', {
                't-field': expr,
                't-options': "{'widget': 'contact', 'fields': %r, 'no_marker': True}" % fields_list,
            })
            if len(chain) > 1:
                node.set('t-if', T.parent_expr(var, el.field_path))
        else:
            self._value_node(wrapper, var, model_name, el.field_path)

    def _render_image(self, wrapper, el, var, model_name):
        height = T.safe_int(el.image_height, 80, 10, 600)
        if el.field_path:
            self._value_node(wrapper, var, model_name, el.field_path, {'max_height': height})
        elif el.image:
            raw = base64.b64decode(el.image)
            mimetype = guess_mimetype(raw, default='image/png')
            if not mimetype.startswith('image/'):
                return
            src = 'data:%s;base64,%s' % (mimetype, el.image.decode() if isinstance(el.image, bytes) else el.image)
            _sub(wrapper, 'img', {'src': src, 'style': 'max-height: %spx; max-width: 100%%;' % height})

    def _render_barcode(self, wrapper, el, var, model_name):
        if not el.field_path:
            return
        T.resolve_path(self.env, model_name, el.field_path)
        btype = el.barcode_type or 'Code128'
        value_expr = "str(%s or '')" % T.path_expr(var, el.field_path)
        width = T.safe_int(el.barcode_width, 600, 50, 2000)
        height = T.safe_int(el.barcode_height, 150 if btype != 'QR' else 600, 30, 2000)
        if btype == 'QR':
            height = width
        style = 'max-width: 100%%; height: %spx;' % T.safe_int(el.image_height, 60, 10, 600)
        src_var = 'zrs_bc_%s' % el.id
        _sub(wrapper, 't', {
            't-set': src_var,
            't-value': "zrs_barcode and zrs_barcode(%r, %s, %d, %d, %s)" % (
                btype, value_expr, width, height, 'True' if el.barcode_human else 'False'),
        })
        _sub(wrapper, 'img', {'t-if': src_var, 't-att-src': src_var, 'style': style, 'class': 'zrs-barcode'})

    def _render_signature(self, wrapper, el, var, model_name):
        height = T.safe_int(el.image_height, 60, 10, 300)
        if el.field_path:
            self._value_node(wrapper, var, model_name, el.field_path, {'max_height': height})
            _sub(wrapper, 'div', {'style': 'height: 4px;'})
        else:
            _sub(wrapper, 'div', {'style': 'height: %spx;' % height})
        _sub(wrapper, 'div', {'style': 'border-top: 1px solid #333; width: 70%%; %s' % (
            'margin-left: auto;' if el.align == 'right' else 'margin: 0 auto;' if el.align == 'center' else '')})
        label = _sub(wrapper, 'div', {'class': 'zrs-signature-label'})
        self._tokens_into(label, var, model_name, el.content or 'Authorised Signatory')

    def _render_html(self, wrapper, el, var, model_name):
        if el.content:
            _sub(wrapper, 'div', {'class': 'zrs-label zrs-label-above',
                                  'style': 'color: %s' % self.primary}, el.content)
        if el.field_path:
            self._value_node(wrapper, var, model_name, el.field_path, tag='div')
            return
        content = html_sanitize(el.content_html or '')
        if not content or not content.strip():
            return
        fragments = lxml_html.fragments_fromstring(str(content))
        box = _sub(wrapper, 'div', {'class': 'zrs-html'})
        for fragment in fragments:
            if isinstance(fragment, str):
                _append_text(box, fragment)
                continue
            if not isinstance(fragment.tag, str):
                continue
            for node in fragment.iter():
                if not isinstance(node.tag, str):
                    continue
                if node.tag in ('t', 'script', 'style', 'iframe', 'object', 'embed'):
                    node.tag = 'span'
                for attr in list(node.attrib):
                    if attr.startswith(('t-', 'data-oe', 'on')) or 'javascript:' in (node.attrib[attr] or '').lower():
                        del node.attrib[attr]
                node.text = _esc(node.text)
                if node is not fragment:
                    node.tail = _esc(node.tail)
            tail = fragment.tail
            fragment.tail = None
            box.append(etree.fromstring(etree.tostring(fragment)))
            _append_text(box, tail)

    def _render_separator(self, wrapper, el, var, model_name):
        color = el.text_color or self.primary
        thickness = 2 if el.bold else 1
        _sub(wrapper, 'hr', {'style': 'border: 0; border-top: %spx solid %s; margin: 6px 0;' % (thickness, color)})

    def _render_spacer(self, wrapper, el, var, model_name):
        _sub(wrapper, 'div', {'style': 'height: %spx;' % T.safe_int(el.image_height, 20, 1, 400)})

    def _render_page_break(self, wrapper, el, var, model_name):
        wrapper.set('style', 'page-break-after: always; break-after: page;')

    # ------------------------------------------------------------------
    # Layout
    # ------------------------------------------------------------------
    def _rows(self, elements):
        rows, current, used = [], [], 0
        for el in elements:
            span = T.safe_int(el.col_span, 12, 1, 12)
            if el.element_type == 'page_break':
                if current:
                    rows.append(current)
                rows.append([el])
                current, used = [], 0
                continue
            if used + span > 12 and current:
                rows.append(current)
                current, used = [], 0
            current.append(el)
            used += span
        if current:
            rows.append(current)
        return rows

    def render_elements(self, parent, elements, var='o'):
        for row in self._rows(elements):
            if len(row) == 1 and T.safe_int(row[0].col_span, 12, 1, 12) == 12:
                self.render_element(parent, row[0], var)
                continue
            table = _sub(parent, 'table', {'class': 'zrs-row', 'style': 'width: 100%; border-collapse: collapse;'})
            tr = _sub(table, 'tr')
            used = 0
            for el in row:
                span = T.safe_int(el.col_span, 12, 1, 12)
                used += span
                td = _sub(tr, 'td', {'class': 'zrs-col', 'style': 'width: %.4f%%; vertical-align: top; padding: 0 4px;'
                                     % (span * 100.0 / 12)})
                self.render_element(td, el, var)
            if used < 12:
                _sub(tr, 'td', {'style': 'width: %.4f%%;' % ((12 - used) * 100.0 / 12)})

    def _css(self):
        tpl = self.template
        scope = '.zrs-t%s' % self.uid
        font = FONT_FAMILIES.get(tpl.font_family or 'default', '')
        css = [
            '%s { %s font-size: %spx; color: %s; }' % (
                scope, ('font-family: %s;' % font) if font else '',
                T.safe_int(tpl.base_font_size, 13, 6, 30),
                T.check_color(tpl.text_color or '#222222', 'Text colour', self.env)),
            '%s .zrs-table thead th { background-color: %s; color: #ffffff; border-color: %s; }' % (
                scope, self.primary, self.primary),
            '%s .zrs-table-striped tbody tr:nth-child(even) td { background-color: %s; }' % (scope, self.secondary),
            '%s .zrs-table-bordered td, %s .zrs-table-bordered th { border: 1px solid #c9d2e3; }' % (scope, scope),
            '%s .zrs-table-minimal thead th { background-color: transparent; color: %s; '
            'border-bottom: 2px solid %s; }' % (scope, self.primary, self.primary),
            '%s .zrs-el { margin-bottom: 6px; }' % scope,
            '%s h1.zrs-heading, %s h2.zrs-heading, %s h3.zrs-heading { margin: 4px 0 8px 0; }' % (scope, scope, scope),
        ]
        if tpl.report_kind == 'label':
            css.append('%s .zrs-el { margin-bottom: 1px; }' % scope)
        return '\n'.join(css)

    def _page(self, parent, extra_class=''):
        page = _sub(parent, 'div', {'class': 'page zrs-page zrs-t%s %s' % (self.uid, extra_class)})
        _sub(page, 'style', {}, self._css(), raw=True)
        return page

    def _lang_attr(self):
        partner = self.env[self.model_name]._fields.get('partner_id')
        if partner is not None and partner.type == 'many2one' and partner.comodel_name == 'res.partner':
            return 'o.partner_id.lang'
        if self.model_name == 'res.partner':
            return 'o.lang'
        return None

    def build(self, key):
        tpl = self.template
        elements = tpl.element_ids.sorted(lambda e: (e.sequence, e.id))
        root = etree.Element('t', {'t-name': key})
        container = _sub(root, 't', {'t-call': 'web.html_container'})
        if tpl.report_kind == 'label':
            self._build_labels(container, elements)
        else:
            loop = _sub(container, 't', {'t-foreach': 'docs', 't-as': 'o'})
            lang = self._lang_attr()
            layout = tpl.layout or 'external'
            if layout in ('external', 'internal'):
                call = _sub(loop, 't', {'t-call': 'web.%s_layout' % layout})
                if lang:
                    call.set('t-lang', lang)
                page = self._page(call)
            else:
                article = _sub(loop, 'div', {
                    'class': 'article',
                    't-att-data-oe-model': 'o._name',
                    't-att-data-oe-id': 'o.id',
                    't-att-data-oe-lang': "o.env.context.get('lang')",
                })
                page = self._page(article)
            self.render_elements(page, elements)
        return etree.tostring(root, encoding='unicode')

    def _build_labels(self, container, elements):
        tpl = self.template
        width = max(10.0, tpl.label_width_mm or 63.5)
        height = max(10.0, tpl.label_height_mm or 38.1)
        cols = T.safe_int(tpl.label_cols, 3, 1, 10) if tpl.label_layout == 'sheet' else 1
        copies = T.safe_int(tpl.label_copies, 1, 1, 500)
        gap = max(0.0, tpl.label_gap_mm or 0.0)
        article = _sub(container, 'div', {'class': 'article', 't-att-data-oe-model': "docs and docs[0]._name"})
        page = self._page(article, 'zrs-labels')
        cell_style = ('width: %.2fmm; height: %.2fmm; max-height: %.2fmm; overflow: hidden; vertical-align: top; '
                      'padding: 1.5mm; box-sizing: border-box;%s') % (
            width, height, height, ' border: 1px dashed #bbb;' if tpl.label_show_border else '')
        if tpl.label_layout == 'sheet':
            table = _sub(page, 'table', {'class': 'zrs-label-sheet',
                                         'style': 'border-collapse: separate; border-spacing: %.2fmm;' % gap})
            row = _sub(table, 't', {'t-foreach': 'zrs_label_rows(docs, %d, %d)' % (cols, copies),
                                    't-as': 'zrs_row'})
            tr = _sub(row, 'tr', {'style': 'page-break-inside: avoid;'})
            cell = _sub(tr, 't', {'t-foreach': 'zrs_row', 't-as': 'o'})
            td = _sub(cell, 'td', {'class': 'zrs-label', 'style': cell_style})
            self.render_elements(td, elements)
        else:
            loop = _sub(page, 't', {'t-foreach': 'zrs_label_rows(docs, 1, %d)' % copies, 't-as': 'zrs_row'})
            _sub(loop, 't', {'t-set': 'o', 't-value': 'zrs_row[0]'})
            box = _sub(loop, 'div', {'class': 'zrs-label', 'style': cell_style + ' page-break-after: always;'})
            self.render_elements(box, elements)
