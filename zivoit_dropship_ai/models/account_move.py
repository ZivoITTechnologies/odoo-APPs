# -*- coding: utf-8 -*-
from odoo import api, fields, models
from odoo.exceptions import UserError
from odoo.tools import float_compare


class AccountMove(models.Model):
    _inherit = 'account.move'

    zivo_ds_match_state = fields.Selection([
        ('na', 'Not a dropship bill'), ('matched', 'Matched'), ('mismatch', 'Mismatch'),
    ], string='Dropship Match', compute='_compute_zivo_ds_match', store=True)
    zivo_ds_match_note = fields.Text('Match Details', compute='_compute_zivo_ds_match', store=True)
    zivo_ds_force_post = fields.Boolean('Override Match Check', copy=False, tracking=True,
                                        groups='zivoit_dropship_ai.group_zivo_ds_manager')
    zivo_ds_rma_id = fields.Many2one('zivo.ds.rma', 'Dropship Return', copy=False, index='btree_not_null')

    @api.depends('move_type', 'invoice_line_ids.price_unit', 'invoice_line_ids.quantity',
                 'invoice_line_ids.purchase_line_id', 'company_id.zivo_ds_bill_tolerance_pct')
    def _compute_zivo_ds_match(self):
        for move in self:
            lines = move.invoice_line_ids.filtered(
                lambda l: l.purchase_line_id and l.purchase_line_id.order_id.zivo_ds_is_dropship)
            if move.move_type != 'in_invoice' or not lines:
                move.zivo_ds_match_state = 'na'
                move.zivo_ds_match_note = False
                continue
            tol = move.company_id.zivo_ds_bill_tolerance_pct or 0.0
            issues = []
            for line in lines:
                pol = line.purchase_line_id
                po_price = pol.currency_id._convert(pol.price_unit, move.currency_id, move.company_id,
                                                    move.invoice_date or fields.Date.today())
                if po_price and abs(line.price_unit - po_price) / po_price * 100.0 > tol:
                    issues.append('%s: billed price %.2f vs PO %.2f' % (pol.product_id.display_name, line.price_unit, po_price))
                rounding = pol.product_uom_id.rounding
                qty = line.product_uom_id._compute_quantity(line.quantity, pol.product_uom_id)
                if float_compare(qty, pol.qty_received, precision_rounding=rounding) > 0:
                    issues.append('%s: billed qty %s but %s shipped' % (pol.product_id.display_name, qty, pol.qty_received))
                if pol.order_id.zivo_ds_is_dropship and not pol.order_id.zivo_ds_shipment_ids.filtered('is_valid'):
                    issues.append('%s: no valid tracking number on the dropship order' % pol.order_id.name)
            move.zivo_ds_match_state = 'mismatch' if issues else 'matched'
            move.zivo_ds_match_note = '\n'.join(sorted(set(issues))) if issues else 'Price, quantity and tracking match.'

    def _post(self, soft=True):
        for move in self.filtered(lambda m: m.zivo_ds_match_state == 'mismatch'):
            if move.sudo().zivo_ds_force_post:
                continue
            purchase = move.invoice_line_ids.purchase_line_id.order_id[:1]
            self.env['zivo.ds.exception']._zivo_raise(
                'bill_mismatch', move.zivo_ds_match_note, move_id=move.id, purchase_order_id=purchase.id,
                supplier_id=move.partner_id.commercial_partner_id.id)
            if move.company_id.zivo_ds_block_bill_mismatch:
                raise UserError(self.env._(
                    'DropShip bill check failed for %(bill)s:\n%(note)s\n\nAsk the supplier for a corrected bill, '
                    'or a DropShip Manager can tick "Override Match Check".',
                    bill=move.name or move.ref or '', note=move.zivo_ds_match_note))
        return super()._post(soft=soft)
