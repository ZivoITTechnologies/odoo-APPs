# -*- coding: utf-8 -*-
"""AI layout generation.

Two engines:
* an OpenAI-compatible chat completions API (text prompt and optional image / PDF page of an
  existing document), configured in Settings;
* a built-in offline "smart layout" generator that inspects the model fields and the prompt
  keywords. It is used when no API key is configured (unless disabled) and in automated tests.

Whatever the engine returns goes through ``zrs.element._zrs_vals_from_dict`` which drops unknown
fields, so the AI can never inject anything that is not a valid field path.
"""
import json
import logging
import re

import requests

from odoo import _, api, models
from odoo.exceptions import UserError

from . import zrs_tools as T

_logger = logging.getLogger(__name__)

SKIP_FIELDS = {
    'id', 'display_name', 'create_uid', 'write_uid', 'create_date', 'write_date', 'message_ids',
    'message_follower_ids', 'activity_ids', 'website_message_ids', 'message_partner_ids',
    'access_token', 'access_url', 'access_warning', 'activity_state', 'activity_user_id',
    'activity_type_id', 'activity_date_deadline', 'activity_summary', 'activity_exception_decoration',
    'activity_exception_icon', 'message_is_follower', 'message_has_error', 'message_has_error_counter',
    'message_needaction', 'message_needaction_counter', 'message_attachment_count',
    'message_has_sms_error', 'my_activity_date_deadline', 'has_message', 'rating_ids',
}
COLOR_WORDS = {
    'blue': '#1F3B73', 'navy': '#14213D', 'green': '#1E7B4B', 'red': '#B3261E', 'black': '#222222',
    'orange': '#D9690B', 'purple': '#5B2A86', 'teal': '#0F766E', 'grey': '#4B5563', 'gray': '#4B5563',
    'maroon': '#7F1D1D', 'gold': '#A16207',
}
DATE_PRIORITY = ['date_order', 'invoice_date', 'date', 'scheduled_date', 'date_planned', 'date_deadline',
                 'validity_date', 'invoice_date_due', 'commitment_date', 'date_approve', 'date_done']
REF_PRIORITY = ['client_order_ref', 'ref', 'origin', 'partner_ref', 'payment_reference', 'default_code',
                'barcode']
M2O_PRIORITY = ['user_id', 'invoice_user_id', 'payment_term_id', 'invoice_payment_term_id', 'team_id',
                'picking_type_id', 'location_id', 'location_dest_id', 'incoterm_id', 'categ_id',
                'country_id', 'currency_id']
QTY_PRIORITY = ['product_uom_qty', 'quantity', 'product_qty', 'qty_done', 'qty']
PRICE_PRIORITY = ['price_unit', 'list_price']
SUBTOTAL_PRIORITY = ['price_subtotal', 'price_total', 'amount', 'balance']
TOTAL_FIELDS = ['amount_untaxed', 'amount_tax', 'amount_total']

SYSTEM_PROMPT = """You are an expert Odoo report designer. You design printable business documents.
Return ONLY a JSON object (no markdown) with this schema:
{
 "name": str, "layout": "external"|"clean"|"internal", "orientation": "portrait"|"landscape",
 "primary_color": "#RRGGBB", "secondary_color": "#RRGGBB", "font_family": "default"|"sans"|"lato"|"roboto"|"opensans"|"serif"|"mono",
 "elements": [ {
   "type": "heading"|"text"|"field"|"fields_block"|"table"|"address"|"image"|"barcode"|"signature"|"html"|"separator"|"spacer"|"page_break",
   "col_span": 12|9|8|6|4|3, "align": "left"|"center"|"right", "bold": bool, "font_size": int,
   "content": str (heading/text/signature label; insert values with {{field_path}}),
   "content_html": str (static html, for html type), "heading_level": "h1".."h5",
   "field_path": str (dotted path from the document model), "label": str,
   "block_style": "list"|"grid"|"totals", "block_columns": int,
   "table_style": "striped"|"bordered"|"minimal", "show_row_number": bool,
   "barcode_type": "Code128"|"EAN13"|"QR", "condition_domain": str (Odoo domain, optional),
   "lines": [ {"label": str, "field_path": str, "width": int, "align": "left"|"center"|"right", "sum_total": bool} ]
 } ]
}
Rules: use ONLY field paths from the catalog. Elements flow left to right in a 12 column grid
(two col_span 6 elements share a row). For "table", field_path is a one2many from the catalog and
lines[].field_path are fields of its line model. For "fields_block", lines[].field_path are fields of
the document model. Use "totals" block_style for amounts at the bottom right."""


class ZrsAi(models.AbstractModel):
    _name = 'zrs.ai'
    _description = 'Report Studio AI Engine'

    # ------------------------------------------------------------------
    # Field catalog
    # ------------------------------------------------------------------
    @api.model
    def _zrs_usable_fields(self, model_name):
        Model = self.env[model_name]
        result = []
        for name, field in Model._fields.items():
            if name in SKIP_FIELDS or name.startswith('_') or field.type in ('json', 'properties',
                                                                              'properties_definition'):
                continue
            if name in T.FORBIDDEN_FIELDS:
                continue
            result.append((name, field))
        return result

    @api.model
    def _zrs_catalog(self, model_name, depth=1):
        lines = []
        for name, field in self._zrs_usable_fields(model_name)[:160]:
            entry = '%s (%s%s): %s' % (name, field.type, ', ' + field.comodel_name if field.relational else '',
                                       field.string)
            lines.append(entry)
            if depth and field.type == 'one2many' and field.comodel_name in self.env:
                sub = ['    %s.%s (%s): %s' % (name, sname, sfield.type, sfield.string)
                       for sname, sfield in self._zrs_usable_fields(field.comodel_name)[:60]
                       if sfield.type not in ('one2many',)]
                lines.append('  line model %s fields:' % field.comodel_name)
                lines += sub
        return '\n'.join(lines)

    # ------------------------------------------------------------------
    # Entry point
    # ------------------------------------------------------------------
    @api.model
    def zrs_generate(self, model_name, prompt, image_b64=None, image_mimetype=None):
        """Return a layout dict for ``model_name``."""
        if model_name not in self.env:
            raise UserError(_('Model %s is not installed.', model_name))
        params = self.env['ir.config_parameter'].sudo()
        api_key = params.get_param('zivoit_report_studio.ai_api_key')
        no_fallback = params.get_param('zivoit_report_studio.ai_no_fallback')
        if api_key:
            try:
                layout = self._zrs_call_api(model_name, prompt, image_b64, image_mimetype)
                layout['_engine'] = 'api'
                return layout
            except UserError:
                if no_fallback or image_b64:
                    raise
                _logger.warning('Report Studio AI: API failed, using smart layout', exc_info=True)
        elif image_b64:
            raise UserError(_('Recreating a layout from an image or PDF needs an AI API key. '
                              'Configure it in Settings > Report Studio.'))
        elif no_fallback:
            raise UserError(_('No AI API key configured. Go to Settings > Report Studio.'))
        layout = self._zrs_smart_layout(model_name, prompt or '')
        layout['_engine'] = 'smart'
        return layout

    # ------------------------------------------------------------------
    # API engine
    # ------------------------------------------------------------------
    @api.model
    def _zrs_call_api(self, model_name, prompt, image_b64=None, image_mimetype=None):
        params = self.env['ir.config_parameter'].sudo()
        endpoint = params.get_param('zivoit_report_studio.ai_endpoint') or 'https://api.openai.com/v1/chat/completions'
        api_key = params.get_param('zivoit_report_studio.ai_api_key')
        ai_model = params.get_param('zivoit_report_studio.ai_model') or 'gpt-4o-mini'
        model_label = self.env['ir.model']._get(model_name).name
        user_text = ('Document model: %s (%s)\nField catalog:\n%s\n\nRequest: %s' % (
            model_name, model_label, self._zrs_catalog(model_name),
            prompt or 'Design a professional, complete document layout.'))
        if image_b64:
            user_text += '\nThe image shows an existing document from another system: reproduce its layout ' \
                         'as closely as possible with fields from the catalog.'
            content = [{'type': 'text', 'text': user_text},
                       {'type': 'image_url', 'image_url': {
                           'url': 'data:%s;base64,%s' % (image_mimetype or 'image/png', image_b64)}}]
        else:
            content = user_text
        payload = {
            'model': ai_model,
            'temperature': 0.2,
            'messages': [{'role': 'system', 'content': SYSTEM_PROMPT}, {'role': 'user', 'content': content}],
            'response_format': {'type': 'json_object'},
        }
        headers = {'Authorization': 'Bearer %s' % api_key, 'Content-Type': 'application/json'}
        try:
            response = requests.post(endpoint, json=payload, headers=headers, timeout=90)
            if response.status_code == 400 and 'response_format' in (response.text or ''):
                payload.pop('response_format')
                response = requests.post(endpoint, json=payload, headers=headers, timeout=90)
        except requests.RequestException as e:
            raise UserError(_('Could not reach the AI service: %s', e))
        if response.status_code >= 400:
            raise UserError(_('The AI service returned an error (%(code)s): %(text)s',
                              code=response.status_code, text=(response.text or '')[:500]))
        try:
            text = response.json()['choices'][0]['message']['content']
        except (ValueError, KeyError, IndexError, TypeError):
            raise UserError(_('Unexpected answer from the AI service.'))
        return self._zrs_parse_json(text)

    @api.model
    def _zrs_parse_json(self, text):
        text = (text or '').strip()
        fence = re.search(r'```(?:json)?\s*(.*?)```', text, re.S)
        if fence:
            text = fence.group(1)
        start, end = text.find('{'), text.rfind('}')
        if start < 0 or end < start:
            raise UserError(_('The AI answer did not contain a layout.'))
        try:
            data = json.loads(text[start:end + 1])
        except ValueError:
            raise UserError(_('The AI answer was not valid JSON.'))
        if not isinstance(data, dict) or not isinstance(data.get('elements'), list):
            raise UserError(_('The AI answer did not contain any element.'))
        return data

    # ------------------------------------------------------------------
    # Offline smart layout engine
    # ------------------------------------------------------------------
    @api.model
    def _zrs_pick(self, fields_map, candidates, types=None):
        for name in candidates:
            field = fields_map.get(name)
            if field is not None and (not types or field.type in types):
                return name
        return None

    @api.model
    def _zrs_smart_layout(self, model_name, prompt):
        prompt_l = (prompt or '').lower()
        Model = self.env[model_name]
        fmap = dict(self._zrs_usable_fields(model_name))
        label = self.env['ir.model']._get(model_name).name
        color = next((hexa for word, hexa in COLOR_WORDS.items() if re.search(r'\b%s\b' % word, prompt_l)),
                     '#1F3B73')
        layout = {
            'name': _('%s (AI)', label),
            'layout': 'clean' if any(w in prompt_l for w in ('clean', 'minimal', 'no header', 'logo')) else 'external',
            'orientation': 'landscape' if 'landscape' in prompt_l else 'portrait',
            'primary_color': color,
            'secondary_color': '#F3F5F9',
            'font_family': 'serif' if 'serif' in prompt_l and 'sans' not in prompt_l else 'lato',
            'elements': [],
        }
        els = layout['elements']
        if layout['layout'] == 'clean' and 'company_id' in fmap:
            els.append({'type': 'image', 'field_path': 'company_id.logo', 'col_span': 6, 'image_height': 70})
            els.append({'type': 'text', 'col_span': 6, 'align': 'right',
                        'content': '{{company_id.name}}\n{{company_id.email}}\n{{company_id.phone}}'})
        title_field = Model._rec_name if Model._rec_name in fmap else ('name' if 'name' in fmap else None)
        els.append({'type': 'heading', 'heading_level': 'h2',
                    'content': '%s %s' % (label, ('{{%s}}' % title_field) if title_field else '')})
        partner_field = self._zrs_pick(fmap, ['partner_id', 'partner_shipping_id', 'commercial_partner_id'],
                                       ('many2one',))
        if partner_field and fmap[partner_field].comodel_name == 'res.partner':
            els.append({'type': 'address', 'field_path': partner_field, 'col_span': 6,
                        'content': _('Customer') if model_name != 'purchase.order' else _('Vendor')})
            shipping = 'partner_shipping_id' if 'partner_shipping_id' in fmap and partner_field != 'partner_shipping_id' else None
            if shipping and ('ship' in prompt_l or 'delivery' in prompt_l):
                els.append({'type': 'address', 'field_path': shipping, 'col_span': 6,
                            'content': _('Delivery Address')})
        info_lines = []
        for name in DATE_PRIORITY:
            if name in fmap and fmap[name].type in ('date', 'datetime') and len(info_lines) < 2:
                info_lines.append({'field_path': name})
        for name in REF_PRIORITY:
            if name in fmap and fmap[name].type == 'char' and len(info_lines) < 4:
                info_lines.append({'field_path': name})
        for name in M2O_PRIORITY:
            if name in fmap and fmap[name].type == 'many2one' and len(info_lines) < 6 and name != 'currency_id':
                info_lines.append({'field_path': name})
        if info_lines:
            els.append({'type': 'fields_block', 'block_style': 'grid', 'block_columns': min(4, len(info_lines)),
                        'lines': info_lines, 'margin_top': 10})
        # lines table
        line_field = None
        for name, field in fmap.items():
            if field.type == 'one2many' and field.comodel_name in self.env and (
                    'line' in name or name in ('move_ids', 'move_ids_without_package', 'invoice_line_ids')):
                if name == 'line_ids' and 'invoice_line_ids' in fmap:
                    continue
                line_field = name
                if name in ('order_line', 'invoice_line_ids', 'move_ids'):
                    break
        if line_field:
            lmap = dict(self._zrs_usable_fields(fmap[line_field].comodel_name))
            cols = []
            product = self._zrs_pick(lmap, ['product_id'], ('many2one',))
            desc = self._zrs_pick(lmap, ['name', 'description'], ('char', 'text'))
            if desc:
                cols.append({'field_path': desc, 'label': _('Description'), 'width': 40})
            elif product:
                cols.append({'field_path': product, 'width': 40})
            qty = self._zrs_pick(lmap, QTY_PRIORITY, T.NUMERIC_TYPES)
            if qty:
                cols.append({'field_path': qty, 'align': 'right', 'label': _('Quantity')})
            uom = self._zrs_pick(lmap, ['product_uom_id', 'product_uom'], ('many2one',))
            if uom:
                cols.append({'field_path': uom, 'label': _('Unit')})
            price = self._zrs_pick(lmap, PRICE_PRIORITY, T.NUMERIC_TYPES)
            if price:
                cols.append({'field_path': price, 'align': 'right'})
            if 'discount' in lmap and ('discount' in prompt_l or model_name in ('sale.order', 'account.move')):
                cols.append({'field_path': 'discount', 'align': 'right', 'label': _('Disc.%')})
            taxes = self._zrs_pick(lmap, ['tax_ids', 'tax_id', 'taxes_id'], ('many2many',))
            if taxes:
                cols.append({'field_path': taxes, 'label': _('Taxes')})
            subtotal = self._zrs_pick(lmap, SUBTOTAL_PRIORITY, T.NUMERIC_TYPES)
            if subtotal:
                cols.append({'field_path': subtotal, 'align': 'right', 'label': _('Amount'), 'sum_total': True})
            if cols:
                els.append({'type': 'table', 'field_path': line_field, 'margin_top': 12,
                            'table_style': 'bordered' if 'border' in prompt_l else 'striped',
                            'show_row_number': 'number' in prompt_l or 'sr' in prompt_l.split(),
                            'lines': cols})
        totals = [{'field_path': name} for name in TOTAL_FIELDS if name in fmap]
        if totals:
            els.append({'type': 'spacer', 'col_span': 6, 'image_height': 1})
            els.append({'type': 'fields_block', 'block_style': 'totals', 'col_span': 6, 'lines': totals})
        note = self._zrs_pick(fmap, ['note', 'narration', 'notes', 'comment'], ('html', 'text'))
        if note:
            els.append({'type': 'html', 'field_path': note, 'margin_top': 10,
                        'content': _('Terms & Conditions') if 'term' in prompt_l else False})
        elif 'term' in prompt_l or 'condition' in prompt_l:
            els.append({'type': 'html', 'content': _('Terms & Conditions'),
                        'content_html': _('<p>Payment due within 30 days. Goods once sold will not be '
                                          'taken back.</p>')})
        if 'qr' in prompt_l.split() or 'qr code' in prompt_l or 'qrcode' in prompt_l:
            value = title_field or 'id'
            els.append({'type': 'barcode', 'barcode_type': 'QR', 'field_path': value, 'col_span': 3,
                        'image_height': 90, 'barcode_width': 300})
        if 'barcode' in prompt_l:
            value = self._zrs_pick(fmap, ['barcode', 'default_code', 'name'], ('char',)) or title_field
            if value:
                els.append({'type': 'barcode', 'barcode_type': 'Code128', 'field_path': value, 'col_span': 4,
                            'image_height': 50})
        if 'sign' in prompt_l or model_name in ('sale.order', 'account.move', 'purchase.order', 'stock.picking'):
            sig_field = self._zrs_pick(fmap, ['signature'], T.BINARY_TYPES)
            sig = {'type': 'signature', 'col_span': 4, 'align': 'center', 'content': _('Authorised Signatory'),
                   'margin_top': 20}
            if sig_field:
                sig['field_path'] = sig_field
            if not any(e.get('col_span') == 3 for e in els[-1:]):
                els.append({'type': 'spacer', 'col_span': 8, 'image_height': 1})
            els.append(sig)
        return layout
