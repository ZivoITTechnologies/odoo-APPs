from odoo.tests import tagged

from .common import ShipStationCommon


@tagged('post_install', '-at_install', 'zivoit_shipstation')
class TestOrderImport(ShipStationCommon):

    def setUp(self):
        super().setUp()
        self.account = self.make_account('v2', use_v1_orders=True, v1_api_key='good-key', v1_api_secret='good-secret')
        self.method = self.make_method(self.account)
        self.store = self.account.store_ids.filtered(lambda s: s.name == 'Amazon US')
        self.store.write({'import_orders': True, 'method_id': self.method.id})
        address = {
            'name': 'Mark Ellis', 'street1': '12 Oak Street', 'city': 'Austin', 'state': 'TX', 'postalCode': '78701',
            'country': 'US', 'phone': '5550144'}
        self.data = {
            'orderId': 555, 'orderNumber': '112-9000', 'orderKey': 'amz-1', 'customerEmail': 'mark@example.com',
            'billTo': {'name': 'Mark Ellis'}, 'shipTo': address, 'shippingAmount': 4.99, 'taxAmount': 3.30, 'orderTotal': 88.29,
            'customerNotes': 'Leave at the door',
            'items': [{'sku': 'SS-LAMP', 'name': 'Desk Lamp', 'quantity': 2, 'unitPrice': 40.0}]}
        self.fake.store_orders.append(self.data)

    def imported(self):
        return self.env['sale.order'].search([('ss_order_ref', '=', '555')])

    def test_import_and_ship(self):
        self.store._import_orders()
        self.store._import_orders()
        order = self.imported()
        self.assertEqual(len(order), 1)
        self.assertEqual(order.state, 'sale')
        self.assertAlmostEqual(order.amount_total, 88.29)
        self.assertEqual(order.partner_shipping_id.city, 'Austin')
        self.assertEqual(order.client_order_ref, '112-9000')
        picking = order.picking_ids
        picking.action_assign()
        self.env['zivoit.shipstation.account']._cron_dispatch()
        self.assertFalse(self.env['zivoit.shipstation.job'].search([('res_id', '=', picking.id), ('kind', '=', 'export')]),
                         "Imported orders are never sent back as new ones")
        picking.button_validate()
        notified = self.fake.last('POST', '/orders/markasshipped')
        self.assertEqual((notified['orderId'], notified['trackingNumber']), (555, picking.carrier_tracking_ref))
        self.assertTrue(notified['notifySalesChannel'])

    def test_customer_is_reused(self):
        self.store._import_orders()
        self.fake.store_orders[:] = [dict(self.data, orderId=556, orderKey='amz-2')]
        self.store._import_orders()
        orders = self.env['sale.order'].search([('ss_order_ref', 'in', ('555', '556'))])
        self.assertEqual(len(orders), 2)
        self.assertEqual(len(orders.partner_id), 1)

    def test_unknown_sku(self):
        self.data['items'][0]['sku'] = 'NOPE'
        good = dict(self.data, orderId=557, orderKey='amz-3', items=[{'sku': 'SS-LAMP', 'quantity': 1, 'unitPrice': 40}])
        self.fake.store_orders.append(good)
        self.store._import_orders()
        self.assertFalse(self.imported())
        self.assertTrue(self.env['sale.order'].search([('ss_order_ref', '=', '557')]), "Other orders are still imported")
        self.assertIn('NOPE', self.account.activity_ids.note)
        self.store.create_products = True
        self.store._import_orders()
        self.assertEqual(self.imported().order_line[0].product_id.default_code, 'NOPE')

    def test_own_orders_are_not_imported(self):
        self.data['orderKey'] = 'odoo-db-12'
        self.store._import_orders()
        self.assertFalse(self.imported())
