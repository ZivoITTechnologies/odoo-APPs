from odoo import _, api, fields, models
from odoo.exceptions import UserError


class SaleOrder(models.Model):
    _inherit = 'sale.order'

    ss_service_id = fields.Many2one(
        'zivoit.shipstation.service', 'ShipStation Service', copy=False,
        help="Service chosen when comparing the rates. Used for the deliveries of this order.")
    ss_quoted_cost = fields.Float('Quoted Shipping Cost', copy=False, readonly=True,
                                  help="Carrier cost behind the shipping price, before margin.")
    ss_order_ref = fields.Char('ShipStation Order ID', copy=False, readonly=True, index='btree_not_null')
    ss_store_id = fields.Many2one('zivoit.shipstation.store', 'ShipStation Store', copy=False, readonly=True)
    ss_label_ids = fields.One2many('zivoit.shipstation.label', 'sale_id', 'ShipStation Labels')
    ss_label_count = fields.Integer(compute='_compute_ss_label_count')
    ss_can_compare = fields.Boolean(compute='_compute_ss_can_compare')

    @api.depends('ss_label_ids')
    def _compute_ss_label_count(self):
        for order in self:
            order.ss_label_count = len(order.ss_label_ids)

    @api.depends('company_id', 'state')
    def _compute_ss_can_compare(self):
        companies = self.env['zivoit.shipstation.account'].sudo().search([
            ('state', '=', 'connected'), ('method_ids', '!=', False)]).company_id
        for order in self:
            order.ss_can_compare = order.company_id in companies and order.state in ('draft', 'sent', 'sale')

    def _create_delivery_line(self, carrier, price_unit):
        """Remember the cost behind the price, for the price guard and the cost analysis."""
        line = super()._create_delivery_line(carrier, price_unit)
        for order in self:
            if carrier.delivery_type != 'zivoit_shipstation':
                order.sudo().write({'ss_quoted_cost': 0.0, 'ss_service_id': False})
            elif 'ss_quoted_cost' in self.env.context:
                order.sudo().ss_quoted_cost = self.env.context['ss_quoted_cost']
            else:
                margin = carrier._compute_currency(order, carrier.fixed_margin, 'company_to_pricelist')
                order.sudo().ss_quoted_cost = max(0.0, (price_unit - margin) / ((1 + carrier.margin) or 1.0)) if price_unit else 0.0
        return line

    # -- Same interface as deliveries: rates before confirmation --------------

    def _ss_facts(self):
        self.ensure_one()
        return {
            'partner': self.partner_shipping_id, 'origin': self._ss_origin(), 'warehouse': self.warehouse_id,
            'team': self.team_id, 'products': self._ss_goods().product_id,
            'weight': self.env.context.get('order_weight') or self._get_estimated_weight(),
            'value': self._compute_amount_total_without_delivery(),
        }

    def _ss_goods(self):
        return self.order_line.filtered(
            lambda line: not line.is_delivery and not line.display_type and line.product_id.type == 'consu')

    def _ss_chosen_service(self):
        return self.ss_service_id

    def _ss_origin(self):
        return self.warehouse_id.partner_id or self.company_id.partner_id

    def _ss_preflight(self, method):
        self.ensure_one()
        account = method.sudo().ss_account_id
        Picking = self.env['stock.picking']
        issues = []
        if account.state != 'connected':
            issues.append(_("The ShipStation account is not connected."))
        # Any phone will do for a quotation: only the label needs the real one.
        issues += Picking._ss_address_issues(self.partner_shipping_id, _("Customer"), True)
        issues += Picking._ss_address_issues(self._ss_origin(), _("Warehouse"), True)
        return issues

    def _ss_get_rates(self, method, options=None):
        """(rates, messages, options) for the whole order."""
        self.ensure_one()
        issues = self._ss_preflight(method)
        if issues:
            raise UserError('\n'.join(issues))
        order = self.sudo()
        method = method.sudo()
        options = options or method._ss_options(order)
        account = method.ss_account_id
        origin = order._ss_origin()
        box = method.ss_package_type_id
        context = {
            'account': account, 'method': method, 'options': options,
            'ship_to': order.partner_shipping_id, 'origin': origin,
            'location': account.warehouse_ids.filtered(lambda w: w.warehouse_id == order.warehouse_id)[:1],
            'parcels': [method._ss_parcel(parcel, box, options) for parcel in method._get_packages_from_order(order, box)],
            'currency': order.currency_id.name,
            'international': order.partner_shipping_id.country_id != origin.country_id,
            'number': order.name, 'reference': order.name, 'date': fields.Date.context_today(self),
        }
        rates, errors = method._ss_request_rates(context)
        return rates, errors, options

    # -- Buttons -------------------------------------------------------------

    def action_ss_compare(self):
        self.ensure_one()
        if not self._ss_goods():
            raise UserError(_("Add products to ship first."))
        method = self.carrier_id if self.carrier_id.delivery_type == 'zivoit_shipstation' else False
        if not method:
            methods = self.env['delivery.carrier'].search([
                *self.env['delivery.carrier']._check_company_domain(self.company_id),
                ('delivery_type', '=', 'zivoit_shipstation'), ('ss_account_id.state', '=', 'connected')])
            method = methods.available_carriers(self.partner_shipping_id, self)[:1]
        if not method:
            raise UserError(_("No ShipStation delivery method is available for this address."))
        wizard = self.env['zivoit.shipstation.rate.wizard'].create({'sale_id': self.id, 'method_id': method.id})
        return wizard._load()

    def action_ss_view_labels(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window', 'name': _("Shipments"), 'res_model': 'zivoit.shipstation.label',
            'view_mode': 'list,form', 'domain': [('sale_id', '=', self.id)], 'context': {'create': False},
        }
