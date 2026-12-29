import requests
from unittest.mock import patch

from odoo.exceptions import UserError
from odoo.tests import TransactionCase

from .fake_shipstation import FakeShipStation


class ShipStationCommon(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env = cls.env(context=dict(cls.env.context, tracking_disable=False, no_reset_password=True))
        cls.usd = cls.env.ref('base.USD')
        cls.usd.active = True
        us = cls.env.ref('base.us')
        cls.company = cls.env['res.company'].create({'name': 'Zivo Demo Inc', 'currency_id': cls.usd.id, 'country_id': us.id})
        cls.env.user.write({'company_ids': [(4, cls.company.id)], 'company_id': cls.company.id})
        cls.env = cls.env(context=dict(cls.env.context, allowed_company_ids=cls.company.ids))
        cls.company = cls.company.with_env(cls.env)
        cls.warehouse = cls.env['stock.warehouse'].search([('company_id', '=', cls.company.id)], limit=1) or cls.env[
            'stock.warehouse'].create({'name': 'Main', 'code': 'MAIN', 'company_id': cls.company.id})
        cls.company.partner_id.write({
            'street': '250 Executive Park Blvd', 'city': 'San Francisco', 'zip': '94134', 'phone': '+1 555 0100',
            'state_id': cls.env.ref('base.state_us_5').id, 'country_id': us.id})
        cls.warehouse.partner_id = cls.company.partner_id
        cls.customer = cls.env['res.partner'].create({
            'name': 'Laura Bennett', 'email': 'laura@example.com', 'phone': '+1 555 0199', 'street': '1600 Pennsylvania Ave NW',
            'city': 'Washington', 'zip': '20500', 'state_id': cls.env['res.country.state'].search([
                ('country_id', '=', us.id), ('code', '=', 'DC')], limit=1).id or cls.env.ref('base.state_us_5').id,
            'country_id': us.id})
        cls.lamp = cls.env['product.product'].create({
            'name': 'Desk Lamp', 'default_code': 'SS-LAMP', 'type': 'consu', 'is_storable': True, 'weight': 1.5,
            'list_price': 40.0, 'taxes_id': [(5, 0, 0)]})
        cls.env['stock.quant']._update_available_quantity(cls.lamp, cls.warehouse.lot_stock_id, 500)
        cls.box = cls.env['stock.package.type'].create({
            'name': 'Box M', 'packaging_length': 300, 'width': 200, 'height': 150, 'base_weight': 0.2})

    def setUp(self):
        super().setUp()
        self.fake = FakeShipStation()

        def respond(method, url, params=None, json=None, headers=None, auth=None, **_kwargs):
            answer = self.fake.handle(method, url, params, json, headers, auth)
            if answer == 'timeout':
                raise requests.exceptions.ReadTimeout('timeout')
            response = requests.Response()
            response.status_code, extra, response._content = answer
            response.headers.update(extra)
            response.url = url
            return response

        module = 'odoo.addons.zivoit_shipstation_connector.api.client.requests'
        self.startPatcher(patch(f'{module}.request', side_effect=respond))
        self.startPatcher(patch(f'{module}.get', side_effect=lambda url, **kw: respond('GET', url, **kw)))
        self.startPatcher(patch('odoo.addons.zivoit_shipstation_connector.api.client.time.sleep'))

    def make_account(self, version='v2', **extra):
        account = self.env['zivoit.shipstation.account'].create({
            'name': f'ShipStation {version}', 'api_version': version, 'api_key': 'good-key', 'api_secret': 'good-secret',
            'company_id': self.company.id, 'currency_id': self.usd.id, 'exception_user_id': self.env.user.id, **extra})
        account.action_connect()
        self.assertEqual(account.state, 'connected', account.last_error)
        return account

    def make_method(self, account, **extra):
        return self.env['delivery.carrier'].create({
            'name': 'ShipStation', 'delivery_type': 'zivoit_shipstation', 'ss_account_id': account.id,
            'product_id': self.env.ref('zivoit_shipstation_connector.product_shipstation').id,
            'integration_level': 'rate_and_ship', 'ss_package_type_id': self.box.id, **extra})

    def make_order(self, method=None, quantity=2, partner=None, product=None, confirm=True):
        order = self.env['sale.order'].create({
            'partner_id': (partner or self.customer).id, 'company_id': self.company.id, 'warehouse_id': self.warehouse.id,
            'order_line': [(0, 0, {'product_id': (product or self.lamp).id, 'product_uom_qty': quantity, 'price_unit': 40.0})]})
        if method:
            order.carrier_id = method
        if confirm:
            order.action_confirm()
            order.picking_ids.action_assign()
        return order

    def service(self, account, code):
        return account.carrier_ids.service_ids.filtered(lambda s: s.code == code)

    def run_jobs(self):
        self.env['zivoit.shipstation.job']._cron_work()

    def fails(self, function, *args):
        """Expect a UserError without rolling back: the purchase journal has its own transaction in production."""
        try:
            function(*args)
        except UserError as err:
            return str(err.args[0])
        return self.fail("A UserError was expected")
