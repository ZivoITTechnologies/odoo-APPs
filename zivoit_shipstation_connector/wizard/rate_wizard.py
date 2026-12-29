from odoo import _, api, fields, models
from odoo.exceptions import UserError

from ..api import ShipStationError


class ShipStationRateWizard(models.TransientModel):
    _name = 'zivoit.shipstation.rate.wizard'
    _description = 'Compare ShipStation Rates'

    picking_id = fields.Many2one('stock.picking', readonly=True)
    sale_id = fields.Many2one('sale.order', readonly=True)
    method_id = fields.Many2one('delivery.carrier', 'Delivery Method', domain="[('id', 'in', allowed_method_ids)]")
    allowed_method_ids = fields.Many2many('delivery.carrier', compute='_compute_allowed_methods')
    line_ids = fields.One2many('zivoit.shipstation.rate.line', 'wizard_id', 'Rates')
    rule_name = fields.Char('Applied Rule', readonly=True)
    quoted_cost = fields.Float('Quoted', readonly=True)
    messages = fields.Text(readonly=True)
    issues = fields.Text(readonly=True)
    rate_count = fields.Integer(readonly=True)

    @api.depends('sale_id', 'picking_id')
    def _compute_allowed_methods(self):
        Method = self.env['delivery.carrier']
        for wizard in self:
            company = (wizard.sale_id or wizard.picking_id).company_id
            wizard.allowed_method_ids = Method.search([
                *Method._check_company_domain(company), ('delivery_type', '=', 'zivoit_shipstation'),
                ('ss_account_id.state', '=', 'connected')])

    def _load(self):
        """Fetch the rates of every allowed carrier and show them, best first."""
        self.ensure_one()
        source = self.picking_id or self.sale_id
        method = self.picking_id.carrier_id or self.method_id
        self.method_id = method
        issues = self.picking_id._ss_preflight() if self.picking_id else self.sale_id._ss_preflight(method)
        values = {
            'line_ids': [(5, 0, 0)], 'issues': '\n'.join(issues), 'messages': False, 'rule_name': False, 'rate_count': 0}
        if not issues:
            preferred = method._ss_options(source)
            carriers = preferred['rule'].carrier_ids or method.sudo().ss_carrier_ids or method.sudo().ss_account_id.carrier_ids
            everything = dict(preferred, strategy='cheapest', service=self.env['zivoit.shipstation.service'], carriers=carriers)
            rates, errors, _options = source._ss_get_rates(method, options=everything)
            best = method._ss_choose_rate(rates, preferred)
            valid = [rate for rate in rates if rate['valid']]
            timed = [rate for rate in valid if rate['days']]
            cheapest = min(valid, key=lambda r: r['amount'], default=None)
            fastest = min(timed, key=lambda r: (r['days'], r['amount']), default=None)
            services = {
                (s.carrier_id.external_id, s.code): s for s in method.sudo().ss_account_id.carrier_ids.service_ids}
            lines = []
            for rate in rates:
                service = services.get((rate['carrier_external_id'], rate['service_code']))
                tags = [name for flag, name in (
                    (rate is best, _("Recommended")), (rate is cheapest, _("Cheapest")), (rate is fastest, _("Fastest"))) if flag]
                lines.append((0, 0, {
                    'sequence': 0 if rate is best else 10,
                    'service_id': service.id if service else False,
                    'service_name': rate['service_name'],
                    'carrier_name': service.carrier_id.display_name if service else rate['carrier_code'],
                    'package_code': rate['package_code'],
                    'amount': rate['amount'], 'currency_id': method._ss_currency(rate['currency']).id,
                    'days': rate['days'], 'delivery_date': rate['delivery_date'], 'guaranteed': rate['guaranteed'],
                    'valid': rate['valid'], 'message': rate['message'], 'highlight': ', '.join(tags), 'is_best': rate is best,
                    'raw': rate,
                }))
            values.update(
                line_ids=[(5, 0, 0), *lines], messages='\n'.join(errors), rule_name=preferred['rule'].name, rate_count=len(valid))
            if self.picking_id:
                values['quoted_cost'] = self.picking_id._ss_quote(method.sudo().ss_account_id.currency_id)
        self.write(values)
        return {
            'type': 'ir.actions.act_window', 'name': _("Compare Shipping Rates"), 'res_model': self._name,
            'res_id': self.id, 'view_mode': 'form', 'target': 'new', 'context': {'dialog_size': 'extra-large'},
        }

    def action_refresh(self):
        return self._load()


class ShipStationRateLine(models.TransientModel):
    _name = 'zivoit.shipstation.rate.line'
    _description = 'ShipStation Rate'
    _order = 'sequence, valid desc, amount, id'

    wizard_id = fields.Many2one('zivoit.shipstation.rate.wizard', required=True, ondelete='cascade')
    picking_id = fields.Many2one(related='wizard_id.picking_id')
    sale_id = fields.Many2one(related='wizard_id.sale_id')
    sequence = fields.Integer(default=10)
    service_id = fields.Many2one('zivoit.shipstation.service', 'ShipStation Service', readonly=True)
    carrier_name = fields.Char('Carrier', readonly=True)
    service_name = fields.Char('Service', readonly=True)
    package_code = fields.Char('Package', readonly=True)
    currency_id = fields.Many2one('res.currency', readonly=True)
    amount = fields.Monetary('Total Cost', readonly=True)
    days = fields.Integer(readonly=True)
    delivery_date = fields.Date('Estimated Delivery', readonly=True)
    guaranteed = fields.Boolean(readonly=True)
    valid = fields.Boolean(readonly=True)
    message = fields.Char('Carrier Message', readonly=True)
    highlight = fields.Char(readonly=True, string='Best For')
    is_best = fields.Boolean(readonly=True)
    raw = fields.Json()

    def action_buy(self):
        """Buy the label of the delivery at this exact rate."""
        self.ensure_one()
        picking = self.picking_id
        if not picking or not self.valid:
            raise UserError(_("This rate cannot be used."))
        picking._ss_check_usable()
        if picking._ss_active_labels():
            raise UserError(_("%s already has a label. Void it first.", picking.name))
        manager = self.env.user.has_group('zivoit_shipstation_connector.group_shipstation_manager')
        try:
            picking.sudo().with_context(ss_rate=self.raw, ss_ignore_guard=manager).send_to_shipper()
        except ShipStationError as err:
            raise UserError(_("ShipStation: %s", err.message)) from err
        return picking._ss_active_labels()[:1]._open_form()

    def action_select(self):
        """Keep the service: on the order with its price, or on the delivery for later."""
        self.ensure_one()
        if not self.valid:
            raise UserError(_("This rate cannot be used."))
        if self.picking_id:
            self.picking_id.ss_service_id = self.service_id
            return {'type': 'ir.actions.act_window_close'}
        order, method = self.sale_id, self.wizard_id.method_id
        if order.state not in ('draft', 'sent', 'sale'):
            raise UserError(_("The shipping of this order cannot be changed any more."))
        cost = self.currency_id._convert(
            self.amount, order.currency_id, order.company_id, order.date_order or fields.Date.today())
        price = order.currency_id.round(method._apply_margins(cost, order))
        total = method._compute_currency(order, order._compute_amount_total_without_delivery(), 'pricelist_to_company')
        if method.free_over and total >= method.amount:
            price = 0.0
        order.with_context(ss_quoted_cost=cost).set_delivery_line(method, price)
        order.write({
            'ss_service_id': self.service_id.id, 'recompute_delivery_price': False,
            'delivery_message': _("%(carrier)s %(service)s", carrier=self.carrier_name, service=self.service_name),
        })
        return {'type': 'ir.actions.act_window_close'}
