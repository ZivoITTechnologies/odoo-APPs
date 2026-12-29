import json
import logging
import secrets
from datetime import timedelta
from zoneinfo import ZoneInfo

from odoo import _, api, fields, models
from odoo.exceptions import UserError
from odoo.tools import html_escape

from ..api import ShipStationError, get_client
from ..api.signature import find_key

_logger = logging.getLogger(__name__)

PACIFIC = ZoneInfo('America/Los_Angeles')


class ShipStationAccount(models.Model):
    _name = 'zivoit.shipstation.account'
    _description = 'ShipStation Account'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _order = 'sequence, id'

    name = fields.Char(required=True, tracking=True)
    sequence = fields.Integer(default=10)
    active = fields.Boolean(default=True)
    color = fields.Integer()
    company_id = fields.Many2one('res.company', required=True, default=lambda self: self.env.company)
    currency_id = fields.Many2one(
        'res.currency', required=True, string='Billing Currency',
        default=lambda self: self.env.ref('base.USD', raise_if_not_found=False) or self.env.company.currency_id,
        help="Currency ShipStation bills this account in. Used when the API does not tell the currency (API V1).")
    state = fields.Selection(
        [('draft', 'Not Connected'), ('connected', 'Connected'), ('error', 'Connection Error')],
        default='draft', required=True, copy=False, tracking=True)
    last_error = fields.Text(copy=False, readonly=True)

    # Credentials
    api_version = fields.Selection(
        [('v2', 'API V2 (recommended)'), ('v1', 'API V1 (legacy)')], 'API Version', default='v2', required=True, tracking=True,
        help="V2 compares all carriers in one call and adds return labels, live tracking and end-of-day manifests.")
    api_key = fields.Char(
        'API Key', copy=False, groups='zivoit_shipstation_connector.group_shipstation_manager')
    api_secret = fields.Char(
        'API Secret', copy=False, groups='zivoit_shipstation_connector.group_shipstation_manager')
    use_v1_orders = fields.Boolean(
        'Add V1 Credentials',
        help="ShipStation only exposes stores and order import on API V1. "
             "Add the V1 key and secret to use them together with API V2.")
    v1_api_key = fields.Char(
        'V1 API Key', copy=False, groups='zivoit_shipstation_connector.group_shipstation_manager')
    v1_api_secret = fields.Char(
        'V1 API Secret', copy=False, groups='zivoit_shipstation_connector.group_shipstation_manager')
    api_url = fields.Char(
        'Custom API URL', copy=False, groups='base.group_system',
        help="Leave empty. Only for testing against a simulated ShipStation server.")
    has_v1 = fields.Boolean(compute='_compute_has_v1')

    # Label defaults
    test_mode = fields.Boolean(
        'Test Labels', tracking=True,
        help="Labels are printed as samples and are not charged. API V1 only supports it for USPS.")
    label_format = fields.Selection([('pdf', 'PDF'), ('png', 'PNG'), ('zpl', 'ZPL (thermal printer)')], default='pdf', required=True)
    label_layout = fields.Selection([('4x6', '4 x 6 in'), ('letter', 'Letter')], default='4x6', required=True)
    address_validation = fields.Selection([
        ('none', 'Do not validate'),
        ('validate_only', 'Validate, block bad addresses'),
        ('validate_and_clean', 'Validate and correct'),
    ], default='validate_and_clean', required=True, help="Address check run by ShipStation while buying the label (API V2, new shipments).")
    fallback_phone = fields.Char(help="Carriers require a recipient phone. Used when the customer has none.")

    # Automation
    auto_export = fields.Boolean(
        'Export Ready Deliveries', default=True,
        help="Send deliveries to ShipStation as soon as they are ready, so that they can also be processed there.")
    auto_sync_shipments = fields.Boolean(
        'Import Shipments', default=True, help="Bring back labels created inside ShipStation: tracking, cost and document.")
    auto_validate = fields.Boolean(
        'Validate Shipped Deliveries', default=True,
        help="Validate the delivery order when ShipStation reports that it shipped.")
    auto_tracking = fields.Boolean('Refresh Tracking', default=True)
    notify_customer = fields.Boolean(
        'Email Tracking Updates', help="Email the customer when the parcel is shipped, out for delivery, delivered or delayed.")
    exception_user_id = fields.Many2one(
        'res.users', 'Shipping Responsible', default=lambda self: self.env.user,
        help="Receives an activity on delivery exceptions, late parcels and low carrier balance.")
    late_days = fields.Integer('Late After (days)', default=2, help="Days after the estimated delivery date before a parcel is flagged late.")
    low_balance = fields.Float('Low Balance Alert', help="Warn when a prepaid carrier balance falls under this amount. 0 disables the alert.")
    price_guard = fields.Float(
        'Price Guard (%)', default=0.0,
        help="Block a label costing more than the quoted shipping cost plus this percentage. 0 disables the control.")
    last_shipment_sync = fields.Datetime(copy=False)

    # Webhooks
    webhook_token = fields.Char(copy=False, readonly=True, default=lambda self: secrets.token_urlsafe(24),
                                groups='zivoit_shipstation_connector.group_shipstation_manager')
    webhook_url = fields.Char(compute='_compute_webhook_url', groups='zivoit_shipstation_connector.group_shipstation_manager')
    webhook_active = fields.Boolean('Real-time Updates', copy=False, readonly=True)
    webhook_ids_json = fields.Char(copy=False)
    verify_signature = fields.Boolean(
        'Verify Signature', default=True, help="Reject V2 webhooks that are not signed by ShipStation.")
    jwks_cache = fields.Text(copy=False)
    last_webhook = fields.Datetime(copy=False, readonly=True)

    # Metadata
    carrier_ids = fields.One2many('zivoit.shipstation.carrier', 'account_id', 'Carriers')
    warehouse_ids = fields.One2many('zivoit.shipstation.warehouse', 'account_id', 'Ship-from Locations')
    store_ids = fields.One2many('zivoit.shipstation.store', 'account_id', 'Stores')
    package_ids = fields.One2many('zivoit.shipstation.package', 'account_id', 'Package Types')
    rule_ids = fields.One2many('zivoit.shipstation.rule', 'account_id', 'Shipping Rules')
    method_ids = fields.One2many('delivery.carrier', 'ss_account_id', 'Delivery Methods')

    # Dashboard
    carrier_count = fields.Integer(compute='_compute_dashboard')
    ready_count = fields.Integer('To Ship', compute='_compute_dashboard')
    transit_count = fields.Integer('In Transit', compute='_compute_dashboard')
    exception_count = fields.Integer('Exceptions', compute='_compute_dashboard')
    delivered_count = fields.Integer('Delivered', compute='_compute_dashboard')
    label_count = fields.Integer('Labels', compute='_compute_dashboard')
    failed_job_count = fields.Integer('Failed Jobs', compute='_compute_dashboard')
    month_cost = fields.Monetary('Spend This Month', compute='_compute_dashboard')

    _webhook_token_uniq = models.Constraint('UNIQUE(webhook_token)', 'The webhook token must be unique.')

    @api.depends('api_version', 'use_v1_orders')
    def _compute_has_v1(self):
        for account in self:
            account.has_v1 = account.api_version == 'v1' or account.use_v1_orders

    @api.depends('webhook_token')
    def _compute_webhook_url(self):
        for account in self:
            account.webhook_url = f'{account.get_base_url()}/shipstation/webhook/{account.webhook_token}'

    def _compute_dashboard(self):
        Label = self.env['zivoit.shipstation.label']
        base = [('account_id', 'in', self.ids), ('state', '=', 'done')]
        month_start = fields.Date.context_today(self).replace(day=1)

        def count(model, domain, field='account_id', aggregate='__count'):
            return {record.id: value for record, value in self.env[model]._read_group(domain, [field], [aggregate])}

        transit = count(Label._name, base + [('tracking_status', 'in', ('unknown', 'accepted', 'in_transit', 'out_for_delivery'))])
        exceptions = count(Label._name, base + [('tracking_status', 'in', ('exception', 'attempted'))])
        delivered = count(Label._name, base + [('tracking_status', '=', 'delivered')])
        labels = count(Label._name, base)
        costs = count(Label._name, base + [('ship_date', '>=', month_start)], aggregate='total_cost:sum')
        failed = count('zivoit.shipstation.job', [('account_id', 'in', self.ids), ('state', '=', 'failed')])
        for account in self:
            account.carrier_count = len(account.carrier_ids)
            account.ready_count = self.env['stock.picking'].search_count(account._ready_domain())
            account.transit_count = transit.get(account.id, 0)
            account.exception_count = exceptions.get(account.id, 0)
            account.delivered_count = delivered.get(account.id, 0)
            account.label_count = labels.get(account.id, 0)
            account.month_cost = costs.get(account.id, 0.0)
            account.failed_job_count = failed.get(account.id, 0)

    def _ready_domain(self):
        return [
            ('ss_account_id', 'in', self.ids), ('state', '=', 'assigned'),
            ('picking_type_code', '=', 'outgoing'), ('ss_status', 'in', ('none', 'exported')),
        ]

    def write(self, vals):
        if {'api_version', 'api_key', 'api_secret', 'api_url', 'v1_api_key', 'v1_api_secret'} & set(vals):
            vals.setdefault('state', 'draft')
        if 'api_version' in vals and any(account.api_version != vals['api_version'] for account in self):
            if self.filtered('webhook_active'):
                raise UserError(_("Disable the real-time updates before switching the API version."))
        return super().write(vals)

    def unlink(self):
        if self.env['zivoit.shipstation.label'].search_count([('account_id', 'in', self.ids)], limit=1):
            raise UserError(_("This account has labels. Archive it instead of deleting it."))
        return super().unlink()

    # -- API access ----------------------------------------------------------

    def _client(self, version=None, max_wait=None):
        """API client for this account. Always built in sudo: users never read the keys."""
        self.ensure_one()
        account = self.sudo()
        version = version or account.api_version
        if version == 'v1' and account.api_version == 'v2':
            key, secret = account.v1_api_key, account.v1_api_secret
        else:
            key, secret = account.api_key, account.api_secret
        if not key or (version == 'v1' and not secret):
            raise UserError(_("Enter the ShipStation API credentials of %s first.", account.name))
        if max_wait is None:
            max_wait = 45 if self.env.context.get('ss_background') else 5
        return get_client(
            version, api_key=key.strip(), api_secret=(secret or '').strip(), base_url=account.api_url or None,
            max_wait=max_wait, logger=self.env['zivoit.shipstation.log']._logger_for(account))

    def _call(self, method, *args, version=None, **kwargs):
        """Call the API and turn technical errors into readable user errors."""
        try:
            return getattr(self._client(version), method)(*args, **kwargs)
        except ShipStationError as err:
            if self.env.context.get('ss_background'):
                raise
            raise UserError(_("ShipStation: %s", err.message)) from err

    def _require_v2(self, feature):
        self.ensure_one()
        if self.api_version != 'v2':
            raise UserError(_("%s requires ShipStation API V2.", feature))

    # -- Buttons -------------------------------------------------------------

    def action_connect(self):
        """Test the credentials, then load carriers, services, packages and locations."""
        self.ensure_one()
        try:
            self._client().ping()
            if self.api_version == 'v2' and self.use_v1_orders:
                self._client('v1').ping()
        except ShipStationError as err:
            self.write({'state': 'error', 'last_error': err.message})
            return self._notify(_("Connection failed"), err.message, 'danger')
        self.write({'state': 'connected', 'last_error': False})
        self.action_sync_metadata()
        return self._notify(
            _("Connected to ShipStation"),
            _("%(carriers)s carriers and %(services)s services are ready to use.",
              carriers=len(self.carrier_ids), services=len(self.carrier_ids.service_ids)))

    def action_disconnect(self):
        for account in self:
            if account.webhook_active:
                account.action_disable_webhooks()
            account.write({'state': 'draft', 'last_error': False})

    def action_sync_metadata(self):
        for account in self:
            account._sync_carriers(account._call('carriers'))
            account._sync_simple('zivoit.shipstation.warehouse', account._call('warehouses'))
            if account.has_v1:
                account._sync_simple('zivoit.shipstation.store', account._call('stores', version='v1'))
            account._check_balances()
        return True

    def action_import_products(self):
        """Match ShipStation products by SKU and remember their identifier."""
        self.ensure_one()
        Product = self.env['product.product']
        found = {}
        try:
            for item in self._client().products():
                if item['sku'] and item['active']:
                    found[item['sku'].strip()] = item
        except ShipStationError as err:
            raise UserError(_("ShipStation: %s", err.message)) from err
        products = Product.search([
            ('default_code', 'in', list(found)), ('company_id', 'in', (False, self.company_id.id))])
        for product in products:
            product.ss_product_ref = found[product.default_code]['external_id']
        missing = sorted(set(found) - set(products.mapped('default_code')))
        if missing:
            self.message_post(body=_(
                "%(count)s ShipStation SKUs have no product in Odoo: %(skus)s",
                count=len(missing), skus=', '.join(missing[:50])))
        return self._notify(
            _("Products matched"),
            _("%(ok)s products matched by SKU, %(ko)s SKUs not found in Odoo.", ok=len(products), ko=len(missing)),
            'warning' if missing else 'success')

    def action_sync_shipments(self):
        for account in self:
            self.env['zivoit.shipstation.job']._enqueue(account, 'sync_shipments')
        return self._notify(_("Shipment sync queued"), _("New shipments will appear in a moment."))

    def action_enable_webhooks(self):
        self.ensure_one()
        url = self.webhook_url
        if not url.startswith('https://') and not self.sudo().api_url:
            raise UserError(_(
                "ShipStation only calls secure public addresses. The web.base.url of this database is %s: "
                "open Odoo through its public https address and try again.", self.get_base_url()))
        client = self._client()
        ids = {}
        try:
            existing = {(hook['event'], hook['url']): hook['id'] for hook in client.list_webhooks()}
            for event in client.WEBHOOK_EVENTS:
                if event == 'ORDER_NOTIFY' and not any(self.store_ids.mapped('import_orders')):
                    continue
                ids[event] = existing.get((event, url)) or client.subscribe(event, url, f'Odoo - {event}')
        except ShipStationError as err:
            raise UserError(_("ShipStation: %s", err.message)) from err
        self.write({'webhook_ids_json': json.dumps(ids), 'webhook_active': True})
        return self._notify(_("Real-time updates enabled"), _("ShipStation will now notify Odoo instantly."))

    def action_disable_webhooks(self):
        for account in self:
            client = account._client()
            for webhook_id in json.loads(account.webhook_ids_json or '{}').values():
                try:
                    client.unsubscribe(webhook_id)
                except ShipStationError as err:
                    if err.status != 404:
                        raise UserError(_("ShipStation: %s", err.message)) from err
            account.write({'webhook_ids_json': False, 'webhook_active': False})
        return True

    def _notify(self, title, message, kind='success'):
        return {
            'type': 'ir.actions.client', 'tag': 'display_notification',
            'params': {
                'title': title, 'message': message, 'type': kind, 'sticky': kind == 'danger',
                'next': {'type': 'ir.actions.client', 'tag': 'soft_reload'},
            },
        }

    # -- Dashboard links -----------------------------------------------------

    def _open(self, name, model, domain, context=None):
        return {
            'type': 'ir.actions.act_window', 'name': name, 'res_model': model, 'view_mode': 'list,form',
            'domain': domain, 'context': dict(context or {}, create=False),
        }

    def action_view_ready(self):
        return self._open(_("Deliveries to Ship"), 'stock.picking', self._ready_domain())

    def action_view_labels(self):
        action = self.env['ir.actions.act_window']._for_xml_id('zivoit_shipstation_connector.action_shipstation_label')
        context = {f'search_default_{key}': 1 for key in (self.env.context.get('label_filter'),) if key}
        return dict(action, domain=[('account_id', 'in', self.ids)], context=context)

    def action_view_failed_jobs(self):
        return self._open(_("Failed Jobs"), 'zivoit.shipstation.job', [('account_id', 'in', self.ids), ('state', '=', 'failed')])

    def action_view_logs(self):
        return self._open(_("API Logs"), 'zivoit.shipstation.log', [('account_id', 'in', self.ids)])

    # -- Metadata ------------------------------------------------------------

    def _sync_carriers(self, data):
        self.ensure_one()
        Carrier = self.env['zivoit.shipstation.carrier'].sudo().with_context(active_test=False)
        Service = self.env['zivoit.shipstation.service'].sudo().with_context(active_test=False)
        Package = self.env['zivoit.shipstation.package'].sudo().with_context(active_test=False)
        carriers = {c.external_id: c for c in Carrier.search([('account_id', '=', self.id)])}
        packages = {(p.carrier_id.id, p.code): p for p in Package.search([('account_id', '=', self.id)])}
        seen = Carrier
        for item in data:
            values = {key: item[key] for key in (
                'external_id', 'code', 'name', 'nickname', 'account_number', 'requires_funds', 'balance', 'send_rates')}
            values.update(account_id=self.id, active=True)
            carrier = carriers.get(item['external_id'])
            if carrier:
                carrier.write(values)
            else:
                carrier = Carrier.create(values)
            seen |= carrier
            services = {s.code: s for s in Service.search([('carrier_id', '=', carrier.id)])}
            for service in item['services']:
                values = dict(service, carrier_id=carrier.id, active=True)
                if service['code'] in services:
                    services.pop(service['code']).write(values)
                else:
                    Service.create(values)
            Service.browse([s.id for s in services.values()]).write({'active': False})
            for package in item['packages']:
                record = packages.get((carrier.id, package['code']))
                if record:
                    record.write({'name': package['name']})
                else:
                    Package.create(dict(package, account_id=self.id, carrier_id=carrier.id))
        (Carrier.browse([c.id for c in carriers.values()]) - seen).write({'active': False})

    def _sync_simple(self, model, data):
        self.ensure_one()
        Model = self.env[model].sudo().with_context(active_test=False)
        records = {r.external_id: r for r in Model.search([('account_id', '=', self.id)])}
        for item in data:
            values = dict(item, account_id=self.id)
            if item['external_id'] in records:
                records.pop(item['external_id']).write(values)
            else:
                Model.create(values)
        Model.browse([r.id for r in records.values()]).write({'active': False})

    def _check_balances(self):
        for account in self.filtered('low_balance'):
            for carrier in account.carrier_ids.filtered(lambda c: c.requires_funds and c.balance < account.low_balance):
                account._schedule_alert(account, _("Low balance on %s", carrier.display_name), _(
                    "The %(carrier)s balance is %(balance).2f %(currency)s. Add funds to keep printing labels.",
                    carrier=carrier.display_name, balance=carrier.balance, currency=account.currency_id.name))

    def _schedule_alert(self, record, summary, note):
        """One open activity per subject: never flood the responsible user."""
        self.ensure_one()
        user = self.exception_user_id or self.env.ref('base.user_admin')
        if self.env['mail.activity'].sudo().search_count([
            ('res_model', '=', record._name), ('res_id', '=', record.id), ('summary', '=', summary)], limit=1):
            return
        record.sudo().activity_schedule(
            'mail.mail_activity_data_warning', summary=summary, note=html_escape(note), user_id=user.id)

    # -- Webhooks ------------------------------------------------------------

    def _signing_key(self, key_id):
        """Public key of ShipStation, cached. Unknown keys refresh the cache (at most once a minute)."""
        self.ensure_one()
        cache = json.loads(self.jwks_cache or '{}')
        key = find_key(cache.get('jwks'), key_id)
        now = fields.Datetime.now()
        checked = fields.Datetime.to_datetime(cache.get('checked')) if cache.get('checked') else None
        if not key and (not checked or now - checked > timedelta(minutes=1)):
            jwks = self._client('v2').jwks()
            self.jwks_cache = json.dumps({'jwks': jwks, 'checked': fields.Datetime.to_string(now)})
            key = find_key(jwks, key_id)
        return key

    def _process_webhook(self, data):
        """Turn a notification into background jobs, so that ShipStation gets its answer at once."""
        self.ensure_one()
        Job = self.env['zivoit.shipstation.job']
        kind = str(data.get('resource_type') or '').upper()
        if 'TRACK' in kind:
            content = data.get('data') if isinstance(data.get('data'), dict) else data
            numbers = [str(n) for n in (content.get('tracking_number'), data.get('tracking_number')) if n]
            labels = self.env['zivoit.shipstation.label'].sudo().search([
                ('account_id', '=', self.id), ('state', '=', 'done'), ('tracking_number', 'in', numbers)], limit=5)
            for label in labels:
                Job._enqueue(self, 'track', label)
            return
        if kind in ('ORDER_NOTIFY', 'ITEM_ORDER_NOTIFY'):
            if any(self.store_ids.mapped('import_orders')):
                Job._enqueue(self, 'import_orders')
            return
        if self.auto_sync_shipments:
            Job._enqueue(self, 'sync_shipments')

    # -- Shipment import -----------------------------------------------------

    def _sync_shipments(self):
        """Import labels created on ShipStation since the last run (with a safety overlap)."""
        self.ensure_one()
        started = fields.Datetime.now()
        since = (self.last_shipment_sync or started - timedelta(days=7)) - timedelta(minutes=30)
        client = self._client()
        Picking = self.env['stock.picking'].sudo()
        if self.api_version == 'v1':
            local = since.replace(tzinfo=ZoneInfo('UTC')).astimezone(PACIFIC)
            entries = client.labels_since(local.strftime('%Y-%m-%dT%H:%M:%S'))
        else:
            entries = client.labels_since(since)
        for data in entries:
            Picking._ss_import_label(self, data)
        if self.api_version == 'v2':
            for item in client.fulfillments_since(since):
                Picking._ss_import_fulfillment(self, item)
        self.last_shipment_sync = started

    # -- Scheduled actions ---------------------------------------------------

    @api.model
    def _cron_dispatch(self):
        """Queue the recurring work of every connected account."""
        Job = self.env['zivoit.shipstation.job']
        for account in self.sudo().search([('state', '=', 'connected')]):
            if account.auto_export:
                pickings = self.env['stock.picking'].sudo().search(
                    account._ready_domain() + [('ss_status', '=', 'none'), ('ss_source_order_id', '=', False)], limit=500)
                for picking in pickings:
                    Job._enqueue(account, 'export', picking)
            if account.auto_sync_shipments:
                Job._enqueue(account, 'sync_shipments')
            if account.has_v1 and any(account.store_ids.mapped('import_orders')):
                Job._enqueue(account, 'import_orders')
            if account.auto_tracking and account.api_version == 'v2':
                labels = self.env['zivoit.shipstation.label'].sudo()._to_refresh(account)
                for label in labels:
                    Job._enqueue(account, 'track', label)

    @api.model
    def _cron_daily(self):
        for account in self.sudo().search([('state', '=', 'connected')]):
            try:
                with self.env.cr.savepoint():
                    account.with_context(ss_background=True).action_sync_metadata()
            except (ShipStationError, UserError) as err:
                _logger.warning("ShipStation metadata refresh failed for %s: %s", account.name, err)
        self.env['zivoit.shipstation.label'].sudo()._flag_late_parcels()
