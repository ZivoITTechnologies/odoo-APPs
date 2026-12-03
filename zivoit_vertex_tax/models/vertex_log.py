# -*- coding: utf-8 -*-
import json

from odoo import _, api, fields, models


class VertexLog(models.Model):
    _name = 'vertex.log'
    _description = 'Vertex API Log'
    _order = 'id desc'
    _rec_name = 'display_ref'

    config_id = fields.Many2one('vertex.config', 'Connection', ondelete='cascade', index=True)
    company_id = fields.Many2one('res.company', index=True)
    operation = fields.Selection([
        ('auth', 'Authentication'),
        ('calculate', 'Tax Calculation'),
        ('address', 'Address Cleansing'),
        ('delete', 'Delete Transaction'),
    ], required=True)
    method = fields.Char()
    url = fields.Char('Endpoint')
    status_code = fields.Integer('HTTP Status')
    state = fields.Selection([('success', 'Success'), ('error', 'Error')], required=True)
    error_message = fields.Text()
    request_body = fields.Text('Request')
    response_body = fields.Text('Response')
    duration_ms = fields.Integer('Duration (ms)')
    res_model = fields.Char('Document Model')
    res_id = fields.Many2oneReference('Document ID', model_field='res_model')
    document_name = fields.Char(compute='_compute_document_name')
    simulated = fields.Boolean()

    # ---- human readable summary (parsed from the logged JSON) -------------------
    summary_message_type = fields.Char('Message Type', compute='_compute_summary')
    summary_document = fields.Char('Document Number', compute='_compute_summary')
    summary_transaction = fields.Char('Vertex Transaction ID', compute='_compute_summary')
    summary_customer = fields.Char('Customer Code', compute='_compute_summary')
    summary_destination = fields.Char('Ship-to Address', compute='_compute_summary')
    summary_origin = fields.Char('Ship-from Address', compute='_compute_summary')
    summary_line_count = fields.Integer('Lines Sent', compute='_compute_summary')
    currency_id = fields.Many2one('res.currency', compute='_compute_currency_id')
    summary_subtotal = fields.Monetary('Taxable Subtotal', compute='_compute_summary', currency_field='currency_id')
    summary_total_tax = fields.Monetary('Tax Returned', compute='_compute_summary', currency_field='currency_id')
    summary_tax_area = fields.Char('Tax Area ID', compute='_compute_summary')
    summary_jurisdictions = fields.Char('Jurisdictions', compute='_compute_summary')
    display_ref = fields.Char(compute='_compute_display_ref')

    @api.depends('operation', 'create_date')
    def _compute_display_ref(self):
        labels = dict(self._fields['operation']._description_selection(self.env))
        for log in self:
            log.display_ref = '%s #%s' % (labels.get(log.operation, ''), log.id or '')

    @staticmethod
    def _load(text):
        try:
            data = json.loads(text) if text else {}
        except (TypeError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    @staticmethod
    def _address_text(addr):
        if not isinstance(addr, dict):
            return False
        parts = [addr.get('streetAddress1'), addr.get('city'),
                 ' '.join(p for p in (addr.get('mainDivision'), addr.get('postalCode')) if p),
                 addr.get('country')]
        return ', '.join(p for p in parts if p) or False

    @api.depends('request_body', 'company_id')
    def _compute_currency_id(self):
        for log in self:
            code = (log._load(log.request_body).get('currency') or {}).get('isoCurrencyCodeAlpha')
            currency = self.env['res.currency'].with_context(active_test=False).search(
                [('name', '=', code)], limit=1) if code else False
            log.currency_id = currency or log.company_id.currency_id or self.env.company.currency_id

    @api.depends('request_body', 'response_body')
    def _compute_summary(self):
        for log in self:
            req = log._load(log.request_body)
            res = log._load(log.response_body)
            data = res.get('data') if isinstance(res.get('data'), dict) else {}
            customer = req.get('customer') or {}
            seller = req.get('seller') or {}
            lines = req.get('lineItems') or []
            destination = customer.get('destination') or req.get('postalAddress') or {}
            jurisdictions = []
            for line in data.get('lineItems') or []:
                for tax in line.get('taxes') or []:
                    j = tax.get('jurisdiction') or {}
                    label = '%s (%s)' % (j.get('value') or '', (j.get('jurisdictionType') or '').title())
                    if j.get('value') and label not in jurisdictions:
                        jurisdictions.append(label)
            lookup = (data.get('lookupResults') or [{}])[0] if data.get('lookupResults') else {}
            log.summary_message_type = req.get('saleMessageType') or False
            log.summary_document = req.get('documentNumber') or False
            log.summary_transaction = req.get('transactionId') or False
            log.summary_customer = (customer.get('customerCode') or {}).get('value') or False
            log.summary_destination = log._address_text(destination)
            log.summary_origin = log._address_text(seller.get('physicalOrigin'))
            log.summary_line_count = len(lines)
            log.summary_subtotal = sum(float(l.get('extendedPrice') or 0.0) for l in lines)
            log.summary_total_tax = float(data.get('totalTax') or 0.0)
            log.summary_tax_area = str(lookup.get('taxAreaId') or destination.get('taxAreaId') or '') or False
            log.summary_jurisdictions = ', '.join(jurisdictions) or False

    @api.depends('res_model', 'res_id')
    def _compute_document_name(self):
        for log in self:
            name = False
            if log.res_model and log.res_id and log.res_model in self.env:
                record = self.env[log.res_model].sudo().browse(log.res_id).exists()
                name = record.display_name if record else False
            log.document_name = name

    def action_open_document(self):
        self.ensure_one()
        if not (self.res_model and self.res_id):
            return False
        return {
            'type': 'ir.actions.act_window',
            'name': _('Document'),
            'res_model': self.res_model,
            'res_id': self.res_id,
            'view_mode': 'form',
        }
