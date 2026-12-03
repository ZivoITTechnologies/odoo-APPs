# -*- coding: utf-8 -*-
from odoo import _, api, fields, models
from odoo.tools import float_compare


class AccountTax(models.Model):
    _inherit = 'account.tax'

    is_vertex = fields.Boolean(
        'Vertex Tax', copy=False,
        help="Tax created and managed automatically by the Vertex connector.")

    @api.model
    def _vertex_get_tax_group(self, company):
        Group = self.env['account.tax.group'].sudo()
        group = Group.search([('company_id', '=', company.id), ('name', '=', 'Vertex Sales Tax')], limit=1)
        return group or Group.create({'name': 'Vertex Sales Tax', 'company_id': company.id, 'sequence': 5})

    @api.model
    def _vertex_get_tax(self, rate, config, type_tax_use='sale'):
        """Return (and create when needed) the Vertex tax for a combined rate."""
        company = config.company_id
        rate = round(rate, 4)
        taxes = self.sudo().with_context(active_test=False).search([
            ('is_vertex', '=', True),
            ('company_id', '=', company.id),
            ('type_tax_use', '=', type_tax_use),
            ('amount_type', '=', 'percent'),
        ])
        tax = taxes.filtered(lambda t: float_compare(t.amount, rate, precision_digits=4) == 0)[:1]
        if tax:
            if not tax.active:
                tax.active = True
            return tax
        rate_label = ('%.4f' % rate).rstrip('0').rstrip('.')
        vals = {
            'name': _('Vertex %s%%', rate_label),
            'description': _('Vertex %s%%', rate_label),
            'amount': rate,
            'amount_type': 'percent',
            'type_tax_use': type_tax_use,
            'company_id': company.id,
            'is_vertex': True,
            'price_include_override': 'tax_excluded',
        }
        vals['tax_group_id'] = (config.tax_group_id or self._vertex_get_tax_group(company)).id
        tax = self.sudo().create(vals)
        if config.tax_account_id:
            tax.invoice_repartition_line_ids.filtered(
                lambda l: l.repartition_type == 'tax').account_id = config.tax_account_id
            tax.refund_repartition_line_ids.filtered(
                lambda l: l.repartition_type == 'tax').account_id = config.tax_account_id
        return tax
