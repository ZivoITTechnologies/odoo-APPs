# -*- coding: utf-8 -*-
import re

from odoo import api, fields, models

CARRIERS = [
    ('bluedart', 'Blue Dart'), ('delhivery', 'Delhivery'), ('dtdc', 'DTDC'), ('ecom', 'Ecom Express'),
    ('xpressbees', 'Xpressbees'), ('shiprocket', 'Shiprocket'), ('shree_maruti', 'Shree Maruti'),
    ('indiapost', 'India Post'), ('fedex', 'FedEx'), ('dhl', 'DHL'), ('ups', 'UPS'), ('usps', 'USPS'),
    ('other', 'Other'),
]

# Format checks only. A pass means "looks right", not "exists at the carrier".
TRACKING_PATTERNS = {
    'bluedart': r'^\d{8,11}$',
    'delhivery': r'^\d{10,14}$',
    'dtdc': r'^[A-Z]\d{8,10}$|^\d{9,12}$',
    'ecom': r'^\d{9,12}$',
    'xpressbees': r'^\d{12,16}$',
    'shiprocket': r'^[A-Z0-9]{8,20}$',
    'shree_maruti': r'^[A-Z0-9]{8,16}$',
    'indiapost': r'^[A-Z]{2}\d{9}IN$',
    'fedex': r'^\d{12}$|^\d{15}$|^\d{20}$',
    'dhl': r'^\d{10,11}$|^JJD\d{18}$',
    'ups': r'^1Z[A-Z0-9]{16}$',
    'usps': r'^\d{20,22}$|^[A-Z]{2}\d{9}US$',
    'other': r'^[A-Z0-9\-]{6,30}$',
}

TRACKING_URLS = {
    'bluedart': 'https://www.bluedart.com/trackdartresultthirdparty?trackFor=0&trackNo=%s',
    'delhivery': 'https://www.delhivery.com/track/package/%s',
    'dtdc': 'https://www.dtdc.in/tracking.asp?strCnno=%s',
    'shiprocket': 'https://shiprocket.co/tracking/%s',
    'indiapost': 'https://www.indiapost.gov.in/_layouts/15/dop.portal.tracking/trackconsignment.aspx?consignment=%s',
    'fedex': 'https://www.fedex.com/fedextrack/?trknbr=%s',
    'dhl': 'https://www.dhl.com/in-en/home/tracking.html?tracking-id=%s',
    'ups': 'https://www.ups.com/track?tracknum=%s',
    'usps': 'https://tools.usps.com/go/TrackConfirmAction?tLabels=%s',
}


class ZivoDsShipment(models.Model):
    _name = 'zivo.ds.shipment'
    _description = 'Dropship Shipment / Package'
    _inherit = ['mail.thread']
    _order = 'id desc'
    _rec_name = 'tracking_ref'

    picking_id = fields.Many2one('stock.picking', 'Dropship Transfer', required=True, ondelete='cascade', index=True)
    purchase_order_id = fields.Many2one('purchase.order', related='picking_id.purchase_id', store=True, index=True)
    sale_order_id = fields.Many2one('sale.order', related='picking_id.sale_id', store=True, index=True)
    company_id = fields.Many2one('res.company', related='picking_id.company_id', store=True)
    customer_id = fields.Many2one('res.partner', compute='_compute_customer_id', store=True, string='Customer')
    supplier_id = fields.Many2one('res.partner', related='purchase_order_id.partner_id', store=True, string='Supplier')
    carrier_name = fields.Selection(CARRIERS, 'Carrier', required=True, default='other', tracking=True)
    tracking_ref = fields.Char('Tracking Number', tracking=True)
    tracking_url = fields.Char('Tracking Link', compute='_compute_tracking_url')
    package_note = fields.Char('Package Contents')
    state = fields.Selection([
        ('draft', 'Label Created'), ('in_transit', 'In Transit'), ('out_for_delivery', 'Out for Delivery'),
        ('delivered', 'Delivered'), ('exception', 'Carrier Exception'), ('returned', 'Returned to Origin'),
    ], default='draft', required=True, tracking=True)
    source = fields.Selection([('manual', 'Manual'), ('portal', 'Supplier Portal'), ('api', 'API'),
                               ('email', 'Email Reader (AI)')], default='manual')
    is_valid = fields.Boolean('Tracking Valid', readonly=True)
    validation_message = fields.Char('Validation', readonly=True)
    shipped_date = fields.Datetime('Shipped On')
    eta = fields.Date('Expected Delivery')
    delivered_date = fields.Datetime('Delivered On', readonly=True)
    customer_notified = fields.Boolean(readonly=True, copy=False)
    event_ids = fields.One2many('zivo.ds.shipment.event', 'shipment_id', 'Tracking Events')

    @api.depends('picking_id.purchase_id.dest_address_id', 'picking_id.sale_id.partner_shipping_id')
    def _compute_customer_id(self):
        for rec in self:
            rec.customer_id = rec.picking_id._zivo_ds_ship_to() if rec.picking_id else False

    @api.depends('carrier_name', 'tracking_ref')
    def _compute_tracking_url(self):
        for rec in self:
            tpl = TRACKING_URLS.get(rec.carrier_name)
            rec.tracking_url = tpl % rec.tracking_ref if tpl and rec.tracking_ref else False

    def _zivo_validate_tracking(self):
        for rec in self:
            ref = (rec.tracking_ref or '').strip().upper().replace(' ', '')
            if not ref:
                rec.write({'is_valid': False, 'validation_message': self.env._('Missing tracking number')})
                continue
            ok = bool(re.match(TRACKING_PATTERNS.get(rec.carrier_name, TRACKING_PATTERNS['other']), ref))
            msg = self.env._('Format OK for %s', dict(CARRIERS).get(rec.carrier_name)) if ok else \
                self.env._('Does not match the %s format', dict(CARRIERS).get(rec.carrier_name))
            dup = self.search([('id', '!=', rec.id), ('tracking_ref', '=', rec.tracking_ref),
                               ('picking_id', '!=', rec.picking_id.id)], limit=1)
            if ok and dup:
                ok, msg = False, self.env._('Already used on %s', dup.picking_id.name)
            rec.write({'is_valid': ok, 'validation_message': msg})
            if not ok:
                self.env['zivo.ds.exception']._zivo_raise(
                    'tracking_invalid', self.env._('%(ref)s: %(msg)s.', ref=rec.tracking_ref, msg=msg),
                    shipment_id=rec.id, picking_id=rec.picking_id.id, purchase_order_id=rec.purchase_order_id.id,
                    sale_order_id=rec.sale_order_id.id, supplier_id=rec.supplier_id.id, customer_id=rec.customer_id.id)
            else:
                self.env['zivo.ds.exception'].search([
                    ('picking_id', '=', rec.picking_id.id), ('exception_type', '=', 'tracking_missing'),
                    ('state', 'in', ('new', 'in_progress'))]).write({'state': 'resolved'})

    def _zivo_notify_customer(self):
        template = self.env.ref('zivoit_dropship_ai.mail_template_zivo_ds_shipment', raise_if_not_found=False)
        for rec in self.filtered(lambda s: s.is_valid and not s.customer_notified):
            if not rec.company_id.zivo_ds_notify_customer or not template or not rec.customer_id.email:
                continue
            template.send_mail(rec.id)
            rec.customer_notified = True

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get('tracking_ref'):
                vals['tracking_ref'] = vals['tracking_ref'].strip().upper().replace(' ', '')
        records = super().create(vals_list)
        records.filtered('tracking_ref')._zivo_validate_tracking()
        records._zivo_notify_customer()
        return records

    def write(self, vals):
        if vals.get('tracking_ref'):
            vals['tracking_ref'] = vals['tracking_ref'].strip().upper().replace(' ', '')
        res = super().write(vals)
        if 'tracking_ref' in vals or 'carrier_name' in vals:
            self._zivo_validate_tracking()
            self._zivo_notify_customer()
        if vals.get('state') == 'delivered':
            self.filtered(lambda s: not s.delivered_date).write({'delivered_date': fields.Datetime.now()})
        return res

    def action_mark_delivered(self):
        self.write({'state': 'delivered'})
        self.env['zivo.ds.exception'].search([
            ('shipment_id', 'in', self.ids), ('exception_type', '=', 'delivery_late'),
            ('state', 'in', ('new', 'in_progress'))]).write({'state': 'resolved'})

    def action_revalidate(self):
        self._zivo_validate_tracking()

    def _zivo_add_event(self, status, description='', location=''):
        self.ensure_one()
        mapping = {'delivered': 'delivered', 'out_for_delivery': 'out_for_delivery', 'in_transit': 'in_transit',
                   'exception': 'exception', 'returned': 'returned'}
        self.env['zivo.ds.shipment.event'].create({
            'shipment_id': self.id, 'status': status, 'description': description, 'location': location})
        if status in mapping:
            self.write({'state': mapping[status]})


class ZivoDsShipmentEvent(models.Model):
    _name = 'zivo.ds.shipment.event'
    _description = 'Dropship Tracking Event'
    _order = 'event_date desc, id desc'

    shipment_id = fields.Many2one('zivo.ds.shipment', required=True, ondelete='cascade')
    event_date = fields.Datetime('Date', default=fields.Datetime.now, required=True)
    status = fields.Selection([
        ('in_transit', 'In Transit'), ('out_for_delivery', 'Out for Delivery'), ('delivered', 'Delivered'),
        ('exception', 'Exception'), ('returned', 'Returned'), ('info', 'Info'),
    ], default='info', required=True)
    location = fields.Char()
    description = fields.Char()
