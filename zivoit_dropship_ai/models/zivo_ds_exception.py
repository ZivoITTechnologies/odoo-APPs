# -*- coding: utf-8 -*-
from odoo import api, fields, models

EXCEPTION_TYPES = [
    ('margin', 'Below margin floor'),
    ('no_supplier', 'No supplier available'),
    ('partial_stock', 'Insufficient supplier stock'),
    ('ack_late', 'Acknowledgement overdue'),
    ('dispatch_late', 'Dispatch overdue'),
    ('tracking_missing', 'Tracking number missing'),
    ('tracking_invalid', 'Invalid tracking number'),
    ('delivery_late', 'Delivery overdue'),
    ('delay_risk', 'High delay risk (AI)'),
    ('bill_mismatch', 'Vendor bill mismatch'),
    ('gst_missing', 'GST Bill-to/Ship-to data missing'),
    ('cost_spike', 'Supplier cost spike'),
    ('return_claim', 'Supplier return claim'),
]

SUGGESTIONS = {
    'margin': 'Re-route to a cheaper supplier, raise the price, or get manager approval.',
    'no_supplier': 'Add a vendor price line or supplier feed for this product, or fulfil from own stock.',
    'partial_stock': 'Split the line, wait for the supplier feed, or source from another supplier.',
    'ack_late': 'Call or email the supplier; re-route the PO if no reply within 4 hours.',
    'dispatch_late': 'Ask the supplier for a dispatch date; tell the customer about the new ETA.',
    'tracking_missing': 'Ask the supplier to upload tracking in the portal or by API.',
    'tracking_invalid': 'Ask the supplier for the correct tracking number before the customer sees it.',
    'delivery_late': 'Open a carrier enquiry and send the customer a proactive update.',
    'delay_risk': 'Contact the supplier now; consider re-routing similar orders.',
    'bill_mismatch': 'Compare the bill with the PO price and quantity; request a corrected bill or credit.',
    'gst_missing': 'Complete Ship-to GSTIN (or URP) and the dispatch-from address before the e-way bill.',
    'cost_spike': 'Check the supplier contract price; switch supplier or update selling prices.',
    'return_claim': 'Follow up the supplier credit note for this return.',
}

SEVERITY_BY_TYPE = {
    'margin': 'high', 'no_supplier': 'high', 'partial_stock': 'medium', 'ack_late': 'medium',
    'dispatch_late': 'high', 'tracking_missing': 'medium', 'tracking_invalid': 'high',
    'delivery_late': 'high', 'delay_risk': 'medium', 'bill_mismatch': 'high',
    'gst_missing': 'high', 'cost_spike': 'medium', 'return_claim': 'low',
}


class ZivoDsException(models.Model):
    _name = 'zivo.ds.exception'
    _description = 'Dropship Exception'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _order = 'severity_rank desc, create_date desc, id desc'

    name = fields.Char('Reference', required=True, copy=False, readonly=True, default=lambda self: self.env._('New'))
    exception_type = fields.Selection(EXCEPTION_TYPES, 'Type', required=True, tracking=True)
    severity = fields.Selection([('low', 'Low'), ('medium', 'Medium'), ('high', 'High')],
                                default='medium', required=True, tracking=True)
    severity_rank = fields.Integer(compute='_compute_severity_rank', store=True)
    state = fields.Selection([
        ('new', 'New'), ('in_progress', 'In Progress'), ('resolved', 'Resolved'), ('cancelled', 'Cancelled'),
    ], default='new', required=True, tracking=True)
    description = fields.Text('Details')
    suggested_action = fields.Text('Suggested Action')
    resolution = fields.Text('Resolution')
    user_id = fields.Many2one('res.users', 'Owner', tracking=True, default=lambda self: self.env.user)
    deadline = fields.Datetime('Deadline')
    company_id = fields.Many2one('res.company', required=True, default=lambda self: self.env.company)
    sale_order_id = fields.Many2one('sale.order', 'Sales Order', index='btree_not_null')
    purchase_order_id = fields.Many2one('purchase.order', 'Purchase Order', index='btree_not_null')
    picking_id = fields.Many2one('stock.picking', 'Transfer', index='btree_not_null')
    move_id = fields.Many2one('account.move', 'Bill / Invoice', index='btree_not_null')
    shipment_id = fields.Many2one('zivo.ds.shipment', 'Shipment', index='btree_not_null')
    product_id = fields.Many2one('product.product', 'Product')
    supplier_id = fields.Many2one('res.partner', 'Supplier', index='btree_not_null')
    customer_id = fields.Many2one('res.partner', 'Customer')
    age_hours = fields.Integer('Age (hours)', compute='_compute_age_hours')

    @api.depends('severity')
    def _compute_severity_rank(self):
        ranks = {'low': 1, 'medium': 2, 'high': 3}
        for rec in self:
            rec.severity_rank = ranks.get(rec.severity, 0)

    def _compute_age_hours(self):
        now = fields.Datetime.now()
        for rec in self:
            rec.age_hours = int((now - rec.create_date).total_seconds() // 3600) if rec.create_date else 0

    @api.model_create_multi
    def create(self, vals_list):
        seq = self.env['ir.sequence']
        for vals in vals_list:
            if vals.get('name', self.env._('New')) == self.env._('New'):
                vals['name'] = seq.next_by_code('zivo.ds.exception') or self.env._('New')
            etype = vals.get('exception_type')
            if etype:
                vals.setdefault('suggested_action', SUGGESTIONS.get(etype))
                vals.setdefault('severity', SEVERITY_BY_TYPE.get(etype, 'medium'))
        return super().create(vals_list)

    @api.model
    def _zivo_raise(self, exception_type, description='', **links):
        """Create an exception unless an open one already exists for the same type and documents."""
        domain = [('exception_type', '=', exception_type), ('state', 'in', ('new', 'in_progress'))]
        for key in ('sale_order_id', 'purchase_order_id', 'picking_id', 'move_id', 'shipment_id', 'product_id'):
            if links.get(key):
                domain.append((key, '=', links[key]))
        existing = self.sudo().search(domain, limit=1)
        if existing:
            return existing
        vals = {'exception_type': exception_type, 'description': description}
        vals.update({k: v for k, v in links.items() if v})
        if 'company_id' not in vals:
            for key, model in (('sale_order_id', 'sale.order'), ('purchase_order_id', 'purchase.order'),
                               ('picking_id', 'stock.picking'), ('move_id', 'account.move')):
                if vals.get(key):
                    vals['company_id'] = self.env[model].browse(vals[key]).company_id.id
                    break
        return self.sudo().create(vals)

    def action_start(self):
        self.write({'state': 'in_progress', 'user_id': self.env.user.id})

    def action_resolve(self):
        self.write({'state': 'resolved'})

    def action_cancel(self):
        self.write({'state': 'cancelled'})

    def action_reopen(self):
        self.write({'state': 'new'})

    def action_open_document(self):
        self.ensure_one()
        for field in ('purchase_order_id', 'sale_order_id', 'picking_id', 'move_id', 'shipment_id'):
            record = self[field]
            if record:
                return {
                    'type': 'ir.actions.act_window', 'res_model': record._name,
                    'res_id': record.id, 'view_mode': 'form', 'target': 'current',
                }
        return False
