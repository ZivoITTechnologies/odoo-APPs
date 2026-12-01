from odoo.tests import tagged

from ..lib.queries import ALL_DOCUMENTS
from .common import ZivoShopifyCommon
from .shopify_mock import NEXT_SCHEMA, estimate_cost, make_line, make_order, make_transaction


@tagged("post_install", "-at_install")
class TestNextApiVersion(ZivoShopifyCommon):

    def test_queries_valid_on_next_api_version(self):
        if NEXT_SCHEMA is None:
            self.skipTest("Next Shopify schema not provided")
        from graphql import parse, validate
        for name, document in ALL_DOCUMENTS.items():
            self.assertEqual(validate(NEXT_SCHEMA, parse(document)), [], name)
            self.assertLessEqual(estimate_cost(NEXT_SCHEMA, document), 1000, name)


@tagged("post_install", "-at_install")
class TestHealthCheck(ZivoShopifyCommon):

    def check(self):
        self.instance._run_health_check()
        return {(line.area, line.status): line for line in self.instance.health_ids}

    def test_full_scopes_are_ok(self):
        lines = self.check()
        self.assertIn(("Connection", "ok"), lines)
        self.assertIn(("Access Scopes", "ok"), lines)
        self.assertFalse(self.instance.health_ids.filtered(lambda l: l.area == "Access Scopes" and l.status != "ok"))

    def test_write_scope_implies_read(self):
        self.assertNotIn("read_products", self.shop.scopes)
        self.assertIn(("Access Scopes", "ok"), self.check())

    def test_missing_core_scope_is_an_error(self):
        self.shop.scopes.remove("write_orders")
        lines = self.check()
        error = lines[("Access Scopes", "error")]
        self.assertIn("read_orders", error.message)
        self.assertIn("write_orders", error.message)
        self.assertEqual(self.instance.health_state, "error")

    def test_missing_feature_scope_is_a_warning(self):
        self.shop.scopes.remove("read_shopify_payments_payouts")
        self.check()
        warning = self.instance.health_ids.filtered(lambda l: l.area == "Access Scopes" and l.status == "warning" and "Payouts" in l.message)
        self.assertTrue(warning)
        self.assertIn("read_shopify_payments_payouts", warning.message)

    def test_unreachable_store(self):
        self.shop.queue = [(500, {}, {})] * 12
        lines = self.check()
        self.assertIn(("Connection", "error"), lines)

    def test_private_url_warns_about_webhooks(self):
        self.env["ir.config_parameter"].sudo().set_param("web.base.url", "http://localhost:8069")
        self.assertIn(("Webhooks", "warning"), self.check())

    def test_public_https_checks_registration(self):
        self.env["ir.config_parameter"].sudo().set_param("web.base.url", "https://erp.example.com")
        self.instance._ensure_webhook_rows()
        self.assertIn(("Webhooks", "warning"), self.check())
        self.instance.action_register_webhooks()
        self.assertIn(("Webhooks", "ok"), self.check())

    def test_public_url_rules(self):
        Instance = type(self.instance)
        self.assertTrue(Instance._is_public_https("https://erp.example.com"))
        self.assertFalse(Instance._is_public_https("https://10.0.0.5"))
        self.assertFalse(Instance._is_public_https("https://odoo"))
        self.assertFalse(Instance._is_public_https("http://erp.example.com"))

    def test_unmapped_location(self):
        self.location.warehouse_ids = False
        warning = self.check()[("Inventory", "warning")]
        self.assertIn("Main Hub", warning.message)

    def test_incomplete_accounting(self):
        self.assertIn(("Accounting", "warning"), self.check())
        self.instance.action_setup_accounting()
        self.assertIn(("Accounting", "ok"), self.check())

    def test_old_api_version(self):
        self.instance.api_version = "2025-10"
        self.assertIn(("API Version", "warning"), self.check())

    def test_legacy_timezone(self):
        self.env.user.tz = "Asia/Calcutta"
        warning = self.check()[("Your Preferences", "warning")]
        self.assertIn("Asia/Kolkata", warning.fix)

    def test_lines_are_replaced(self):
        self.check()
        count = len(self.instance.health_ids)
        self.check()
        self.assertEqual(len(self.instance.health_ids), count)

    def test_cron_survives_failures(self):
        self.shop.queue = [(500, {}, {})] * 12
        self.env["zivo.shopify.instance"]._cron_health_check()

    def test_setup_wizard_reports_health(self):
        wizard = self.env["zivo.shopify.setup.wizard"].create({"name": "W", "shop_domain": "w-shop", "client_id": "a", "client_secret": "b", "import_products": False})
        wizard.action_connect()
        wizard.action_finish()
        self.assertIn("Health check", wizard.summary)


@tagged("post_install", "-at_install")
class TestOrderAudit(ZivoShopifyCommon):

    def setUp(self):
        super().setUp()
        self.stock_product()

    def test_missing_order_is_queued_and_imported(self):
        self.import_order(make_order(gid="1"))
        self.shop.orders["gid://shopify/Order/2"] = make_order(gid="2")
        self.instance.action_audit_orders()
        self.run_queue()
        self.assertFalse(self.jobs("failed"), self.jobs("failed").mapped("error_message"))
        self.assertEqual((self.instance.last_audit_checked, self.instance.last_audit_missing), (2, 1))
        self.assertTrue(self.env["sale.order"].search([("zivo_shopify_gid", "=", "gid://shopify/Order/2")]))

    def test_skipped_order_is_logged_and_not_retried(self):
        node = make_order(gid="3", test=True)
        self.shop.orders[node["id"]] = node
        self.instance._enqueue("import_order", "t", {"gid": node["id"]})
        self.run_queue()
        skip = self.env["zivo.shopify.order.skip"].search([("instance_id", "=", self.instance.id)])
        self.assertEqual((skip.name, skip.reason, skip.permanent), ("#3", "Test order skipped", True))
        self.instance.action_audit_orders()
        self.run_queue()
        self.assertEqual(self.instance.last_audit_missing, 0)

    def test_waiting_payment_is_retried_and_cleared(self):
        self.instance.order_status_filter = "paid"
        node = make_order(gid="4", displayFinancialStatus="PENDING", transactions=[])
        self.shop.orders[node["id"]] = node
        self.instance._enqueue("import_order", "t", {"gid": node["id"]})
        self.run_queue()
        skip = self.env["zivo.shopify.order.skip"].search([("instance_id", "=", self.instance.id)])
        self.assertFalse(skip.permanent)
        node["displayFinancialStatus"] = "PAID"
        self.instance.action_audit_orders()
        self.run_queue()
        self.assertTrue(self.env["sale.order"].search([("zivo_shopify_gid", "=", node["id"])]))
        self.assertFalse(skip.exists(), "cleared once imported")

    def test_import_now_from_skip_list(self):
        node = make_order(gid="5", test=True)
        self.shop.orders[node["id"]] = node
        self.instance._enqueue("import_order", "t", {"gid": node["id"]})
        self.run_queue()
        self.instance.skip_test_orders = False
        self.env["zivo.shopify.order.skip"].search([]).action_import_now()
        self.run_queue()
        self.assertTrue(self.env["sale.order"].search([("zivo_shopify_gid", "=", node["id"])]))

    def test_cron_queues_audit(self):
        self.env["zivo.shopify.instance"]._cron_audit_orders()
        self.assertTrue(self.jobs("pending").filtered(lambda j: j.job_type == "audit_orders"))


@tagged("post_install", "-at_install")
class TestGiftCardsAndTags(ZivoShopifyCommon):

    def setUp(self):
        super().setUp()
        self.stock_product()
        self.enable_full_workflow()

    def test_gift_card_sale_uses_gift_card_product(self):
        line = make_line("9", None, qty=1, price=50.0, sku=None, tax_rate=None, name="Gift Card", gift_card=True)
        order, _ = self.import_order(make_order(lines=[make_line("1", "11"), line], total=286.0, transactions=[make_transaction(amount=286.0)]))
        gift = order.order_line.filtered(lambda l: l.product_id == self.instance.gift_card_product_id)
        self.assertEqual(gift.price_unit, 50.0)
        self.assertFalse(gift.tax_ids)
        self.assertEqual(len(order.picking_ids.move_ids), 1, "gift cards are not shipped")

    def test_gift_card_payment_without_journal_stays_open(self):
        transactions = [make_transaction("1", 136.0), make_transaction("2", 100.0, gateway="gift_card", fee=0)]
        order, _ = self.import_order(make_order(transactions=transactions))
        self.assertEqual(order.invoice_ids.payment_state, "partial")
        self.assertEqual(order.zivo_gift_card_open, 100.0)
        self.import_order(make_order(transactions=transactions))
        self.assertEqual(order.zivo_gift_card_open, 100.0, "flagged once")
        self.instance._run_health_check()
        self.assertTrue(self.instance.health_ids.filtered(lambda l: "gift card" in l.message))

    def test_gift_card_payment_with_journal(self):
        journal = self.env["account.journal"].create({"name": "Gift Cards", "type": "bank", "code": "GIFT"})
        self.instance.gift_card_journal_id = journal
        transactions = [make_transaction("1", 136.0), make_transaction("2", 100.0, gateway="gift_card", fee=0)]
        order, _ = self.import_order(make_order(transactions=transactions))
        self.assertIn(order.invoice_ids.payment_state, ("paid", "in_payment"))
        gift = order.zivo_transaction_ids.filtered(lambda t: t.gateway == "gift_card")
        self.assertEqual(gift.payment_id.journal_id, journal)

    def test_tags_discount_codes_and_po(self):
        order, _ = self.import_order(make_order(tags=["VIP", "wholesale"], discountCodes=["DIWALI10"], poNumber="PO-778"))
        self.assertEqual(sorted(order.tag_ids.mapped("name")), ["VIP", "wholesale"])
        self.assertEqual(order.zivo_discount_codes, "DIWALI10")
        self.assertEqual(order.zivo_po_number, "PO-778")
        own = self.env["crm.tag"].create({"name": "Checked"})
        order.tag_ids = [(4, own.id)]
        self.import_order(make_order(tags=["VIP", "wholesale", "rush"]))
        self.assertEqual(sorted(order.tag_ids.mapped("name")), ["Checked", "VIP", "rush", "wholesale"])

    def test_tags_off(self):
        self.instance.import_order_tags = False
        order, _ = self.import_order(make_order(tags=["VIP"]))
        self.assertFalse(order.tag_ids)
