# -*- coding: utf-8 -*-
from markupsafe import Markup

from odoo import _, api, fields, models
from odoo.exceptions import UserError


class AccountMove(models.Model):
    _name = 'account.move'
    _inherit = ['account.move', 'vertex.document.mixin']

    vertex_tax_line_ids = fields.One2many(
        'vertex.tax.line', 'move_id', string='Vertex Tax Details', copy=False)

    is_vertex = fields.Boolean('Uses Vertex', compute='_compute_is_vertex')
    vertex_total_tax = fields.Monetary(
        'Vertex Total Tax', copy=False, readonly=True, currency_field='currency_id')
    vertex_tax_difference = fields.Monetary(
        'Rounding Difference', compute='_compute_vertex_tax_difference',
        currency_field='currency_id',
        help="Difference between the tax returned by Vertex and the tax computed in Odoo.")

    @api.depends('company_id', 'fiscal_position_id', 'partner_id', 'partner_shipping_id', 'move_type')
    def _compute_is_vertex(self):
        self._vertex_compute_is_vertex()

    @api.depends('vertex_total_tax', 'amount_tax', 'vertex_status')
    def _compute_vertex_tax_difference(self):
        self._vertex_compute_difference()
    vertex_transaction_id = fields.Char('Vertex Transaction ID', copy=False, readonly=True)
    vertex_committed = fields.Boolean('Committed to Vertex', copy=False, readonly=True)

    def _vertex_tax_link_field(self):
        return 'move_id'

    def _vertex_is_eligible_document(self):
        return self.move_type in ('out_invoice', 'out_refund')

    def _vertex_destination_partner(self):
        return self.partner_shipping_id or self.partner_id

    def _vertex_document_number(self):
        if self.name and self.name != '/':
            return self.name
        return 'DRAFT-%s' % (self.id or 'NEW')

    def _vertex_document_date(self):
        return self.invoice_date or self.date or fields.Date.context_today(self)

    def _vertex_sign(self):
        return -1 if self.move_type == 'out_refund' else 1

    def _vertex_lines(self):
        result = []
        for line in self.invoice_line_ids:
            if line.display_type != 'product' or not line.quantity:
                continue
            unit = line.price_unit * (1.0 - (line.discount or 0.0) / 100.0)
            result.append({
                'line': line,
                'product': line.product_id,
                'quantity': line.quantity,
                'unit_price': unit,
                'extended': self.currency_id.round(unit * line.quantity),
                'name': line.name,
            })
        return result

    def _vertex_transaction_ref(self):
        self.ensure_one()
        return ('%s' % self.name)[:40]

    # ---- posting / commit --------------------------------------------------
    def _post(self, soft=True):
        to_commit = self.env['account.move']
        for move in self.filtered(lambda m: m.state == 'draft' and not m.vertex_committed):
            config = move._vertex_get_applicable_config()
            if config and config.calc_on_invoice:
                # 1. compute and apply taxes on the draft invoice
                move._vertex_compute_taxes('QUOTATION')
                if move.vertex_status != 'error':
                    to_commit |= move
        posted = super()._post(soft=soft)
        # 2. once the number is assigned, commit the transaction (INVOICE message)
        for move in to_commit & posted:
            config = move._vertex_get_applicable_config()
            transaction_id = move._vertex_transaction_ref()
            quoted_tax = move.vertex_total_tax
            ok = move._vertex_compute_taxes('INVOICE', transaction_id=transaction_id,
                                            apply_taxes=False)
            if not ok:
                continue
            vals = {'vertex_committed': True, 'vertex_transaction_id': transaction_id,
                    'vertex_status': 'committed'}
            move.write(vals)
            if move.currency_id.compare_amounts(quoted_tax, move.vertex_total_tax):
                move.message_post(body=_(
                    "Warning: Vertex committed tax %(committed)s differs from the quoted tax "
                    "%(quoted)s.", committed=move.vertex_total_tax, quoted=quoted_tax))
            move.message_post(body=Markup('%s <b>%s</b>%s') % (
                _("Transaction committed to Vertex O Series:"), transaction_id,
                _(" (simulation)") if config.use_simulator else ''))
        return posted

    def _vertex_delete_committed(self):
        for move in self.filtered('vertex_committed'):
            config = self.env['vertex.config']._get_config(move.company_id)
            if not config or not config.delete_on_cancel:
                continue
            try:
                config.delete_transaction(move.vertex_transaction_id, move._name, move.id)
            except UserError as exc:
                if config.error_mode == 'block':
                    raise
                move.message_post(body=_("Could not delete Vertex transaction %(tx)s: %(err)s",
                                         tx=move.vertex_transaction_id, err=str(exc)))
                continue
            move.message_post(body=_("Vertex transaction %s deleted.", move.vertex_transaction_id))
            move.write({'vertex_committed': False, 'vertex_status': 'outdated'})

    def button_draft(self):
        self._vertex_delete_committed()
        return super().button_draft()

    def button_cancel(self):
        self._vertex_delete_committed()
        return super().button_cancel()

    def write(self, vals):
        res = super().write(vals)
        if {'invoice_line_ids', 'partner_shipping_id'} & set(vals):
            self.filtered(lambda m: m.state == 'draft')._vertex_mark_outdated()
        return res
