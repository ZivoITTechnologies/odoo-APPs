# -*- coding: utf-8 -*-
from odoo import api, fields, models
from odoo.exceptions import UserError

REASONS = [
    ('damaged', 'Damaged in transit'), ('defective', 'Defective / not working'), ('wrong_item', 'Wrong item sent'),
    ('not_as_described', 'Not as described'), ('late', 'Arrived too late'), ('changed_mind', 'Changed mind'),
    ('missing', 'Missing item / parcel lost'), ('other', 'Other'),
]


class ZivoDsRma(models.Model):
    _name = 'zivo.ds.rma'
    _description = 'Dropship Return (RMA)'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _order = 'id desc'

    name = fields.Char('RMA', required=True, copy=False, readonly=True, default=lambda self: self.env._('New'))
    company_id = fields.Many2one('res.company', required=True, default=lambda self: self.env.company)
    currency_id = fields.Many2one(related='company_id.currency_id')
    sale_order_id = fields.Many2one('sale.order', 'Sales Order', required=True, tracking=True,
                                    domain="[('state', '=', 'sale')]")
    sale_line_id = fields.Many2one('sale.order.line', 'Order Line', required=True,
                                   domain="[('order_id', '=', sale_order_id), ('display_type', '=', False)]")
    product_id = fields.Many2one('product.product', related='sale_line_id.product_id', store=True)
    quantity = fields.Float('Return Qty', default=1.0, required=True)
    customer_id = fields.Many2one('res.partner', related='sale_order_id.partner_id', store=True, string='Customer')
    purchase_line_id = fields.Many2one('purchase.order.line', compute='_compute_supplier', store=True)
    purchase_order_id = fields.Many2one('purchase.order', related='purchase_line_id.order_id', store=True)
    supplier_id = fields.Many2one('res.partner', compute='_compute_supplier', store=True, string='Supplier')
    reason_code = fields.Selection(REASONS, 'Reason', tracking=True)
    reason_text = fields.Text('Customer Comment')
    fault = fields.Selection([('supplier', 'Supplier'), ('carrier', 'Carrier'), ('customer', 'Customer'),
                              ('unknown', 'Unknown')], default='unknown', tracking=True)
    mode = fields.Selection([
        ('supplier_return', 'Customer returns to supplier'), ('returnless', 'Returnless refund'),
        ('restock', 'Return to our warehouse'),
    ], required=True, default='supplier_return', tracking=True)
    delivered_date = fields.Datetime('Delivered On', compute='_compute_policy', store=True)
    within_policy = fields.Boolean('Within Supplier Policy', compute='_compute_policy', store=True)
    policy_note = fields.Char('Policy Check', compute='_compute_policy', store=True)
    refund_amount = fields.Monetary('Customer Refund', compute='_compute_amounts', store=True, readonly=False)
    supplier_credit_amount = fields.Monetary('Supplier Credit', compute='_compute_amounts', store=True, readonly=False)
    net_loss = fields.Monetary('Net Cost of Return', compute='_compute_net_loss')
    credit_note_id = fields.Many2one('account.move', 'Customer Credit Note', copy=False, readonly=True)
    vendor_refund_id = fields.Many2one('account.move', 'Supplier Credit Note', copy=False, readonly=True)
    state = fields.Selection([
        ('draft', 'Draft'), ('approved', 'Approved'), ('supplier_claimed', 'Supplier Claimed'),
        ('refunded', 'Customer Refunded'), ('closed', 'Closed'), ('rejected', 'Rejected'),
    ], default='draft', required=True, tracking=True)

    @api.depends('sale_line_id')
    def _compute_supplier(self):
        for rma in self:
            pol = rma.sale_line_id.purchase_line_ids.filtered(lambda l: l.state != 'cancel')[:1]
            rma.purchase_line_id = pol
            rma.supplier_id = pol.partner_id or rma.sale_line_id.zivo_ds_supplier_id

    @api.depends('sale_order_id', 'supplier_id', 'sale_line_id')
    def _compute_policy(self):
        now = fields.Datetime.now()
        for rma in self:
            shipments = self.env['zivo.ds.shipment'].search([('sale_order_id', '=', rma.sale_order_id.id),
                                                            ('delivered_date', '!=', False)], order='delivered_date desc', limit=1)
            pickings = rma.sale_order_id.picking_ids.filtered(lambda p: p.state == 'done' and p.date_done)
            delivered = shipments.delivered_date or (max(pickings.mapped('date_done')) if pickings else False)
            rma.delivered_date = delivered
            window = rma.supplier_id.zivo_ds_return_window_days or 0
            if rma.supplier_id.zivo_ds_return_mode == 'no_returns':
                rma.within_policy, rma.policy_note = False, 'Supplier does not accept returns'
            elif not delivered:
                rma.within_policy, rma.policy_note = True, 'Not delivered yet'
            else:
                days = (now - delivered).days
                rma.within_policy = days <= window
                rma.policy_note = '%s days since delivery (window %s days)' % (days, window)

    @api.depends('sale_line_id', 'quantity', 'purchase_line_id', 'supplier_id')
    def _compute_amounts(self):
        for rma in self:
            rma.refund_amount = rma.sale_line_id.price_reduce_taxexcl * rma.quantity if rma.sale_line_id else 0.0
            if rma.purchase_line_id:
                fee = (rma.supplier_id.zivo_ds_restocking_fee_pct or 0.0) / 100.0
                rma.supplier_credit_amount = rma.purchase_line_id.price_unit * rma.quantity * (1 - fee)
            else:
                rma.supplier_credit_amount = 0.0

    @api.depends('refund_amount', 'supplier_credit_amount')
    def _compute_net_loss(self):
        for rma in self:
            rma.net_loss = rma.refund_amount - rma.supplier_credit_amount

    @api.model_create_multi
    def create(self, vals_list):
        AI = self.env['zivo.ds.ai']
        for vals in vals_list:
            if vals.get('name', self.env._('New')) == self.env._('New'):
                vals['name'] = self.env['ir.sequence'].next_by_code('zivo.ds.rma') or self.env._('New')
            if vals.get('reason_text') and not vals.get('reason_code'):
                code, fault = AI._classify_return(vals['reason_text'])
                vals['reason_code'] = code
                vals.setdefault('fault', fault)
        return super().create(vals_list)

    @api.onchange('supplier_id')
    def _onchange_supplier_mode(self):
        if self.supplier_id.zivo_ds_return_mode in ('supplier_return', 'returnless'):
            self.mode = self.supplier_id.zivo_ds_return_mode

    def action_ai_classify(self):
        for rma in self.filtered('reason_text'):
            code, fault = self.env['zivo.ds.ai']._classify_return(rma.reason_text)
            rma.write({'reason_code': code, 'fault': fault})

    def action_approve(self):
        for rma in self:
            if rma.quantity <= 0 or rma.quantity > rma.sale_line_id.product_uom_qty:
                raise UserError(self.env._('Return quantity must be between 0 and the ordered quantity.'))
            rma.state = 'approved'

    def action_reject(self):
        self.write({'state': 'rejected'})

    def _zivo_move_vals(self, move_type, partner, amount_unit, journal_type):
        self.ensure_one()
        journal = self.env['account.journal'].search(
            [('type', '=', journal_type), ('company_id', '=', self.company_id.id)], limit=1)
        line = {'product_id': self.product_id.id, 'quantity': self.quantity, 'price_unit': amount_unit,
                'name': '%s - %s' % (self.name, self.product_id.display_name)}
        if move_type == 'out_refund':
            line['tax_ids'] = [(6, 0, self.sale_line_id.tax_ids.ids)]
        elif self.purchase_line_id:
            line['tax_ids'] = [(6, 0, self.purchase_line_id.tax_ids.ids)]
        return {
            'move_type': move_type, 'partner_id': partner.id, 'journal_id': journal.id,
            'invoice_origin': self.sale_order_id.name, 'ref': self.name, 'zivo_ds_rma_id': self.id,
            'company_id': self.company_id.id, 'invoice_line_ids': [(0, 0, line)],
        }

    def action_claim_supplier(self):
        for rma in self:
            if rma.state != 'approved':
                raise UserError(self.env._('Approve the return first.'))
            if rma.mode == 'restock' or not rma.supplier_id:
                rma.state = 'supplier_claimed'
                continue
            if not rma.within_policy:
                self.env['zivo.ds.exception']._zivo_raise(
                    'return_claim', self.env._('%(rma)s is outside the supplier policy: %(note)s', rma=rma.name,
                                               note=rma.policy_note),
                    sale_order_id=rma.sale_order_id.id, supplier_id=rma.supplier_id.id)
            unit = rma.supplier_credit_amount / rma.quantity if rma.quantity else 0.0
            rma.vendor_refund_id = self.env['account.move'].create(
                rma._zivo_move_vals('in_refund', rma.supplier_id, unit, 'purchase'))
            rma.state = 'supplier_claimed'
        return True

    def action_refund_customer(self):
        for rma in self:
            if rma.state not in ('approved', 'supplier_claimed'):
                raise UserError(self.env._('Approve the return first.'))
            unit = rma.refund_amount / rma.quantity if rma.quantity else 0.0
            partner = rma.sale_order_id.partner_invoice_id or rma.customer_id
            rma.credit_note_id = self.env['account.move'].create(
                rma._zivo_move_vals('out_refund', partner, unit, 'sale'))
            rma.state = 'refunded'
        return True

    def action_close(self):
        self.write({'state': 'closed'})

    def action_open_credit_note(self):
        self.ensure_one()
        move = self.env.context.get('vendor') and self.vendor_refund_id or self.credit_note_id
        return {'type': 'ir.actions.act_window', 'res_model': 'account.move', 'res_id': move.id, 'view_mode': 'form'}
