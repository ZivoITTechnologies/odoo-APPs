# -*- coding: utf-8 -*-
import json

from odoo import api, fields, models
from odoo.exceptions import UserError

SOURCES = [
    ('own_stock', 'Own Stock'), ('dropship', 'Dropship'),
    ('insufficient', 'Insufficient Supplier Stock'), ('none', 'No Supplier'),
]


class SaleOrder(models.Model):
    _inherit = 'sale.order'

    zivo_ds_decision_ids = fields.One2many('zivo.ds.routing.decision', 'order_id', 'Sourcing Decisions')
    zivo_ds_margin_approved = fields.Boolean('Low Margin Approved', copy=False, tracking=True)
    zivo_ds_margin_approved_by = fields.Many2one('res.users', 'Approved By', copy=False)
    zivo_ds_has_dropship = fields.Boolean('Has Dropship Lines', compute='_compute_zivo_ds_kpis', store=True)
    zivo_ds_landed_margin_pct = fields.Float('Landed Margin (%)', compute='_compute_zivo_ds_kpis', store=True)
    zivo_ds_exception_count = fields.Integer(compute='_compute_zivo_ds_exception_count')
    zivo_ds_shipment_count = fields.Integer(compute='_compute_zivo_ds_shipment_count')
    zivo_ds_rma_count = fields.Integer(compute='_compute_zivo_ds_rma_count')

    @api.depends('order_line.zivo_ds_source', 'order_line.zivo_ds_landed_cost', 'order_line.price_subtotal')
    def _compute_zivo_ds_kpis(self):
        for order in self:
            lines = order.order_line.filtered(lambda l: l.zivo_ds_source)
            order.zivo_ds_has_dropship = any(l.zivo_ds_source == 'dropship' for l in order.order_line)
            revenue = sum(lines.mapped('price_subtotal'))
            cost = sum(lines.mapped('zivo_ds_landed_cost'))
            order.zivo_ds_landed_margin_pct = ((revenue - cost) / revenue * 100.0) if revenue else 0.0

    def _compute_zivo_ds_exception_count(self):
        data = dict(self.env['zivo.ds.exception']._read_group(
            [('sale_order_id', 'in', self.ids), ('state', 'in', ('new', 'in_progress'))],
            ['sale_order_id'], ['__count']))
        for order in self:
            order.zivo_ds_exception_count = data.get(order, 0)

    def _compute_zivo_ds_shipment_count(self):
        data = dict(self.env['zivo.ds.shipment']._read_group(
            [('sale_order_id', 'in', self.ids)], ['sale_order_id'], ['__count']))
        for order in self:
            order.zivo_ds_shipment_count = data.get(order, 0)

    def _compute_zivo_ds_rma_count(self):
        data = dict(self.env['zivo.ds.rma']._read_group(
            [('sale_order_id', 'in', self.ids)], ['sale_order_id'], ['__count']))
        for order in self:
            order.zivo_ds_rma_count = data.get(order, 0)

    # ------------------------------------------------------------------
    def _zivo_ds_run_engine(self, raise_on_block=True):
        """Run the sourcing engine and margin guard on every storable/consumable line."""
        Rule = self.env['zivo.ds.routing.rule']
        Policy = self.env['zivo.ds.margin.policy']
        Exc = self.env['zivo.ds.exception']
        blocked = []
        for order in self:
            if not order.company_id.zivo_ds_enabled:
                continue
            order.zivo_ds_decision_ids.unlink()
            dropship_route = self.env.ref('stock_dropshipping.route_drop_shipping', raise_if_not_found=False)
            for line in order.order_line.filtered(lambda l: l.product_id.type == 'consu' and not l.display_type):
                if line.zivo_ds_manual:
                    continue
                result = Rule._zivo_source_line(line)
                revenue = order.currency_id._convert(
                    line.price_subtotal, order.company_id.currency_id, order.company_id,
                    order.date_order or fields.Date.today())
                policy = Policy._find_for_line(line)
                fee_pct = (policy.channel_fee_pct + policy.payment_fee_pct) if policy else 0.0
                cost = result['landed_cost'] + revenue * fee_pct / 100.0
                margin = ((revenue - cost) / revenue * 100.0) if revenue else 0.0
                floor = policy.min_margin_pct if policy else order.company_id.zivo_ds_min_margin_pct
                action = policy.action if policy else order.company_id.zivo_ds_margin_action
                margin_ok = result['source'] not in ('own_stock', 'dropship') or margin >= floor
                line_vals = {
                    'zivo_ds_source': result['source'],
                    'zivo_ds_landed_cost': cost,
                    'zivo_ds_margin_pct': margin,
                    'zivo_ds_supplierinfo_id': result['seller'].id or False,
                    'zivo_ds_reason': result['reason'],
                }
                if result['source'] == 'dropship' and dropship_route:
                    line_vals['route_ids'] = [(6, 0, dropship_route.ids)]
                elif result['source'] == 'own_stock' and order.warehouse_id.delivery_route_id:
                    line_vals['route_ids'] = [(6, 0, order.warehouse_id.delivery_route_id.ids)]
                line.write(line_vals)
                self.env['zivo.ds.routing.decision'].create({
                    'sale_line_id': line.id, 'order_id': order.id, 'product_id': line.product_id.id,
                    'quantity': result['qty'], 'source': result['source'],
                    'partner_id': result['seller'].partner_id.id or False,
                    'supplierinfo_id': result['seller'].id or False,
                    'rule_id': result['rule'].id or False, 'strategy': result['strategy'],
                    'landed_cost': cost, 'revenue': revenue, 'margin_pct': margin, 'margin_ok': margin_ok,
                    'reason': result['reason'], 'candidates_json': json.dumps(result['candidates']),
                })
                if result['source'] in ('none', 'insufficient'):
                    Exc._zivo_raise(
                        'no_supplier' if result['source'] == 'none' else 'partial_stock',
                        result['reason'], sale_order_id=order.id, product_id=line.product_id.id,
                        customer_id=order.partner_id.id)
                if not margin_ok:
                    msg = self.env._('%(product)s: landed margin %(margin).1f%% is below the %(floor).1f%% floor.',
                                     product=line.product_id.display_name, margin=margin, floor=floor)
                    if action == 'block' and not order.zivo_ds_margin_approved:
                        blocked.append((order, msg))
                    else:
                        Exc._zivo_raise('margin', msg, sale_order_id=order.id, product_id=line.product_id.id,
                                        supplier_id=result['seller'].partner_id.id or False,
                                        customer_id=order.partner_id.id)
        if blocked and raise_on_block:
            raise UserError(self.env._(
                'Margin Guard stopped this confirmation:\n%(lines)s\n\nRe-route the line, change the price, '
                'or ask a DropShip Manager to approve the low margin.',
                lines='\n'.join('- %s: %s' % (o.name, m) for o, m in blocked)))
        return blocked

    def action_confirm(self):
        self._zivo_ds_run_engine(raise_on_block=True)
        res = super().action_confirm()
        self._zivo_ds_after_confirm()
        return res

    def _zivo_ds_after_confirm(self):
        purchases = self.order_line.purchase_line_ids.order_id.filtered(lambda p: p._is_dropshipped())
        purchases.write({'zivo_ds_is_dropship': True})
        for po in purchases:
            if po.company_id.zivo_ds_auto_confirm_po and po.state in ('draft', 'sent'):
                po.button_confirm()

    def action_zivo_ds_check_sourcing(self):
        """Preview the engine on a quotation without confirming it."""
        blocked = self._zivo_ds_run_engine(raise_on_block=False)
        message = self.env._('Sourcing checked. %(n)s line(s) below the margin floor.', n=len(blocked)) if blocked \
            else self.env._('Sourcing checked. All lines pass the margin floor.')
        return {
            'type': 'ir.actions.client', 'tag': 'display_notification',
            'params': {'title': self.env._('Smart Sourcing Engine'), 'message': message,
                       'type': 'warning' if blocked else 'success', 'sticky': False,
                       'next': {'type': 'ir.actions.act_window_close'}},
        }

    def action_zivo_ds_approve_margin(self):
        if not self.env.user.has_group('zivoit_dropship_ai.group_zivo_ds_manager'):
            raise UserError(self.env._('Only a DropShip Manager can approve a low margin.'))
        for order in self:
            order.write({'zivo_ds_margin_approved': True, 'zivo_ds_margin_approved_by': self.env.user.id})
            order.message_post(body=self.env._('Low landed margin approved by %s.', self.env.user.name))
        return True

    def action_zivo_ds_view_exceptions(self):
        self.ensure_one()
        action = self.env['ir.actions.act_window']._for_xml_id('zivoit_dropship_ai.action_zivo_ds_exception')
        action['domain'] = [('sale_order_id', '=', self.id)]
        action['context'] = {}
        return action

    def action_zivo_ds_view_shipments(self):
        self.ensure_one()
        action = self.env['ir.actions.act_window']._for_xml_id('zivoit_dropship_ai.action_zivo_ds_shipment')
        action['domain'] = [('sale_order_id', '=', self.id)]
        action['context'] = {}
        return action

    def action_zivo_ds_view_rma(self):
        self.ensure_one()
        action = self.env['ir.actions.act_window']._for_xml_id('zivoit_dropship_ai.action_zivo_ds_rma')
        action['domain'] = [('sale_order_id', '=', self.id)]
        action['context'] = {'default_sale_order_id': self.id}
        return action


class SaleOrderLine(models.Model):
    _inherit = 'sale.order.line'

    zivo_ds_source = fields.Selection(SOURCES, 'Fulfilment Source', copy=False, readonly=True)
    zivo_ds_supplierinfo_id = fields.Many2one('product.supplierinfo', 'Chosen Vendor Line', copy=False,
                                              ondelete='set null')
    zivo_ds_supplier_id = fields.Many2one('res.partner', 'Dropship Supplier',
                                          related='zivo_ds_supplierinfo_id.partner_id', store=True)
    zivo_ds_landed_cost = fields.Float('Landed Cost', copy=False, readonly=True)
    zivo_ds_margin_pct = fields.Float('Landed Margin (%)', copy=False, readonly=True)
    zivo_ds_reason = fields.Text('Sourcing Reason', copy=False, readonly=True)
    zivo_ds_manual = fields.Boolean('Manual Route', help='Skip the engine for this line and keep the route set by hand.')

    def _prepare_procurement_values(self):
        values = super()._prepare_procurement_values()
        if self.zivo_ds_source == 'dropship' and self.zivo_ds_supplierinfo_id:
            values['supplierinfo_id'] = self.zivo_ds_supplierinfo_id
        return values
