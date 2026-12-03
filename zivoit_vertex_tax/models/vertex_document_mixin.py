# -*- coding: utf-8 -*-
import logging

from markupsafe import Markup

from odoo import _, api, fields, models
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)


class VertexDocumentMixin(models.AbstractModel):
    """Shared Vertex logic for sales orders and customer invoices / credit notes."""
    _name = 'vertex.document.mixin'
    _description = 'Vertex Taxable Document'

    vertex_status = fields.Selection([
        ('none', 'Not Calculated'),
        ('done', 'Calculated'),
        ('outdated', 'Outdated'),
        ('committed', 'Committed'),
        ('error', 'Error'),
    ], string='Vertex Status', default='none', copy=False, readonly=True)
    vertex_last_calc = fields.Datetime('Last Vertex Calculation', copy=False, readonly=True)
    vertex_message = fields.Text('Vertex Message', copy=False, readonly=True)
    vertex_log_count = fields.Integer(compute='_compute_vertex_log_count')

    # ---- hooks to implement --------------------------------------------------
    def _vertex_lines(self):
        """Return a list of dicts: line, product, quantity, unit_price, extended, name."""
        raise NotImplementedError

    def _vertex_destination_partner(self):
        raise NotImplementedError

    def _vertex_origin_partner(self):
        return self.company_id.partner_id

    def _vertex_document_number(self):
        return self.name

    def _vertex_document_date(self):
        return fields.Date.context_today(self)

    def _vertex_sign(self):
        return 1

    def _vertex_is_eligible_document(self):
        return True

    # ---- computes --------------------------------------------------------------
    def _vertex_compute_is_vertex(self):
        for doc in self:
            doc.is_vertex = bool(doc._vertex_get_applicable_config())

    def _vertex_compute_difference(self):
        for doc in self:
            if doc.vertex_status in ('done', 'committed'):
                doc.vertex_tax_difference = abs(doc.vertex_total_tax) - abs(doc.amount_tax)
            else:
                doc.vertex_tax_difference = 0.0

    def _compute_vertex_log_count(self):
        Log = self.env['vertex.log'].sudo()
        for doc in self:
            doc.vertex_log_count = Log.search_count([
                ('res_model', '=', doc._name), ('res_id', '=', doc.id or 0)]) if doc.id else 0

    # ---- applicability -----------------------------------------------------------
    def _vertex_get_applicable_config(self):
        self.ensure_one()
        if not self._vertex_is_eligible_document():
            return self.env['vertex.config']
        config = self.env['vertex.config']._get_config(self.company_id)
        if not config:
            return config
        if not config.apply_to_all and not self.fiscal_position_id.is_vertex:
            return self.env['vertex.config']
        partner = self._vertex_destination_partner()
        if config.allowed_country_ids and partner.country_id \
                and partner.country_id not in config.allowed_country_ids:
            return self.env['vertex.config']
        return config

    # ---- payload -------------------------------------------------------------------
    def _vertex_prepare_payload(self, config, message_type, transaction_id=None):
        self.ensure_one()
        partner = self._vertex_destination_partner()
        commercial = partner.commercial_partner_id
        origin = self._vertex_origin_partner()
        sign = self._vertex_sign()
        currency = self.currency_id
        if not (partner.zip or partner.vertex_tax_area_id):
            raise UserError(_("The delivery address of %s needs at least a ZIP code to "
                              "calculate Vertex tax.", self.display_name))
        seller = {'company': config.company_code or self.company_id.name}
        if config.division_code:
            seller['division'] = config.division_code
        if config.department_code:
            seller['department'] = config.department_code
        origin_address = origin._vertex_address() if origin else {}
        if origin_address:
            seller['physicalOrigin'] = origin_address
        customer = {
            'customerCode': {
                'value': partner._vertex_customer_code_value(),
                'isBusinessIndicator': bool(commercial.is_company),
            },
            'destination': partner._vertex_address(),
        }
        if commercial.vertex_tax_exempt:
            customer['isTaxExempt'] = True
            if commercial.vertex_exempt_reason:
                customer['exemptionReasonCode'] = commercial.vertex_exempt_reason
        if commercial.vertex_exemption_certificate:
            customer['exemptionCertificate'] = {'value': commercial.vertex_exemption_certificate}
        if commercial.vat:
            customer['taxRegistrations'] = [{
                'taxRegistrationNumber': commercial.vat,
                'isoCountryCode': commercial.country_id.code or '',
            }]
        line_items = []
        for index, item in enumerate(self._vertex_lines(), start=1):
            product = item['product']
            product_vals = {'value': (product.default_code or product.name or 'MISC')[:40]}
            product_class = product.product_tmpl_id._vertex_product_class(config) if product \
                else config.default_product_class
            if product_class:
                product_vals['productClass'] = product_class
            line_vals = {
                'lineItemNumber': index,
                'lineItemId': str(item['line'].id),
                'product': product_vals,
                'quantity': {'value': item['quantity']},
                'unitPrice': currency.round(item['unit_price'] * sign),
                'extendedPrice': currency.round(item['extended'] * sign),
                'taxIncludedIndicator': False,
            }
            if product and product.vertex_commodity_code:
                line_vals['commodityCode'] = {'value': product.vertex_commodity_code,
                                              'commodityCodeType': 'UNSPSC'}
            line_items.append(line_vals)
        if not line_items:
            raise UserError(_("%s has no taxable lines to send to Vertex.", self.display_name))
        document_number = self._vertex_document_number()
        payload = {
            'saleMessageType': message_type,
            'transactionType': 'SALE',
        }
        if document_number:
            payload['documentNumber'] = document_number[:40]
        if transaction_id:
            payload['transactionId'] = transaction_id
        payload.update({
            'documentDate': fields.Date.to_string(self._vertex_document_date()),
            'currency': {'isoCurrencyCodeAlpha': currency.name},
            'seller': seller,
            'customer': customer,
            'lineItems': line_items,
        })
        return payload

    # ---- main entry point ---------------------------------------------------------
    def _vertex_compute_taxes(self, message_type='QUOTATION', transaction_id=None,
                              apply_taxes=True, raise_on_error=None):
        """Call Vertex and apply the result. Returns True on success."""
        ok = True
        for doc in self:
            config = doc._vertex_get_applicable_config()
            if not config:
                continue
            block = config.error_mode == 'block' if raise_on_error is None else raise_on_error
            try:
                payload = doc._vertex_prepare_payload(config, message_type, transaction_id)
                result = config.calculate_supplies(payload, doc._name, doc.id)
                lines = doc._vertex_lines()
                doc._vertex_apply_result(config, result, lines, apply_taxes)
            except UserError as exc:
                ok = False
                doc.write({'vertex_status': 'error', 'vertex_message': str(exc)})
                if block:
                    raise
                doc.message_post(body=Markup('<b>%s</b><br/>%s') % (
                    _("Vertex tax calculation failed - current taxes kept."), str(exc)))
        return ok

    def _vertex_apply_result(self, config, result, lines, apply_taxes=True):
        self.ensure_one()
        data = result.get('data') or {}
        by_number = {li.get('lineItemNumber'): li for li in data.get('lineItems') or []}
        Tax = self.env['account.tax']
        detail_vals = []
        for index, item in enumerate(lines, start=1):
            vline = by_number.get(index) or {}
            line = item['line']
            extended = item['extended']
            line_tax = abs(float(vline.get('totalTax') or 0.0))
            jurisdiction_rate = sum(
                abs(float(t.get('effectiveRate') or 0.0)) for t in vline.get('taxes') or []
                if abs(float(t.get('calculatedTax') or 0.0))) * 100.0
            for seq, tax in enumerate(vline.get('taxes') or [], start=1):
                jurisdiction = tax.get('jurisdiction') or {}
                imposition = tax.get('imposition') or {}
                detail_vals.append({
                    'company_id': self.company_id.id,
                    'currency_id': self.currency_id.id,
                    'sequence': seq,
                    'line_number': index,
                    'line_description': (item.get('name') or '')[:120],
                    'jurisdiction': jurisdiction.get('value'),
                    'jurisdiction_type': jurisdiction.get('jurisdictionType'),
                    'jurisdiction_code': str(jurisdiction.get('jurisdictionId') or ''),
                    'imposition': imposition.get('value') if isinstance(imposition, dict) else imposition,
                    'tax_type': tax.get('taxType'),
                    'tax_result': tax.get('taxResult'),
                    'rate': float(tax.get('effectiveRate') or 0.0) * 100.0,
                    'taxable_amount': abs(float(tax.get('taxable') or 0.0)),
                    'tax_amount': abs(float(tax.get('calculatedTax') or 0.0)),
                })
            if not apply_taxes:
                continue
            keep = line.tax_ids.filtered(lambda t: not t.is_vertex)
            if config.replace_taxes:
                keep = keep.filtered(lambda t: t.type_tax_use not in ('sale', 'none'))
            new_taxes = keep
            if extended and line_tax:
                rate = line_tax / abs(extended) * 100.0
                if config.rate_mode == 'jurisdiction' and jurisdiction_rate:
                    # use the clean combined rate when it reproduces the Vertex amount
                    # within the rounding of each jurisdiction
                    expected = self.currency_id.round(abs(extended) * jurisdiction_rate / 100.0)
                    tolerance = 0.01 * max(len(vline.get('taxes') or []), 1)
                    if abs(expected - line_tax) <= tolerance + 1e-6:
                        rate = jurisdiction_rate
                new_taxes |= Tax._vertex_get_tax(rate, config)
            if set(new_taxes.ids) != set(line.tax_ids.ids):
                line.tax_ids = [fields.Command.set(new_taxes.ids)]
        self._vertex_tax_line_ids_field().unlink()
        link_field = self._vertex_tax_link_field()
        for vals in detail_vals:
            vals[link_field] = self.id
        self.env['vertex.tax.line'].sudo().create(detail_vals)
        total = abs(float(data.get('totalTax') or 0.0))
        self.write({
            'vertex_status': 'done',
            'vertex_total_tax': total,
            'vertex_last_calc': fields.Datetime.now(),
            'vertex_message': _("Simulated calculation") if config.use_simulator else False,
        })
        return total

    def _vertex_tax_link_field(self):
        raise NotImplementedError

    def _vertex_tax_line_ids_field(self):
        return self.vertex_tax_line_ids.sudo()

    # ---- buttons -------------------------------------------------------------------------
    def action_vertex_compute(self):
        for doc in self:
            if not doc._vertex_get_applicable_config():
                raise UserError(_("Vertex is not active for %s. Check the Vertex connection, "
                                  "the fiscal position ('Use Vertex Tax') and the destination "
                                  "country.", doc.display_name))
        self._vertex_compute_taxes('QUOTATION', raise_on_error=True)
        return True

    def action_vertex_view_logs(self):
        self.ensure_one()
        action = self.env['ir.actions.act_window']._for_xml_id('zivoit_vertex_tax.action_vertex_log')
        action['domain'] = [('res_model', '=', self._name), ('res_id', '=', self.id)]
        action['context'] = {}
        return action

    def _vertex_mark_outdated(self):
        self.filtered(lambda d: d.vertex_status == 'done').write({'vertex_status': 'outdated'})

    def _vertex_editable(self):
        self.ensure_one()
        return self.state in ('draft', 'sent')
