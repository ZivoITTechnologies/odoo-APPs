import ipaddress
import logging
from datetime import timedelta
from urllib.parse import urlparse

from odoo import api, fields, models

from ..lib import client as client_lib, queries as Q
from ..lib.client import ShopifyError
from .dashboard import LEGACY_TIMEZONES

_logger = logging.getLogger(__name__)

# The connector cannot work at all without these.
CORE_SCOPES = [
    "read_products", "write_products", "read_inventory", "write_inventory", "read_locations",
    "read_orders", "write_orders", "read_customers",
    "read_merchant_managed_fulfillment_orders", "write_merchant_managed_fulfillment_orders",
]
# Each one unlocks a feature; without it only that feature stops.
FEATURE_SCOPES = [
    ("write_customers", "Customer export to Shopify"),
    ("read_all_orders", "Orders older than 60 days"),
    ("read_assigned_fulfillment_orders", "Fulfilment of orders assigned to other locations"),
    ("write_assigned_fulfillment_orders", "Fulfilment of orders assigned to other locations"),
    ("read_returns", "Returns"),
    ("write_returns", "Returns created from Odoo"),
    ("read_order_edits", "Pushing order edits"),
    ("write_order_edits", "Pushing order edits"),
    ("read_shopify_payments_payouts", "Payouts"),
    ("read_markets", "Markets"),
    ("read_publications", "Publishing to sales channels"),
    ("write_publications", "Publishing to sales channels"),
    ("read_translations", "Translations"),
    ("write_translations", "Translations"),
    ("read_locales", "Store languages"),
]
PERMANENT_SKIPS = ("Test order skipped", "POS order skipped", "Older than the import start date", "Cancelled before import")


class ZivoShopifyHealth(models.Model):
    _name = "zivo.shopify.health"
    _description = "Shopify Store Health Check"
    _order = "sequence, id"

    instance_id = fields.Many2one("zivo.shopify.instance", string="Store", required=True, ondelete="cascade", index=True)
    company_id = fields.Many2one(related="instance_id.company_id", store=True, index=True)
    sequence = fields.Integer(default=10)
    area = fields.Char(required=True)
    status = fields.Selection([("ok", "OK"), ("warning", "Warning"), ("error", "Action Needed")], required=True, default="ok")
    message = fields.Text(required=True)
    fix = fields.Text(string="How to Fix")


class ZivoShopifyOrderSkip(models.Model):
    _name = "zivo.shopify.order.skip"
    _description = "Shopify Order Not Imported"
    _order = "last_seen_at desc, id desc"

    instance_id = fields.Many2one("zivo.shopify.instance", string="Store", required=True, ondelete="cascade", index=True)
    company_id = fields.Many2one(related="instance_id.company_id", store=True, index=True)
    shopify_gid = fields.Char(string="Shopify ID", required=True, index=True)
    name = fields.Char(string="Shopify Order", required=True)
    reason = fields.Char(required=True)
    permanent = fields.Boolean(help="The order will never import with the current settings, so the audit does not retry it.")
    last_seen_at = fields.Datetime(default=fields.Datetime.now)

    _gid_unique = models.Constraint("UNIQUE(instance_id, shopify_gid)", "Order already listed.")

    @api.model
    def _record(self, instance, node, order, status):
        existing = self.search([("instance_id", "=", instance.id), ("shopify_gid", "=", node["id"])], limit=1)
        if order:
            existing.unlink()
            return
        vals = {"name": node["name"], "reason": status, "permanent": status in PERMANENT_SKIPS, "last_seen_at": fields.Datetime.now()}
        if existing:
            existing.write(vals)
        else:
            self.create({**vals, "instance_id": instance.id, "shopify_gid": node["id"]})

    def action_import_now(self):
        for skip in self:
            skip.instance_id._enqueue("import_order", f"Retry {skip.name}", {"gid": skip.shopify_gid},
                                      dedupe_key=f"order:{skip.shopify_gid}", priority=4)
        return True


class ZivoShopifyInstanceHealth(models.Model):
    _inherit = "zivo.shopify.instance"

    health_ids = fields.One2many("zivo.shopify.health", "instance_id", string="Health Checks")
    health_state = fields.Selection(
        [("ok", "Healthy"), ("warning", "Warnings"), ("error", "Action Needed"), ("unknown", "Not Checked")],
        string="Health", compute="_compute_health_state", store=True,
    )
    health_checked_at = fields.Datetime(string="Last Health Check", readonly=True)
    audit_days = fields.Integer(string="Audit Window (days)", default=7)
    auto_audit_orders = fields.Boolean(string="Daily Missing-Order Audit", default=True)
    last_audit_at = fields.Datetime(readonly=True)
    last_audit_checked = fields.Integer(string="Orders Checked", readonly=True)
    last_audit_missing = fields.Integer(string="Missing Orders Found", readonly=True)
    skip_count = fields.Integer(compute="_compute_skip_count")

    @api.depends("health_ids.status")
    def _compute_health_state(self):
        for instance in self:
            statuses = set(instance.health_ids.mapped("status"))
            instance.health_state = next((s for s in ("error", "warning", "ok") if s in statuses), "unknown")

    def _compute_skip_count(self):
        counts = dict(self.env["zivo.shopify.order.skip"]._read_group([("instance_id", "in", self.ids)], ["instance_id"], ["__count"]))
        for instance in self:
            instance.skip_count = counts.get(instance, 0)

    # ------------------------------------------------------------------
    # Pre-flight health check
    # ------------------------------------------------------------------
    def action_health_check(self):
        for instance in self:
            instance._run_health_check()
        if len(self) == 1:
            errors = self.health_ids.filtered(lambda h: h.status == "error")
            warnings = self.health_ids.filtered(lambda h: h.status == "warning")
            if errors:
                return self._notify(self.env._("%s check(s) need action. See the Health tab.", len(errors)), "danger")
            if warnings:
                return self._notify(self.env._("Healthy, with %s warning(s).", len(warnings)), "warning")
            return self._notify(self.env._("Everything is set up correctly."), "success")
        return True

    def _run_health_check(self):
        self.ensure_one()
        results = []

        def add(area, status, message, fix=None):
            results.append({"instance_id": self.id, "sequence": len(results), "area": area, "status": status, "message": message, "fix": fix})

        granted = None
        try:
            client = self._client()
            shop = client.execute(Q.SHOP, expected_cost=10)["shop"]
            add("Connection", "ok", self.env._("Connected to %s", shop["name"]))
            handles = client.execute(Q.ACCESS_SCOPES, expected_cost=10)["currentAppInstallation"]["accessScopes"]
            granted = {scope["handle"] for scope in handles}
        except (ShopifyError, Exception) as error:  # noqa: BLE001 - any failure is reported, never raised
            add("Connection", "error", self.env._("Shopify cannot be reached: %s", str(error)[:200]),
                self.env._("Check the shop domain and credentials, then press Test Connection."))

        if granted is not None:
            # A write scope includes the matching read scope.
            effective = granted | {scope.replace("write_", "read_", 1) for scope in granted if scope.startswith("write_")}
            missing_core = [scope for scope in CORE_SCOPES if scope not in effective]
            if missing_core:
                add("Access Scopes", "error", self.env._("Missing required scopes: %s", ", ".join(missing_core)),
                    self.env._("Add these scopes to the app in the Shopify Dev Dashboard, release a new version and reinstall it on the store."))
            else:
                add("Access Scopes", "ok", self.env._("All required scopes are granted."))
            features = {}
            for scope, feature in FEATURE_SCOPES:
                if scope not in effective:
                    features.setdefault(feature, []).append(scope)
            for feature, scopes in features.items():
                add("Access Scopes", "warning", self.env._("%(feature)s is unavailable: missing %(scopes)s", feature=feature, scopes=", ".join(scopes)),
                    self.env._("Grant the scope only if you use this feature."))

        base = self.env["ir.config_parameter"].sudo().get_param("web.base.url") or ""
        if not self._is_public_https(base):
            add("Webhooks", "warning", self.env._("Odoo is not reachable over public HTTPS (%s), so Shopify cannot deliver webhooks.", base),
                self.env._("Publish Odoo on an HTTPS domain and set web.base.url. Until then, scheduled imports keep data in sync."))
        else:
            unregistered = self.webhook_ids.filtered(lambda w: w.enabled and not w.remote_gid)
            if unregistered:
                add("Webhooks", "warning", self.env._("%s enabled topic(s) are not registered on Shopify.", len(unregistered)),
                    self.env._("Press Sync Webhooks on the store."))
            else:
                add("Webhooks", "ok", self.env._("Webhooks are registered."))

        unmapped = self.location_ids.filtered(lambda l: l.active_on_shopify and l.export_stock and not l.warehouse_ids)
        if not self.location_ids:
            add("Inventory", "warning", self.env._("No Shopify location imported yet."), self.env._("Press Test Connection to import locations."))
        elif unmapped:
            add("Inventory", "warning", self.env._("No warehouse mapped for: %s", ", ".join(unmapped.mapped("name"))),
                self.env._("Map each location to one or more warehouses on the Inventory tab, or turn off its stock export."))
        else:
            add("Inventory", "ok", self.env._("Every location is mapped to a warehouse."))

        if self.auto_import_payouts and not (self.clearing_journal_id and self.payout_journal_id and self.fee_account_id):
            add("Accounting", "warning", self.env._("Payouts are imported, but their journal and accounts are incomplete."),
                self.env._("Press Create Journal and Accounts on the Fulfilment and Accounting tab."))
        else:
            add("Accounting", "ok", self.env._("Accounting settings are complete."))
        gift_cards = self.env["zivo.shopify.transaction"].search_count([
            ("order_id.zivo_instance_id", "=", self.id), ("gift_card_flagged", "=", True), ("payment_id", "=", False)])
        if gift_cards and not self.gift_card_journal_id:
            add("Accounting", "warning", self.env._("%s gift card payment(s) are waiting for a journal.", gift_cards),
                self.env._("Choose a gift card journal on the Fulfilment and Accounting tab."))

        if self.version_older(self.api_version, client_lib.DEFAULT_API_VERSION):
            add("API Version", "warning", self.env._("The store uses API version %(old)s; %(new)s is recommended.", old=self.api_version, new=client_lib.DEFAULT_API_VERSION),
                self.env._("Set API Version to %s on the Connection tab.", client_lib.DEFAULT_API_VERSION))

        if self.sync_translations and not self.language_ids.filtered(lambda l: l.sync and l.lang_id and not l.primary):
            add("Languages", "warning", self.env._("Translation sync is on, but no language is selected."),
                self.env._("Tick Translate for at least one language on the Products tab."))

        suggestions = self.env["zivo.shopify.match"].search_count([("instance_id", "=", self.id), ("state", "=", "suggested")])
        if suggestions:
            add("Products", "warning", self.env._("%s product match(es) are waiting for review.", suggestions),
                self.env._("Open AI > Product Matches and accept or reject them."))
        failed = self.env["zivo.shopify.job"].search_count([("instance_id", "=", self.id), ("state", "=", "failed")])
        if failed:
            add("Sync Queue", "warning", self.env._("%s job(s) have failed.", failed), self.env._("Open Sync > Failed Jobs for the diagnosis of each one."))

        timezone = self.env.user.tz
        if timezone in LEGACY_TIMEZONES:
            add("Your Preferences", "warning", self.env._("Your timezone is %(old)s, an old name that some databases no longer accept.", old=timezone),
                self.env._("Change it to %s in your user preferences so every Odoo report works.", LEGACY_TIMEZONES[timezone]))

        self.health_ids.unlink()
        self.env["zivo.shopify.health"].create(results)
        self.health_checked_at = fields.Datetime.now()

    @staticmethod
    def version_older(current, recommended):
        return bool(current and recommended and current < recommended and current != "unstable")

    @staticmethod
    def _is_public_https(url):
        parsed = urlparse(url or "")
        host = parsed.hostname or ""
        if parsed.scheme != "https" or not host or host == "localhost" or "." not in host:
            return False
        try:
            return ipaddress.ip_address(host).is_global
        except ValueError:
            return True

    @api.model
    def _cron_health_check(self):
        for instance in self._connected():
            try:
                with self.env.cr.savepoint():
                    instance._run_health_check()
            except Exception as error:  # noqa: BLE001
                _logger.warning("Health check failed for store %s: %s", instance.name, error)

    # ------------------------------------------------------------------
    # Missing-order audit
    # ------------------------------------------------------------------
    def action_audit_orders(self):
        self.ensure_one()
        self._enqueue("audit_orders", "Missing-order audit", {}, dedupe_key="audit_orders")
        return self._notify(self.env._("Missing-order audit queued."), "success")

    def action_open_skips(self):
        action = self.env["ir.actions.act_window"]._for_xml_id("zivoit_shopify_connector.action_order_skips")
        action["domain"] = [("instance_id", "in", self.ids)]
        return action

    @api.model
    def _cron_audit_orders(self):
        for instance in self._connected().filtered("auto_audit_orders"):
            instance._enqueue("audit_orders", "Daily missing-order audit", {}, source="cron", dedupe_key="audit_orders")

    def _job_audit_orders(self, job):
        """List every Shopify order of the window and queue the ones Odoo does not have."""
        since = fields.Datetime.now() - timedelta(days=max(self.audit_days, 1))
        if self.import_orders_after and self.import_orders_after > since:
            since = self.import_orders_after
        query = f"created_at:>='{since.strftime('%Y-%m-%dT%H:%M:%SZ')}'"
        remote = list(self._client().iter_connection(Q.ORDER_AUDIT, {"query": query}, ["orders"], expected_cost=260))
        gids = [node["id"] for node in remote]
        known = set(self.env["sale.order"].search([("zivo_instance_id", "=", self.id), ("zivo_shopify_gid", "in", gids)]).mapped("zivo_shopify_gid"))
        known |= set(self.env["zivo.shopify.order.skip"].search([
            ("instance_id", "=", self.id), ("shopify_gid", "in", gids), ("permanent", "=", True)]).mapped("shopify_gid"))
        missing = [node for node in remote if node["id"] not in known]
        for node in missing:
            self._enqueue("import_order", f"Audit: import {node['name']}", {"gid": node["id"]},
                          dedupe_key=f"order:{node['id']}", source=job.source, external_ref=node["id"], priority=6)
        self.write({"last_audit_at": fields.Datetime.now(), "last_audit_checked": len(remote), "last_audit_missing": len(missing)})
        return f"{len(remote)} orders checked, {len(missing)} missing and queued"
