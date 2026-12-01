# -*- coding: utf-8 -*-
from datetime import timedelta

from odoo import api, fields, models


class PurchaseOrder(models.Model):
    _inherit = 'purchase.order'

    zivo_ds_is_dropship = fields.Boolean('Dropship PO', copy=False, index=True)
    zivo_ds_ack_state = fields.Selection([
        ('pending', 'Awaiting Acknowledgement'), ('acknowledged', 'Acknowledged'), ('rejected', 'Rejected'),
    ], 'Supplier Acknowledgement', copy=False, tracking=True)
    zivo_ds_ack_deadline = fields.Datetime('Acknowledge By', copy=False)
    zivo_ds_ack_date = fields.Datetime('Acknowledged On', copy=False)
    zivo_ds_dispatch_deadline = fields.Datetime('Dispatch By', copy=False)
    zivo_ds_dispatch_date = fields.Datetime('Dispatched On', copy=False, tracking=True)
    zivo_ds_reject_reason = fields.Char('Rejection Reason', copy=False)
    zivo_ds_delay_risk = fields.Integer('Delay Risk (AI)', copy=False, help='0 to 100, refreshed by the SLA Watchdog.')
    zivo_ds_delay_risk_label = fields.Selection([('low', 'Low'), ('medium', 'Medium'), ('high', 'High')],
                                                'Risk', copy=False)
    zivo_ds_shipment_ids = fields.One2many('zivo.ds.shipment', 'purchase_order_id', 'Shipments')
    zivo_ds_sla_status = fields.Selection([
        ('on_track', 'On Track'), ('at_risk', 'At Risk'), ('breached', 'Breached'), ('done', 'Done'),
    ], compute='_compute_zivo_ds_sla_status', string='SLA')

    @api.depends('zivo_ds_ack_state', 'zivo_ds_ack_deadline', 'zivo_ds_dispatch_deadline', 'zivo_ds_dispatch_date')
    def _compute_zivo_ds_sla_status(self):
        now = fields.Datetime.now()
        for po in self:
            if not po.zivo_ds_is_dropship or po.state not in ('purchase', 'done'):
                po.zivo_ds_sla_status = False
            elif po.zivo_ds_dispatch_date:
                po.zivo_ds_sla_status = 'done'
            elif (po.zivo_ds_ack_state == 'pending' and po.zivo_ds_ack_deadline and now > po.zivo_ds_ack_deadline) \
                    or (po.zivo_ds_dispatch_deadline and now > po.zivo_ds_dispatch_deadline):
                po.zivo_ds_sla_status = 'breached'
            elif po.zivo_ds_delay_risk_label == 'high':
                po.zivo_ds_sla_status = 'at_risk'
            else:
                po.zivo_ds_sla_status = 'on_track'

    def button_confirm(self):
        res = super().button_confirm()
        now = fields.Datetime.now()
        for po in self.filtered(lambda p: p.state == 'purchase'):
            if not po.zivo_ds_is_dropship and po._is_dropshipped():
                po.zivo_ds_is_dropship = True
            if po.zivo_ds_is_dropship and not po.zivo_ds_ack_state:
                partner = po.partner_id.commercial_partner_id
                po.write({
                    'zivo_ds_ack_state': 'pending',
                    'zivo_ds_ack_deadline': now + timedelta(hours=partner.zivo_ds_ack_sla_hours or 24),
                    'zivo_ds_dispatch_deadline': now + timedelta(hours=partner.zivo_ds_dispatch_sla_hours or 48),
                })
        return res

    def action_zivo_ds_acknowledge(self):
        self.write({'zivo_ds_ack_state': 'acknowledged', 'zivo_ds_ack_date': fields.Datetime.now()})
        self.env['zivo.ds.exception'].search([
            ('purchase_order_id', 'in', self.ids), ('exception_type', '=', 'ack_late'),
            ('state', 'in', ('new', 'in_progress'))]).write({'state': 'resolved', 'resolution': 'Supplier acknowledged.'})
        return True

    def action_zivo_ds_reject(self, reason=''):
        self.write({'zivo_ds_ack_state': 'rejected', 'zivo_ds_reject_reason': reason})
        for po in self:
            sale = po.order_line.sale_line_id.order_id[:1]
            self.env['zivo.ds.exception']._zivo_raise(
                'no_supplier', self.env._('%(supplier)s rejected %(po)s. %(reason)s',
                                          supplier=po.partner_id.display_name, po=po.name, reason=reason or ''),
                purchase_order_id=po.id, supplier_id=po.partner_id.id,
                sale_order_id=sale.id or False)
        return True

    def action_zivo_ds_mark_dispatched(self):
        self.write({'zivo_ds_dispatch_date': fields.Datetime.now()})
        self.filtered(lambda p: p.zivo_ds_ack_state == 'pending').action_zivo_ds_acknowledge()
        self.env['zivo.ds.exception'].search([
            ('purchase_order_id', 'in', self.ids), ('exception_type', '=', 'dispatch_late'),
            ('state', 'in', ('new', 'in_progress'))]).write({'state': 'resolved', 'resolution': 'Supplier dispatched.'})
        return True

    def _zivo_ds_dropship_picking(self):
        self.ensure_one()
        return self.picking_ids.filtered(lambda p: p.is_dropship and p.state != 'cancel')[:1]

    def _zivo_ds_add_tracking(self, carrier, tracking_ref, eta=False, source='portal'):
        """Used by the portal, the API and the email reader."""
        self.ensure_one()
        picking = self._zivo_ds_dropship_picking()
        if not picking:
            return self.env['zivo.ds.shipment']
        shipment = self.env['zivo.ds.shipment'].sudo().create({
            'picking_id': picking.id, 'carrier_name': carrier or 'other',
            'tracking_ref': (tracking_ref or '').strip(), 'eta': eta or False,
            'source': source, 'state': 'in_transit', 'shipped_date': fields.Datetime.now(),
        })
        if not self.zivo_ds_dispatch_date:
            self.sudo().action_zivo_ds_mark_dispatched()
        return shipment

    # ------------------------------------------------------------------
    # SLA Watchdog
    # ------------------------------------------------------------------
    @api.model
    def _cron_zivo_ds_sla_watchdog(self):
        now = fields.Datetime.now()
        Exc = self.env['zivo.ds.exception']
        AI = self.env['zivo.ds.ai']
        pos = self.search([('zivo_ds_is_dropship', '=', True), ('state', '=', 'purchase')])
        for po in pos:
            sale = po.order_line.sale_line_id.order_id[:1]
            links = dict(purchase_order_id=po.id, supplier_id=po.partner_id.id,
                         sale_order_id=sale.id or False, customer_id=sale.partner_id.id or False)
            if po.zivo_ds_ack_state == 'pending' and po.zivo_ds_ack_deadline and now > po.zivo_ds_ack_deadline:
                Exc._zivo_raise('ack_late', self.env._('%(po)s not acknowledged by %(supplier)s within the SLA.',
                                                       po=po.name, supplier=po.partner_id.display_name),
                                deadline=now + timedelta(hours=4), **links)
            if not po.zivo_ds_dispatch_date and po.zivo_ds_dispatch_deadline and now > po.zivo_ds_dispatch_deadline:
                Exc._zivo_raise('dispatch_late', self.env._('%(po)s has not been dispatched; it was due %(due)s.',
                                                            po=po.name, due=po.zivo_ds_dispatch_deadline),
                                deadline=now + timedelta(hours=8), **links)
            picking = po._zivo_ds_dropship_picking()
            if picking and picking.state == 'done' and not picking.zivo_ds_shipment_ids.filtered('tracking_ref'):
                Exc._zivo_raise('tracking_missing', self.env._('%s was shipped without a tracking number.', picking.name),
                                picking_id=picking.id, **links)
            for shipment in po.zivo_ds_shipment_ids.filtered(
                    lambda s: s.state in ('in_transit', 'out_for_delivery') and s.eta and s.eta < now.date()):
                Exc._zivo_raise('delivery_late', self.env._('%(ref)s was due on %(eta)s.', ref=shipment.tracking_ref,
                                                            eta=shipment.eta),
                                shipment_id=shipment.id, **links)
            if not po.zivo_ds_dispatch_date:
                risk = AI._delay_risk(po)
                po.write({'zivo_ds_delay_risk': risk['score'], 'zivo_ds_delay_risk_label': risk['label']})
                if risk['label'] == 'high':
                    Exc._zivo_raise('delay_risk', risk['explanation'], **links)
        return True
