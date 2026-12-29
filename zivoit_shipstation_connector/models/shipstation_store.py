import logging
from datetime import timedelta
from zoneinfo import ZoneInfo

from odoo import _, fields, models
from odoo.exceptions import UserError
from odoo.tools import email_normalize

from ..api import ShipStationError
from .shipstation_account import PACIFIC

_logger = logging.getLogger(__name__)


class ShipStationStore(models.Model):
    _name = 'zivoit.shipstation.store'
    _description = 'ShipStation Store'
    _order = 'name, id'

    account_id = fields.Many2one('zivoit.shipstation.account', required=True, ondelete='cascade', index=True)
    company_id = fields.Many2one(related='account_id.company_id', store=True)
    external_id = fields.Char('ShipStation ID', required=True, readonly=True)
    name = fields.Char(required=True, readonly=True)
    marketplace = fields.Char(readonly=True)
    active = fields.Boolean(default=True)

    export_store = fields.Boolean('Receives Odoo Orders', help="API V1: orders exported by Odoo are filed under this store.")
    import_orders = fields.Boolean(help="Create sales orders from the orders of this store waiting for shipment.")
    auto_confirm = fields.Boolean('Confirm Orders', default=True)
    warehouse_id = fields.Many2one('stock.warehouse', domain="[('company_id', '=', company_id)]")
    team_id = fields.Many2one('crm.team', 'Sales Team')
    method_id = fields.Many2one(
        'delivery.carrier', 'Delivery Method',
        domain="[('delivery_type', '=', 'zivoit_shipstation'), ('ss_account_id', '=', account_id)]")
    create_products = fields.Boolean('Create Missing Products', help="Otherwise an order with an unknown SKU is reported and skipped.")
    apply_taxes = fields.Boolean('Apply Odoo Taxes', help="Otherwise the tax charged by the marketplace is added as a line.")
    last_import = fields.Datetime(readonly=True)

    _external_uniq = models.Constraint('UNIQUE(account_id, external_id)', 'This store already exists.')

    def action_import_now(self):
        self.ensure_one()
        if not self.import_orders:
            raise UserError(_("Enable the order import of this store first."))
        self.env['zivoit.shipstation.job']._enqueue(self.account_id, 'import_orders')
        return self.account_id._notify(_("Order import queued"), _("New orders will appear in Sales in a moment."))

    # -- Import --------------------------------------------------------------

    def _import_orders(self):
        for store in self:
            started = fields.Datetime.now()
            since = (store.last_import or started - timedelta(days=7)) - timedelta(minutes=30)
            local = since.replace(tzinfo=ZoneInfo('UTC')).astimezone(PACIFIC)
            client = store.account_id._client('v1')
            for data in client.orders(
                storeId=int(store.external_id), orderStatus='awaiting_shipment',
                modifyDateStart=local.strftime('%Y-%m-%dT%H:%M:%S'), sortBy='ModifyDate', sortDir='ASC',
            ):
                try:
                    with self.env.cr.savepoint():
                        store._import_order(data)
                except (UserError, ShipStationError) as err:
                    store.account_id._schedule_alert(
                        store.account_id, _("ShipStation order %s not imported", data.get('orderNumber')), str(err.args[0]))
            store.last_import = started

    def _import_order(self, data):
        self.ensure_one()
        Order = self.env['sale.order'].sudo().with_company(self.company_id)
        reference = str(data['orderId'])
        existing = Order.search([('ss_order_ref', '=', reference), ('company_id', '=', self.company_id.id)], limit=1)
        # Orders sent by Odoo come back through the API: never import our own.
        ours = self.env['stock.picking'].sudo().search_count(
            [('ss_account_id', '=', self.account_id.id), ('ss_remote_ref', '=', reference)], limit=1)
        if existing or ours or str(data.get('orderKey') or '').startswith('odoo-'):
            return existing
        customer = self._find_or_create_partner(data.get('billTo') or {}, data.get('customerEmail'))
        recipient = self._find_or_create_partner(data.get('shipTo') or {}, data.get('customerEmail'), parent=customer)
        lines = [self._prepare_line(item) for item in data.get('items') or [] if item.get('quantity')]
        if not lines:
            raise UserError(_("The order has no line."))
        extra = self._prepare_extra_lines(data)
        currency = self.account_id.currency_id
        pricelist = self.env['product.pricelist'].sudo().search([
            ('currency_id', '=', currency.id), ('company_id', 'in', (False, self.company_id.id))], limit=1)
        if currency != self.company_id.currency_id and not pricelist:
            raise UserError(_("Create a pricelist in %s to import orders in this currency.", currency.name))
        values = {
            'company_id': self.company_id.id,
            'partner_id': customer.id,
            'partner_shipping_id': recipient.id,
            'partner_invoice_id': customer.id,
            'client_order_ref': data.get('orderNumber'),
            'origin': f"{self.marketplace or self.name} {data.get('orderNumber') or ''}".strip(),
            'ss_order_ref': reference,
            'ss_store_id': self.id,
            'note': '\n'.join(filter(None, [data.get('customerNotes'), data.get('giftMessage')])) or False,
            'order_line': [(0, 0, line) for line in lines + extra],
        }
        if currency != self.company_id.currency_id:
            values['pricelist_id'] = pricelist.id
        if self.warehouse_id:
            values['warehouse_id'] = self.warehouse_id.id
        if self.team_id:
            values['team_id'] = self.team_id.id
        method = self.method_id or self.account_id.method_ids[:1]
        if method:
            values['carrier_id'] = method.id
        order = Order.create(values)
        order.message_post(body=_("Imported from ShipStation, store %s.", self.name))
        if self.auto_confirm:
            order.action_confirm()
        return order

    def _prepare_line(self, item):
        product = self._find_product(item)
        line = {
            'product_id': product.id, 'name': item.get('name') or product.display_name,
            'product_uom_qty': item['quantity'], 'price_unit': item.get('unitPrice') or 0.0,
        }
        if not self.apply_taxes:
            line['tax_ids'] = [(5, 0, 0)]
        return line

    def _prepare_extra_lines(self, data):
        """Shipping charged to the customer, and marketplace tax when Odoo does not compute it."""
        lines = []
        shipping = data.get('shippingAmount') or 0.0
        method = self.method_id or self.account_id.method_ids[:1]
        if shipping and method:
            line = {'product_id': method.product_id.id, 'name': _("Shipping"), 'product_uom_qty': 1,
                    'price_unit': shipping, 'is_delivery': True}
            if not self.apply_taxes:
                line['tax_ids'] = [(5, 0, 0)]
            lines.append(line)
        tax = data.get('taxAmount') or 0.0
        if tax and not self.apply_taxes:
            product = self.env.ref('zivoit_shipstation_connector.product_marketplace_tax')
            lines.append({'product_id': product.id, 'name': _("Marketplace tax"), 'product_uom_qty': 1,
                          'price_unit': tax, 'tax_ids': [(5, 0, 0)]})
        return lines

    def _find_product(self, item):
        Product = self.env['product.product'].sudo()
        sku = (item.get('sku') or '').strip()
        product = Product.browse()
        domain = [('company_id', 'in', (False, self.company_id.id))]
        if sku:
            product = Product.search(domain + [('default_code', '=', sku)], limit=1)
        if not product and item.get('upc'):
            product = Product.search(domain + [('barcode', '=', item['upc'])], limit=1)
        if not product and self.create_products and sku:
            weight = item.get('weight') or {}
            product = Product.create({
                'name': item.get('name') or sku, 'default_code': sku, 'type': 'consu', 'is_storable': True,
                'list_price': item.get('unitPrice') or 0.0, 'weight': self._weight_from(weight),
            })
        if not product:
            raise UserError(_("Unknown SKU %(sku)s (%(name)s).", sku=sku or '-', name=item.get('name') or ''))
        return product

    def _weight_from(self, weight):
        reference = {'pounds': 'uom.product_uom_lb', 'ounces': 'uom.product_uom_oz', 'grams': 'uom.product_uom_gram'}.get(
            (weight.get('units') or '').lower())
        if not reference or not weight.get('value'):
            return 0.0
        unit = self.env['product.template']._get_weight_uom_id_from_ir_config_parameter()
        return self.env.ref(reference)._compute_quantity(weight['value'], unit, round=False)

    def _find_or_create_partner(self, address, email=None, parent=None):
        """Reuse the customer (email) and the delivery address (same name, street and ZIP)."""
        Partner = self.env['res.partner'].sudo()
        name = address.get('name') or address.get('company') or email or _("ShipStation customer")
        country = self.env['res.country'].search([('code', '=', (address.get('country') or '').upper())], limit=1)
        state = self.env['res.country.state'].search([
            ('country_id', '=', country.id), ('code', '=', address.get('state'))], limit=1) if country else False
        company_domain = [('company_id', 'in', (False, self.company_id.id))]
        values = {
            'name': name, 'street': address.get('street1'), 'street2': address.get('street2'),
            'city': address.get('city'), 'zip': address.get('postalCode'), 'phone': address.get('phone'),
            'country_id': country.id, 'state_id': state.id if state else False,
        }
        if parent:
            family = parent | parent.child_ids
            same = family.filtered(lambda p: (
                p.name == name and (p.street or '') == (address.get('street1') or '')
                and (p.zip or '') == (address.get('postalCode') or '')))[:1]
            if same:
                return same
            if not parent.street:
                parent.write(values | {'name': parent.name})
                if parent.name == name:
                    return parent
            return Partner.create(dict(values, parent_id=parent.id, type='delivery', email=email))
        normalized = email_normalize(email or '')
        partner = Partner.search(
            company_domain + [('email_normalized', '=', normalized), ('parent_id', '=', False)],
            limit=1) if normalized else Partner.browse()
        return partner or Partner.create(dict(values, email=email))
