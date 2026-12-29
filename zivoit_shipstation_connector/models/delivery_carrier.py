from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError

from .shipstation_rule import CONFIRMATIONS, INSURANCES, STRATEGIES


class DeliveryCarrier(models.Model):
    _inherit = 'delivery.carrier'

    delivery_type = fields.Selection(
        selection_add=[('zivoit_shipstation', 'ShipStation')],
        ondelete={'zivoit_shipstation': lambda records: records.write({'delivery_type': 'fixed', 'fixed_price': 0})})
    ss_account_id = fields.Many2one('zivoit.shipstation.account', 'ShipStation Account', index='btree_not_null')
    ss_strategy = fields.Selection(STRATEGIES, 'Service Selection', default='cheapest')
    ss_service_id = fields.Many2one(
        'zivoit.shipstation.service', 'Service', domain="[('account_id', '=', ss_account_id)]")
    ss_max_days = fields.Integer('Deliver Within (days)', default=3)
    ss_carrier_ids = fields.Many2many(
        'zivoit.shipstation.carrier', string='Compare Only', domain="[('account_id', '=', ss_account_id)]",
        help="Carriers to compare. Empty means all the carriers of the account.")
    ss_package_id = fields.Many2one(
        'zivoit.shipstation.package', 'Carrier Package', domain="[('account_id', '=', ss_account_id)]")
    ss_package_type_id = fields.Many2one(
        'stock.package.type', 'Default Box', help="Dimensions and empty weight used when products are not put in a pack.")
    ss_confirmation = fields.Selection(CONFIRMATIONS, 'Delivery Confirmation', default='none')
    ss_insurance = fields.Selection(INSURANCES, 'Insurance Provider', default='none')
    ss_use_rules = fields.Boolean('Apply Shipping Rules', default=True)
    ss_customs_contents = fields.Selection([
        ('merchandise', 'Merchandise'), ('documents', 'Documents'), ('gift', 'Gift'),
        ('returned_goods', 'Returned goods'), ('sample', 'Sample')], 'Customs Contents', default='merchandise')
    ss_customs_non_delivery = fields.Selection([
        ('return_to_sender', 'Return to sender'), ('treat_as_abandoned', 'Treat as abandoned')],
        'If Undeliverable', default='return_to_sender')
    ss_saturday = fields.Boolean('Saturday Delivery')

    @api.constrains('delivery_type', 'ss_account_id', 'ss_strategy', 'ss_service_id')
    def _check_shipstation(self):
        for method in self.filtered(lambda m: m.delivery_type == 'zivoit_shipstation'):
            if not method.ss_account_id:
                raise ValidationError(_("Choose the ShipStation account of the delivery method %s.", method.name))
            if method.ss_strategy == 'service' and not method.ss_service_id:
                raise ValidationError(_("Choose the ShipStation service of the delivery method %s.", method.name))
            if method.ss_strategy in ('fastest', 'best_value') and method.ss_account_id.api_version == 'v1':
                raise ValidationError(_("API V1 does not return delivery times: use the cheapest or a fixed service."))

    @api.depends('delivery_type', 'ss_account_id.api_version')
    def _compute_can_generate_return(self):
        super()._compute_can_generate_return()
        for method in self.filtered(lambda m: m.delivery_type == 'zivoit_shipstation'):
            method.can_generate_return = method.ss_account_id.sudo().api_version == 'v2'

    @api.depends('delivery_type')
    def _compute_supports_shipping_insurance(self):
        super()._compute_supports_shipping_insurance()
        self.filtered(lambda m: m.delivery_type == 'zivoit_shipstation').supports_shipping_insurance = True

    def _zivoit_shipstation_get_default_custom_package_code(self):
        return 'package'

    # -- Options -------------------------------------------------------------

    def _ss_options(self, source):
        """How to ship ``source`` (sale order or delivery): method defaults, then the first matching rule,
        then the service explicitly chosen by a user."""
        self.ensure_one()
        method = self.sudo()
        account = method.ss_account_id
        options = {
            'strategy': method.ss_strategy or 'cheapest',
            'service': method.ss_service_id,
            'max_days': method.ss_max_days,
            'carriers': method.ss_carrier_ids or account.carrier_ids,
            'confirmation': method.ss_confirmation or 'none',
            'insurance': method.ss_insurance or 'none',
            'package': method.ss_package_id,
            'rule': self.env['zivoit.shipstation.rule'],
        }
        if method.ss_use_rules:
            rule = self.env['zivoit.shipstation.rule']._find(account, source.sudo()._ss_facts())
            if rule:
                options.update(
                    rule=rule, strategy=rule.strategy, service=rule.service_id, max_days=rule.max_days,
                    carriers=rule.carrier_ids or options['carriers'],
                    confirmation=rule.confirmation or options['confirmation'],
                    insurance=rule.insurance or options['insurance'],
                    package=rule.package_id or options['package'])
        chosen = source.sudo()._ss_chosen_service()
        if chosen and chosen.account_id == account:
            options.update(strategy='service', service=chosen)
        if options['strategy'] == 'service' and options['service']:
            options['carriers'] = options['service'].carrier_id
        return options

    @api.model
    def _ss_choose_rate(self, rates, options):
        """Best rate for the strategy, among valid ones."""
        rates = [rate for rate in rates if rate['valid']]
        strategy = options['strategy']
        if strategy == 'service':
            service = options['service']
            rates = [r for r in rates if r['service_code'] == service.code
                     and r['carrier_external_id'] == service.carrier_id.external_id]
        if not rates:
            return None
        if strategy == 'fastest':
            timed = [r for r in rates if r['days']]
            return min(timed or rates, key=lambda r: (r['days'], r['amount']))
        if strategy == 'best_value':
            timed = [r for r in rates if r['days'] and r['days'] <= options['max_days']]
            if timed:
                return min(timed, key=lambda r: (r['amount'], r['days']))
            timed = [r for r in rates if r['days']]
            return min(timed or rates, key=lambda r: (r['days'], r['amount']))
        return min(rates, key=lambda r: (r['amount'], r['days'] or 99))

    def _ss_currency(self, name):
        account = self.sudo().ss_account_id
        if name:
            found = self.env['res.currency'].sudo().with_context(active_test=False).search([('name', '=', name)], limit=1)
            if found:
                return found
        return account.currency_id

    # -- Provider API --------------------------------------------------------

    def zivoit_shipstation_rate_shipment(self, order):
        failure = {'success': False, 'price': 0.0, 'warning_message': False}
        try:
            rates, errors, options = order._ss_get_rates(self)
        except UserError as err:
            return dict(failure, error_message=str(err.args[0]))
        rate = self._ss_choose_rate(rates, options)
        if not rate:
            message = '\n'.join(errors) or _("ShipStation returned no rate for this address and weight.")
            return dict(failure, error_message=message)
        price = self._ss_currency(rate['currency'])._convert(
            rate['amount'], order.currency_id, order.company_id, order.date_order or fields.Date.today())
        details = rate['service_name']
        if rate['days']:
            details = _("%(service)s, about %(days)s day(s)", service=details, days=rate['days'])
        return {'success': True, 'price': price, 'error_message': False, 'warning_message': details}

    def zivoit_shipstation_send_shipping(self, pickings):
        result = []
        for picking in pickings:
            labels = picking._ss_active_labels() or picking._ss_buy()
            currency = picking.sale_id.currency_id or picking.company_id.currency_id
            price = sum(
                label.currency_id._convert(
                    label.total_cost, currency, picking.company_id, label.ship_date or fields.Date.today())
                for label in labels)
            numbers = ','.join(label.tracking_number.replace(', ', ',') for label in labels if label.tracking_number)
            result.append({'exact_price': price, 'tracking_number': numbers})
            picking._ss_after_label(labels)
        return result

    def zivoit_shipstation_get_tracking_link(self, picking):
        labels = picking.sudo()._ss_active_labels().filtered('tracking_url')
        if len(labels) > 1:
            import json  # noqa: PLC0415
            return json.dumps([[label.tracking_number, label.tracking_url] for label in labels])
        return labels.tracking_url or False

    def zivoit_shipstation_cancel_shipment(self, pickings):
        for picking in pickings:
            for label in picking._ss_active_labels():
                label._void()

    def zivoit_shipstation_get_return_label(self, pickings, tracking_number=None, origin_date=None):
        for picking in pickings:
            source = picking
            if picking.picking_type_code == 'incoming':
                source = picking.move_ids.origin_returned_move_id.picking_id[:1]
            label = source._ss_active_labels()[:1]
            if not label:
                raise UserError(_("No ShipStation label was found for the original delivery."))
            label.action_create_return()
            if source != picking:
                returned = label.return_ids.filtered(lambda l: l.state == 'done')[:1]
                if returned.attachment_id:
                    returned.attachment_id.sudo().copy({'res_id': picking.id})
