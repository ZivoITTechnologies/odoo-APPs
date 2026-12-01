# -*- coding: utf-8 -*-
from markupsafe import Markup, escape

from odoo import fields, models
from odoo.exceptions import UserError

from ..models.zivo_ds_shipment import CARRIERS


class ZivoDsEmailReader(models.TransientModel):
    _name = 'zivo.ds.email.reader'
    _description = 'Read Supplier Email (AI)'

    text = fields.Text('Supplier Email / Message', required=True)
    purchase_order_id = fields.Many2one('purchase.order', 'Dropship PO', domain=[('zivo_ds_is_dropship', '=', True)])
    carrier_name = fields.Selection(CARRIERS, 'Carrier')
    tracking_refs = fields.Char('Tracking Numbers', help='Comma separated')
    acknowledged = fields.Boolean('Supplier Acknowledges')
    dispatched = fields.Boolean('Supplier Dispatched')
    rejected = fields.Boolean('Supplier Rejects')
    invoice_ref = fields.Char('Invoice Reference')
    eta = fields.Date('ETA')
    engine = fields.Selection([('rules', 'Offline rules'), ('llm', 'AI provider')], readonly=True)
    summary_html = fields.Html(readonly=True, sanitize=True)
    parsed = fields.Boolean(readonly=True)

    def action_read(self):
        self.ensure_one()
        res = self.env['zivo.ds.ai']._parse_supplier_text(self.text)
        po = self.purchase_order_id
        if not po and res['po_names']:
            po = self.env['purchase.order'].search([('name', '=', res['po_names'][0])], limit=1)
        self.write({
            'purchase_order_id': po.id or False, 'carrier_name': res['carrier'] or 'other',
            'tracking_refs': ', '.join(res['tracking_refs']), 'acknowledged': res['acknowledged'],
            'dispatched': res['dispatched'] or bool(res['tracking_refs']), 'rejected': res['rejected'],
            'invoice_ref': res['invoice_ref'] or False, 'eta': res['eta'] or False, 'engine': res['engine'],
            'parsed': True,
            'summary_html': Markup('<p>Found PO <b>%s</b>, carrier <b>%s</b>, %s tracking number(s). Review and apply.</p>') % (
                escape(po.name or 'none'), escape(dict(CARRIERS).get(res['carrier'] or 'other')), len(res['tracking_refs'])),
        })
        return {'type': 'ir.actions.act_window', 'name': self.env._('Read Supplier Email'), 'res_model': self._name, 'res_id': self.id,
                'view_mode': 'form', 'target': 'new'}

    def action_apply(self):
        self.ensure_one()
        po = self.purchase_order_id
        if not po:
            raise UserError(self.env._('Select the dropship purchase order this message is about.'))
        if self.rejected:
            po.action_zivo_ds_reject(self.env._('From supplier email'))
        elif self.acknowledged and po.zivo_ds_ack_state == 'pending':
            po.action_zivo_ds_acknowledge()
        refs = [r.strip() for r in (self.tracking_refs or '').split(',') if r.strip()]
        for ref in refs:
            po._zivo_ds_add_tracking(self.carrier_name or 'other', ref, self.eta, source='email')
        if self.dispatched and not refs and not po.zivo_ds_dispatch_date:
            po.action_zivo_ds_mark_dispatched()
        if self.invoice_ref:
            po.message_post(body=self.env._('Supplier invoice reference from email: %s', self.invoice_ref))
        po.message_post(body=Markup('<p>%s</p><pre>%s</pre>') % (
            self.env._('Supplier email read by DropShip AI:'), self.text[:2000]))
        return {'type': 'ir.actions.act_window', 'res_model': 'purchase.order', 'res_id': po.id,
                'view_mode': 'form', 'target': 'current'}
