import hashlib
import json
import logging
import uuid
from datetime import timedelta
from zoneinfo import ZoneInfo

from odoo import _, api, fields, models
from odoo.exceptions import UserError
from odoo.tools import float_compare

from odoo.addons.stock_delivery.models.delivery_request_objects import DeliveryPackage

from ..api import ShipStationError, ShipStationTimeout
from .shipstation_account import PACIFIC
from .shipstation_log import independent_env

_logger = logging.getLogger(__name__)

STATUSES = [
    ('none', 'Not Sent'),
    ('exported', 'In ShipStation'),
    ('label', 'Label Ready'),
    ('transit', 'In Transit'),
    ('exception', 'Problem'),
    ('delivered', 'Delivered'),
]


class StockPicking(models.Model):
    _inherit = 'stock.picking'

    ss_account_id = fields.Many2one(
        related='carrier_id.ss_account_id', store=True, index='btree_not_null', string='ShipStation Account')
    ss_status = fields.Selection(STATUSES, 'ShipStation Status', compute='_compute_ss_status', store=True)
    ss_label_ids = fields.One2many('zivoit.shipstation.label', 'picking_id', 'ShipStation Labels')
    ss_label_count = fields.Integer(compute='_compute_ss_label_count')
    ss_service_id = fields.Many2one(
        'zivoit.shipstation.service', 'ShipStation Service', copy=False, domain="[('account_id', '=', ss_account_id)]",
        help="Force this service. Empty: the delivery method and the shipping rules decide.")
    ss_remote_ref = fields.Char('ShipStation ID', copy=False, readonly=True, index='btree_not_null',
                                help="Shipment (API V2) or order (API V1) created in ShipStation.")
    ss_revision = fields.Integer(copy=False)
    ss_payload_hash = fields.Char(copy=False)
    ss_exported_at = fields.Datetime('Sent to ShipStation On', copy=False, readonly=True)
    ss_source_order_id = fields.Char(related='sale_id.ss_order_ref', store=True, string='Imported Order')
    ss_error = fields.Text('ShipStation Error', copy=False, readonly=True)

    @api.depends('ss_remote_ref', 'ss_label_ids.state', 'ss_label_ids.is_return', 'ss_label_ids.tracking_status')
    def _compute_ss_status(self):
        for picking in self:
            statuses = set(picking._ss_active_labels().mapped('tracking_status'))
            if not statuses:
                picking.ss_status = 'exported' if picking.ss_remote_ref else 'none'
            elif statuses & {'exception', 'attempted'}:
                picking.ss_status = 'exception'
            elif statuses == {'delivered'}:
                picking.ss_status = 'delivered'
            elif statuses & {'accepted', 'in_transit', 'out_for_delivery', 'delivered'}:
                picking.ss_status = 'transit'
            else:
                picking.ss_status = 'label'

    @api.depends('ss_label_ids')
    def _compute_ss_label_count(self):
        for picking in self:
            picking.ss_label_count = len(picking.ss_label_ids)

    def _ss_active_labels(self):
        return self.ss_label_ids.filtered(lambda label: label.state != 'voided' and not label.is_return)

    # -- Rules ---------------------------------------------------------------

    def _ss_facts(self):
        self.ensure_one()
        warehouse = self.picking_type_id.warehouse_id
        if self.sale_id:
            value = self.sale_id._compute_amount_total_without_delivery()
        else:
            value = sum(move.product_id.lst_price * move.product_uom_qty for move in self.move_ids)
        return {
            'partner': self.partner_id, 'origin': self._ss_origin(), 'warehouse': warehouse,
            'team': self.sale_id.team_id, 'products': self.move_ids.product_id,
            'weight': self.shipping_weight or self.weight, 'value': value,
        }

    def _ss_chosen_service(self):
        return self.ss_service_id or self.sale_id.ss_service_id

    def _ss_origin(self):
        return self.picking_type_id.warehouse_id.partner_id or self.company_id.partner_id

    # -- Checks --------------------------------------------------------------

    def _ss_preflight(self):
        """Everything the carrier would refuse, found before calling ShipStation."""
        self.ensure_one()
        account = self.ss_account_id.sudo()
        issues = []
        if account.state != 'connected':
            issues.append(_("The ShipStation account is not connected."))
        issues += self._ss_address_issues(self.partner_id, _("Customer"), account.fallback_phone)
        issues += self._ss_address_issues(self._ss_origin(), _("Warehouse"), account.fallback_phone)
        products = self.move_ids.filtered(lambda move: move.state != 'cancel').product_id
        weightless = products.filtered(lambda p: p.type == 'consu' and not p.weight)
        if weightless and not self.shipping_weight:
            issues.append(_("Products without weight: %s", ', '.join(weightless.mapped('display_name'))))
        if self._ss_is_international():
            missing = products.filtered(lambda p: p.type == 'consu' and not p.hs_code)
            if missing:
                issues.append(_("Customs: HS code missing on %s", ', '.join(missing.mapped('display_name'))))
        return issues

    @api.model
    def _ss_address_issues(self, partner, label, fallback_phone=False):
        required = [
            (partner.street, _("street")), (partner.city, _("city")), (partner.country_id, _("country")),
            (partner.phone or partner.commercial_partner_id.phone or fallback_phone, _("phone")),
        ]
        if partner.country_id.code not in ('AE', 'HK', 'IE', 'QA', 'PA'):  # countries without postal codes
            required.append((partner.zip, _("ZIP code")))
        if partner.country_id.state_required or partner.country_id.code in ('US', 'CA', 'AU'):
            required.append((partner.state_id, _("state")))
        missing = [name for value, name in required if not value]
        return [_("%(who)s address: missing %(fields)s", who=label, fields=', '.join(missing))] if missing else []

    def _ss_check_ready(self):
        issues = self._ss_preflight()
        if issues:
            raise UserError(_("%(name)s cannot be shipped yet:\n%(issues)s",
                              name=self.name, issues='\n'.join(f'- {issue}' for issue in issues)))

    def _ss_is_international(self):
        return bool(self.partner_id.country_id) and self.partner_id.country_id != self._ss_origin().country_id

    # -- Payloads ------------------------------------------------------------

    def _ss_packages(self, options):
        """Parcels as plain dictionaries: ounces, inches, declared value and customs lines."""
        self.ensure_one()
        method = self.carrier_id
        box = method.ss_package_type_id
        packed = self.move_line_ids.result_package_id
        if packed:
            parcels = method._get_packages_from_picking(self, box)
        else:
            # Everything in one box. A weight typed by the user is final, otherwise add the empty box.
            commodities = method._get_commodities_from_stock_move_lines(self.move_line_ids)
            typed = self.shipping_weight and float_compare(self.shipping_weight, self.weight_bulk, precision_digits=4) != 0
            parcels = [DeliveryPackage(
                commodities, self.shipping_weight if typed else self.weight_bulk + box.base_weight, box,
                name=self.name, currency=self.company_id.currency_id, picking=self)]
        types = {package.name: package.package_type_id for package in packed}
        return [method._ss_parcel(parcel, types.get(parcel.name) or box, options) for parcel in parcels]

    def _ss_context(self, options):
        """Everything needed to build a payload, whatever the API version."""
        self.ensure_one()
        account = self.ss_account_id.sudo()
        warehouse = self.picking_type_id.warehouse_id
        sale = self.sale_id
        return {
            'account': account,
            'method': self.carrier_id.sudo(),
            'options': options,
            'ship_to': self.partner_id,
            'origin': self._ss_origin(),
            'location': account.warehouse_ids.filtered(lambda w: w.warehouse_id == warehouse)[:1],
            'parcels': self._ss_packages(options),
            'currency': (sale.currency_id or self.company_id.currency_id).name,
            'international': self._ss_is_international(),
            'number': sale.client_order_ref or sale.name or self.name,
            'reference': self.name,
            'date': fields.Date.context_today(self),
        }

    # -- Export --------------------------------------------------------------

    def _ss_export(self):
        """Create (or refresh) the shipment in ShipStation, without buying a label."""
        self.ensure_one()
        if self._ss_active_labels() or self.state in ('done', 'cancel') or self.ss_source_order_id:
            return
        self._ss_check_ready()
        options = self.carrier_id._ss_options(self)
        self._ss_push(self._ss_context(options))

    def _ss_push(self, context):
        """Idempotent: nothing is sent when the content did not change since the last export."""
        account = context['account']
        method = self.carrier_id
        lines = self._ss_order_lines()
        if account.api_version == 'v1':
            payload = method._ss_v1_order(context, lines, self.sale_id, f'odoo-{self.env.cr.dbname}-{self.id}')
        else:
            payload = method._ss_v2_shipment(context)
            payload.update(method._ss_v2_order_part(context, lines, self.sale_id))
        digest = hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()
        if self.ss_remote_ref and self.ss_payload_hash == digest:
            return
        client = account._client()
        revision = self.ss_revision
        if account.api_version == 'v1':
            remote = client.create_order(payload)  # same orderKey: ShipStation updates the order
        else:
            if self.ss_remote_ref:
                revision += 1
                try:
                    client.cancel_shipment(self.ss_remote_ref)
                except ShipStationError as err:
                    if err.retryable:
                        raise
            suffix = f'-R{revision}' if revision else ''
            payload['external_shipment_id'] = f'{self.name[:30]}-{self.id}{suffix}'
            remote = client.create_shipment(payload)
        first = not self.ss_remote_ref
        self.sudo().write({
            'ss_remote_ref': remote['external_id'], 'ss_payload_hash': digest, 'ss_revision': revision,
            'ss_exported_at': fields.Datetime.now(), 'ss_error': False,
        })
        self.message_post(body=_("Sent to ShipStation (%s).", remote['external_id']) if first
                          else _("Updated in ShipStation (%s).", remote['external_id']))

    def _ss_order_lines(self):
        """Products of the delivery with their sale price."""
        lines = []
        for move in self.move_ids.filtered(lambda m: m.state != 'cancel' and m.product_uom_qty):
            sale_line = move.sale_line_id
            quantity = move.product_qty
            price = move.product_id.lst_price
            if sale_line and sale_line.product_uom_qty:
                ordered = sale_line.product_uom_id._compute_quantity(sale_line.product_uom_qty, sale_line.product_id.uom_id)
                if sale_line.product_id == move.product_id and ordered:
                    price = sale_line.price_subtotal / ordered
            lines.append({
                'key': str(move.id), 'product': move.product_id, 'quantity': max(1, round(quantity)), 'price': round(price, 2)})
        return lines

    # -- Rates ---------------------------------------------------------------

    def _ss_get_rates(self, method=None, options=None):
        """(rates, messages, options) for this delivery."""
        self.ensure_one()
        method = method or self.carrier_id
        self._ss_check_ready()
        options = options or method._ss_options(self)
        context = self._ss_context(options)
        account = context['account']
        shipment_id = False
        if account.api_version == 'v2' and self.ss_remote_ref:
            self._ss_push(context)
            shipment_id = self.ss_remote_ref
        rates, errors = method._ss_request_rates(context, shipment_id)
        return rates, errors, options

    # -- Label purchase ------------------------------------------------------

    def _ss_buy(self):
        """Buy the label(s) of this delivery and return the records.

        The rate can be imposed by the comparison wizard through the context.
        """
        self.ensure_one()
        self.env.cr.execute(
            'SELECT id FROM stock_picking WHERE id = %s FOR NO KEY UPDATE SKIP LOCKED', [self.id])
        if not self.env.cr.fetchone():
            raise UserError(_("%s is being processed by another user. Try again in a moment.", self.name))
        account = self.ss_account_id.sudo()
        self._ss_check_ready()
        orphan = self._ss_recover_purchase(0)
        method = self.carrier_id
        options = method._ss_options(self)
        extra = {'is_test': account.test_mode, 'quoted_cost': self._ss_quote(account.currency_id)}
        if account.api_version == 'v1':
            results = self._ss_buy_v1(options, orphan)
        else:
            results = [orphan or self._ss_buy_v2(options)]
        labels = self.env['zivoit.shipstation.label']
        for index, data in enumerate(results):
            labels |= labels._create_from_data(
                account, data, picking=self, **(extra if not index else {'is_test': account.test_mode}))
        if options['rule']:
            options['rule'].sudo().use_count += 1
        self.sudo().ss_error = False
        return labels

    def _ss_best_rate(self, options):
        forced = self.env.context.get('ss_rate')
        if forced:
            return forced
        rates, errors, _options = self._ss_get_rates(options=options)
        rate = self.carrier_id._ss_choose_rate(rates, options)
        if not rate and not (options['service'] and not options['service'].carrier_id.send_rates):
            raise UserError(_("No ShipStation rate for %(name)s.\n%(details)s", name=self.name, details='\n'.join(errors)))
        return rate

    def _ss_buy_v2(self, options):
        account = self.ss_account_id.sudo()
        method = self.carrier_id
        rate = self._ss_best_rate(options)
        if rate:
            self._ss_check_guard(rate['amount'], rate['currency'])
        common = {'label_format': account.label_format, 'layout': account.label_layout}
        if account.address_validation != 'none':
            common['validate_address'] = account.address_validation
        if rate and rate['rate_id'] and not account.test_mode:
            return self._ss_purchase(
                0, rate['shipment_id'], lambda client: client.buy_label(rate_id=rate['rate_id'], **common))
        # Test labels, and carriers which do not publish rates, are bought from the shipment itself.
        shipment = method._ss_v2_shipment(self._ss_context(options))
        if rate:
            shipment.update(carrier_id=rate['carrier_external_id'], service_code=rate['service_code'])
        else:
            shipment.update(carrier_id=options['service'].carrier_id.external_id, service_code=options['service'].code)
        reference = f'{self.name[:30]}-{uuid.uuid4().hex[:10]}'
        shipment['external_shipment_id'] = reference
        return self._ss_purchase(
            0, reference, lambda client: client.buy_label(shipment=shipment, test=account.test_mode, **common))

    def _ss_buy_v1(self, options, orphan=None):
        account = self.ss_account_id.sudo()
        method = self.carrier_id
        rate = None
        if not orphan:
            rate = self._ss_best_rate(options)
            self._ss_check_guard(rate['amount'], rate['currency'])
        context = self._ss_context(options)
        if not self.ss_source_order_id:
            self._ss_push(context)
        order_id = self.ss_source_order_id or self.ss_remote_ref
        results = [orphan] if orphan else []
        for index, parcel in enumerate(context['parcels']):
            if index < len(results):
                rate = rate or {'carrier_code': orphan['carrier_code'], 'service_code': orphan['service_code']}
                continue
            found = self._ss_recover_purchase(index) if index else None
            if found:
                results.append(found)
                continue
            reference = f'{self.name}/{index + 1}'
            payload = method._ss_v1_label(context, parcel, rate, reference)
            payload['testLabel'] = account.test_mode
            # The first parcel closes the ShipStation order, the next ones are added next to it.
            target = order_id if index == 0 else None
            results.append(self._ss_purchase(
                index, f'order:{target}' if target else reference,
                lambda client, payload=payload, target=target: client.buy_label(payload, order_id=target)))
        return results

    def _ss_quote(self, currency):
        """Shipping cost quoted on the order, for the first delivery only."""
        sale = self.sale_id
        if not sale.ss_quoted_cost or sale.ss_label_ids.filtered(lambda l: l.state != 'voided' and not l.is_return):
            return 0.0
        return sale.currency_id._convert(
            sale.ss_quoted_cost, currency, self.company_id, sale.date_order or fields.Date.today())

    def _ss_check_guard(self, amount, currency_name):
        account = self.ss_account_id.sudo()
        currency = self.carrier_id._ss_currency(currency_name)
        quoted = self._ss_quote(currency)
        if not account.price_guard or not quoted or self.env.context.get('ss_ignore_guard'):
            return
        limit = quoted * (1 + account.price_guard / 100)
        if currency.compare_amounts(amount, limit) > 0:
            raise UserError(_(
                "Price guard: %(name)s would cost %(cost).2f %(currency)s, but the shipping was quoted %(quote).2f. "
                "Compare the rates, or ask a shipping manager to confirm.",
                name=self.name, cost=amount, currency=currency.name, quote=quoted))

    def _ss_purchase(self, index, reference, call):
        """Run a paid call, journaled before and after in an independent transaction."""
        account = self.ss_account_id.sudo()
        with independent_env(self.env) as env:
            journal_id = env['zivoit.shipstation.purchase'].sudo().create({
                'account_ref': account.id, 'picking_ref': self.id, 'package_index': index, 'reference': reference}).id

        def update(values):
            with independent_env(self.env) as env:
                env['zivoit.shipstation.purchase'].sudo().browse(journal_id).write(values)
        try:
            result = call(account._client())
        except ShipStationTimeout as err:
            # Unknown outcome: the entry stays pending, and is checked before any new purchase.
            if self.env.context.get('ss_background'):
                raise
            raise UserError(_("ShipStation: %s The purchase will be checked before trying again.", err.message)) from err
        except ShipStationError as err:
            update({'state': 'failed', 'error': err.message})
            if self.env.context.get('ss_background'):
                raise
            raise UserError(_("ShipStation: %s", err.message)) from err
        update({'state': 'bought', 'result': result})
        return result

    def _ss_recover_purchase(self, index):
        """Label already paid for this parcel but unknown to Odoo (rollback or lost answer)."""
        account = self.ss_account_id.sudo()
        entry = self.env['zivoit.shipstation.purchase'].sudo().search([
            ('account_ref', '=', account.id), ('picking_ref', '=', self.id), ('package_index', '=', index),
            ('state', 'in', ('pending', 'bought'))], limit=1)
        if not entry:
            return None
        Label = self.env['zivoit.shipstation.label'].sudo()

        def unknown(data):
            return not data['voided'] and not Label.search_count(
                [('account_id', '=', account.id), ('external_id', '=', data['external_id'])], limit=1)
        if entry.state == 'bought':
            return entry.result if unknown(entry.result) else None
        client = account._client()
        start = entry.create_date - timedelta(minutes=5)
        try:
            if account.api_version == 'v1':
                order_id = entry.reference[6:] if entry.reference.startswith('order:') else None
                local = start.replace(tzinfo=ZoneInfo('UTC')).astimezone(PACIFIC)
                candidates = client.labels_since(local.strftime('%Y-%m-%dT%H:%M:%S'), order_id=order_id)
                matches = [d for d in candidates if order_id or d['reference'] == entry.reference]
            else:
                matches = [d for d in client.labels_since(start)
                           if entry.reference in (d['shipment_id'], d['external_shipment_id'])]
        except ShipStationError as err:
            if self.env.context.get('ss_background'):
                raise
            raise UserError(_("ShipStation: %s", err.message)) from err
        found = next(filter(unknown, matches), None)
        entry.write({'state': 'bought', 'result': found} if found else {'state': 'failed', 'error': 'Not found'})
        return found

    # -- After the label -----------------------------------------------------

    def _ss_after_label(self, labels):
        self.ensure_one()
        documents = labels.attachment_id | labels.form_attachment_id
        if documents and not self.env.context.get('ss_imported'):
            self.message_post(body=_("Shipping documents from ShipStation"), attachment_ids=documents.ids)
        account = self.ss_account_id.sudo()
        label = labels[:1]
        if self.ss_source_order_id and account.api_version == 'v2' and account.has_v1 and not account.test_mode:
            # Tell the marketplace: the label was bought outside of the imported order.
            try:
                account._client('v1').mark_shipped(
                    self.ss_source_order_id, label.carrier_id.code, label.tracking_number, label.ship_date)
            except (ShipStationError, UserError) as err:
                self.message_post(body=_("The marketplace could not be notified: %s", err.args[0]))
        if self.carrier_id.return_label_on_delivery and self.carrier_id.can_generate_return and label.state == 'done':
            try:
                with self.env.cr.savepoint():
                    label.action_create_return()
            except UserError as err:
                self.message_post(body=_("The return label could not be created: %s", err.args[0]))

    def _ss_after_void(self, label):
        self.ensure_one()
        remaining = self._ss_active_labels()
        values = {
            'carrier_tracking_ref': ','.join(filter(None, remaining.mapped('tracking_number'))) or False,
        }
        if not remaining:
            values['carrier_price'] = 0.0
            if self.ss_account_id.api_version == 'v2':
                values.update(ss_remote_ref=False, ss_payload_hash=False, ss_revision=self.ss_revision + 1)
        self.write(values)
        self.message_post(body=_("Label %s voided, refund requested.", label.tracking_number or label.external_id))

    def cancel_shipment(self):
        """The label cancellation already clears the tracking reference: keep its value for the message."""
        ours = self.filtered(lambda p: p.delivery_type == 'zivoit_shipstation')
        for picking in ours:
            picking.carrier_id.cancel_shipment(picking)
            picking.carrier_tracking_ref = False
        return super(StockPicking, self - ours).cancel_shipment()

    def action_cancel(self):
        result = super().action_cancel()
        for picking in self.filtered(lambda p: p.state == 'cancel' and p.ss_remote_ref and p.ss_status == 'exported'):
            account = picking.ss_account_id.sudo()
            try:
                client = account._client()
                if account.api_version == 'v1':
                    client.cancel_order(picking.ss_remote_ref)
                else:
                    client.cancel_shipment(picking.ss_remote_ref)
                picking.message_post(body=_("Cancelled in ShipStation."))
                picking.sudo().ss_remote_ref = False
            except (ShipStationError, UserError) as err:
                picking.message_post(body=_("Could not be cancelled in ShipStation: %s", err.args[0]))
        return result

    # -- Shipments coming from ShipStation -----------------------------------

    @api.model
    def _ss_find(self, account, data):
        """Delivery of a ShipStation shipment."""
        domain = [('ss_account_id', '=', account.id), ('picking_type_code', '=', 'outgoing')]
        if account.api_version == 'v1' and data.get('order_id'):
            picking = self.search(domain + [('ss_remote_ref', '=', data['order_id'])], limit=1)
            return picking or self.search(
                domain + [('ss_source_order_id', '=', data['order_id'])], order='state, id', limit=1)
        if data.get('shipment_id'):
            picking = self.search(domain + [('ss_remote_ref', '=', data['shipment_id'])], limit=1)
            if picking:
                return picking
        external = data.get('external_shipment_id') or ''
        if '-R' in external:
            external = external.rsplit('-R', 1)[0]
        name, _sep, record_id = external.rpartition('-')
        if name and record_id.isdigit():
            return self.search(domain + [('id', '=', int(record_id)), ('name', '=like', f'{name}%')], limit=1)
        return self.browse()

    @api.model
    def _ss_import_label(self, account, data):
        """A label seen in ShipStation: create it, or apply its cancellation."""
        Label = self.env['zivoit.shipstation.label'].sudo()
        label = Label.search([('account_id', '=', account.id), ('external_id', '=', data['external_id'])], limit=1)
        if label:
            if data['voided'] and label.state != 'voided':
                label.state = 'voided'
                if label.picking_id and not label.is_return:
                    label.picking_id._ss_after_void(label)
            return label
        if data['voided']:
            return label
        picking = self._ss_find(account, data)
        if not picking:
            return label  # shipped for something unknown to Odoo
        label = Label._create_from_data(account, data, picking=picking, origin='shipstation',
                                        quoted_cost=picking._ss_quote(account.currency_id))
        if not label.is_return:
            picking._ss_register_shipped(label)
        return label

    @api.model
    def _ss_import_fulfillment(self, account, item):
        """Delivery marked as shipped by hand in ShipStation: tracking without label."""
        if item['voided'] or not item['tracking_number']:
            return
        picking = self._ss_find(account, item)
        if not picking or picking._ss_active_labels() or picking.carrier_tracking_ref:
            return
        picking.write({'carrier_tracking_ref': item['tracking_number'], 'carrier_price': item['cost'], 'ss_error': False})
        picking.message_post(body=_(
            "Marked as shipped in ShipStation with %(carrier)s, tracking %(number)s.",
            carrier=item['carrier_name'] or _("another carrier"), number=item['tracking_number']))
        picking._ss_auto_validate()

    def _ss_register_shipped(self, label):
        self.ensure_one()
        if not self.carrier_tracking_ref:
            self.with_context(ss_imported=True).send_to_shipper()
        self.message_post(
            body=_("Label created in ShipStation: %s", label.tracking_number or ''),
            attachment_ids=(label.attachment_id | label.form_attachment_id).ids)
        self._ss_auto_validate()

    def _ss_auto_validate(self):
        self.ensure_one()
        if not self.ss_account_id.sudo().auto_validate or self.state in ('done', 'cancel'):
            return
        if self.state != 'assigned':
            self.message_post(body=_("Shipped in ShipStation, but the products are not reserved: validate it manually."))
            return
        try:
            with self.env.cr.savepoint():
                for move in self.move_ids.filtered(lambda m: m.state not in ('done', 'cancel')):
                    move.picked = True
                self.with_context(skip_backorder=True, skip_sms=True, skip_pay_on_delivery_notice=True).button_validate()
        except UserError as err:
            self.message_post(body=_("Shipped in ShipStation, but could not be validated: %s", err.args[0]))

    # -- Buttons -------------------------------------------------------------

    def _ss_check_usable(self):
        for picking in self:
            if picking.delivery_type != 'zivoit_shipstation' or not picking.ss_account_id:
                raise UserError(_("%s does not use a ShipStation delivery method.", picking.name))
            if picking.picking_type_code != 'outgoing' or picking.state not in ('assigned', 'done'):
                raise UserError(_("%s is not ready to ship.", picking.name))

    def action_ss_export(self):
        self._ss_check_usable()
        for picking in self:
            if picking.ss_source_order_id:
                raise UserError(_("%s comes from ShipStation: it is already there.", picking.name))
            try:
                picking._ss_export()
            except ShipStationError as err:
                raise UserError(_("ShipStation: %s", err.message)) from err
        return True

    def action_ss_compare(self):
        self.ensure_one()
        self._ss_check_usable()
        if self._ss_active_labels():
            raise UserError(_("%s already has a label. Void it first.", self.name))
        wizard = self.env['zivoit.shipstation.rate.wizard'].create({'picking_id': self.id})
        return wizard._load()

    def action_ss_queue_labels(self):
        """List action: buy the labels of many deliveries in background."""
        pickings = self.filtered(lambda p: p.delivery_type == 'zivoit_shipstation')
        pickings._ss_check_usable()
        todo = pickings.filtered(lambda p: not p._ss_active_labels())
        if not todo:
            raise UserError(_("Select ready ShipStation deliveries without label."))
        for picking in todo:
            self.env['zivoit.shipstation.job']._enqueue(picking.ss_account_id, 'label', picking)
        return todo.ss_account_id[:1]._notify(
            _("%s label(s) queued", len(todo)),
            _("They are bought in background. Then select the same deliveries to print them in one document."))

    def action_ss_print_labels(self):
        labels = self._ss_active_labels()
        if not labels:
            raise UserError(_("These deliveries have no ShipStation label yet."))
        return labels.action_print()

    def action_ss_view_labels(self):
        self.ensure_one()
        action = {
            'type': 'ir.actions.act_window', 'name': _("ShipStation Labels"), 'res_model': 'zivoit.shipstation.label',
            'view_mode': 'list,form', 'domain': [('picking_id', '=', self.id)], 'context': {'create': False},
        }
        if len(self.ss_label_ids) == 1:
            action.update(view_mode='form', res_id=self.ss_label_ids.id)
        return action
