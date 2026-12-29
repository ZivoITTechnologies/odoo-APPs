from odoo.exceptions import UserError, ValidationError
from odoo.tests import tagged

from .common import ShipStationCommon


@tagged('post_install', '-at_install', 'zivoit_shipstation')
class TestDeliveryV1(ShipStationCommon):

    def setUp(self):
        super().setUp()
        self.account = self.make_account('v1')
        self.method = self.make_method(self.account)

    def test_rate_and_label(self):
        order = self.make_order(self.method)
        picking = order.picking_ids
        picking.button_validate()
        label = picking.ss_label_ids
        self.assertEqual(label.service_id.code, 'usps_ground_advantage')
        self.assertTrue(bytes(label.attachment_id.raw).startswith(b'%PDF'))
        self.assertIn('tools.usps.com', label.tracking_url)
        self.assertEqual(self.fake.count('POST', '/orders/createorder'), 1)
        payload = self.fake.last('POST', '/orders/createlabelfororder')
        self.assertEqual(payload['orderId'], int(picking.ss_remote_ref))
        self.assertEqual(payload['weight']['units'], 'ounces')
        self.assertEqual(label.currency_id, self.usd)

    def test_order_is_updated_in_place(self):
        picking = self.make_order(self.method).picking_ids
        picking.action_ss_export()
        reference = picking.ss_remote_ref
        self.customer.street = '2 Other Street'
        picking.action_ss_export()
        self.assertEqual(picking.ss_remote_ref, reference)
        self.assertEqual(len(self.fake.orders), 1)
        self.assertEqual(self.fake.orders[int(reference)]['shipTo']['street1'], '2 Other Street')

    def test_multi_package_buys_one_label_each(self):
        picking = self.make_order(self.method, quantity=3).picking_ids
        line = picking.move_line_ids
        line.quantity = 1
        line.copy({'quantity': 2, 'picking_id': picking.id, 'move_id': line.move_id.id})
        for index, move_line in enumerate(picking.move_line_ids):
            move_line.result_package_id = self.env['stock.package'].create({'name': f'PACK-V1-{index}', 'package_type_id': self.box.id})
        picking.send_to_shipper()
        self.assertEqual(len(picking.ss_label_ids), 2)
        self.assertEqual(picking.carrier_tracking_ref.count(','), 1)
        self.assertAlmostEqual(picking.carrier_price, sum(picking.ss_label_ids.mapped('total_cost')))
        self.assertIsInstance(picking.get_multiple_carrier_tracking(), list)

    def test_second_parcel_failure_does_not_pay_the_first_twice(self):
        picking = self.make_order(self.method, quantity=3).picking_ids
        line = picking.move_line_ids
        line.quantity = 1
        line.copy({'quantity': 2, 'picking_id': picking.id, 'move_id': line.move_id.id})
        for index, move_line in enumerate(picking.move_line_ids):
            move_line.result_package_id = self.env['stock.package'].create({'name': f'PACK-V1-{index}', 'package_type_id': self.box.id})
        self.fake.fail_next.append(('/shipments/createlabel', (500, {}, {'message': 'Carrier error'})))
        self.fails(picking._ss_buy)
        self.assertEqual(len(self.fake.v1_shipments), 1)
        picking.send_to_shipper()
        self.assertEqual(len(self.fake.v1_shipments), 2)
        self.assertEqual(len(picking.ss_label_ids), 2)

    def test_timeout_is_recovered(self):
        picking = self.make_order(self.method).picking_ids
        self.fake.fail_next.append(('/orders/createlabelfororder', 'lost'))
        self.fails(picking._ss_buy)
        picking.send_to_shipper()
        self.assertEqual(len(self.fake.v1_shipments), 1)

    def test_shipped_in_shipstation_and_void(self):
        picking = self.make_order(self.method).picking_ids
        picking.action_ss_export()
        self.fake.v1('POST', '/orders/createlabelfororder', {}, {
            'orderId': int(picking.ss_remote_ref), 'carrierCode': 'ups', 'serviceCode': 'ups_ground',
            'shipDate': '2026-12-29', 'weight': {'value': 10, 'units': 'ounces'}})
        self.account._sync_shipments()
        self.assertEqual(picking.state, 'done')
        self.assertIn('ups.com', picking.carrier_tracking_url)
        picking.ss_label_ids.action_void()
        self.assertTrue(next(iter(self.fake.v1_shipments.values()))['voided'])

    def test_cancel_deletes_order(self):
        picking = self.make_order(self.method).picking_ids
        picking.action_ss_export()
        picking.action_cancel()
        self.assertFalse(self.fake.orders)

    def test_limits_of_v1_are_explained(self):
        with self.assertRaises(ValidationError):
            self.method.ss_strategy = 'fastest'
        self.assertFalse(self.method.can_generate_return)
        picking = self.make_order(self.method).picking_ids
        picking.send_to_shipper()
        with self.assertRaises(UserError):
            picking.ss_label_ids.action_create_return()

    def test_carrier_refusal_does_not_hide_other_rates(self):
        self.fake.fail_next.append(('/shipments/getrates', (500, {}, {'message': 'Invalid ZIP for this carrier'})))
        wizard = self.env['zivoit.shipstation.rate.wizard'].browse(
            self.make_order(self.method).picking_ids.action_ss_compare()['res_id'])
        self.assertEqual(len(wizard.line_ids), 4)
        self.assertIn('Invalid ZIP', wizard.messages)
