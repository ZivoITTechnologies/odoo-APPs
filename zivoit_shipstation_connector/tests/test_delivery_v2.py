import io
from datetime import timedelta
from unittest.mock import patch

from PIL import Image

from odoo import fields
from odoo.exceptions import UserError
from odoo.tests import new_test_user, tagged

from .common import ShipStationCommon


@tagged('post_install', '-at_install', 'zivoit_shipstation')
class TestDeliveryV2(ShipStationCommon):

    def setUp(self):
        super().setUp()
        self.account = self.make_account(auto_export=True)
        self.account.warehouse_ids.warehouse_id = self.warehouse
        self.method = self.make_method(self.account)

    def compare(self, record):
        action = record.action_ss_compare()
        return self.env['zivoit.shipstation.rate.wizard'].browse(action['res_id'])

    # -- Rates ---------------------------------------------------------------

    def test_strategies(self):
        order = self.make_order(confirm=False)
        expected = {'cheapest': 'usps_ground_advantage', 'fastest': 'ups_next_day_air', 'best_value': 'usps_priority_mail'}
        for strategy, code in expected.items():
            self.method.write({'ss_strategy': strategy, 'ss_max_days': 2})
            rates, _errors, options = order._ss_get_rates(self.method)
            self.assertEqual(self.method._ss_choose_rate(rates, options)['service_code'], code, strategy)
        self.method.write({'ss_strategy': 'service', 'ss_service_id': self.service(self.account, 'fedex_2day').id})
        rates, _errors, options = order._ss_get_rates(self.method)
        self.assertEqual([rate['service_code'] for rate in rates], ['fedex_2day'])

    def test_order_quote_with_margin(self):
        self.method.write({'margin': 0.10, 'fixed_margin': 1.0})
        order = self.make_order(confirm=False)
        result = self.method.rate_shipment(order)
        self.assertTrue(result['success'], result)
        ounces = self.fake.last('POST', '/v2/rates')['shipment']['packages'][0]['weight']['value']
        self.assertAlmostEqual(ounces, 3.2 * 35.274, places=1)  # 2 x 1.5 kg + 0.2 kg box
        raw = round(5.40 + 0.045 * ounces, 2)
        self.assertAlmostEqual(result['price'], raw * 1.1 + 1, places=2)
        order.set_delivery_line(self.method, result['price'])
        self.assertAlmostEqual(order.ss_quoted_cost, raw, places=1)

    def test_dimensions_are_converted_to_inches(self):
        self.method.rate_shipment(self.make_order(confirm=False))
        package = self.fake.last('POST', '/v2/rates')['shipment']['packages'][0]
        self.assertEqual(package['dimensions'], {'unit': 'inch', 'length': 11.81, 'width': 7.87, 'height': 5.91})

    def test_compare_on_order_then_ship_with_choice(self):
        order = self.make_order(confirm=False)
        wizard = self.compare(order)
        self.assertEqual(len(wizard.line_ids), 6)
        self.assertEqual(wizard.line_ids[0].highlight, 'Recommended, Cheapest')
        wizard.line_ids.filtered(lambda l: l.service_id.code == 'fedex_2day').action_select()
        self.assertTrue(order.order_line.filtered('is_delivery').price_unit > 0)
        order.action_confirm()
        picking = order.picking_ids
        picking.action_assign()
        picking.button_validate()
        self.assertEqual(picking.state, 'done')
        self.assertEqual(picking.ss_label_ids.service_id.code, 'fedex_2day')
        self.assertAlmostEqual(picking.ss_label_ids.difference, 0, places=1)

    def test_missing_data_is_explained(self):
        self.customer.write({'zip': False, 'phone': False})
        picking = self.make_order(self.method).picking_ids
        wizard = self.compare(picking)
        self.assertIn('ZIP code', wizard.issues)
        self.assertIn('phone', wizard.issues)
        self.assertFalse(self.fake.count('POST', '/v2/rates'), "Nothing is sent when data is missing")
        with self.assertRaises(UserError):
            picking.send_to_shipper()

    def test_overweight_parcel_shows_carrier_message(self):
        picking = self.make_order(self.method, quantity=30).picking_ids
        wizard = self.compare(picking)
        refused = wizard.line_ids.filtered(lambda l: not l.valid)
        self.assertEqual(set(refused.mapped('message')), {'Weight exceeds the 70 lb limit'})
        self.assertEqual(wizard.line_ids[0].service_id.code, 'ups_ground')
        with self.assertRaises(UserError):
            refused[0].action_buy()

    # -- Labels --------------------------------------------------------------

    def test_validate_buys_label(self):
        picking = self.make_order(self.method).picking_ids
        picking.button_validate()
        label = picking.ss_label_ids
        self.assertEqual(picking.state, 'done')
        self.assertEqual(len(label), 1)
        self.assertEqual(picking.carrier_tracking_ref, label.tracking_number)
        self.assertAlmostEqual(picking.carrier_price, label.total_cost)
        self.assertTrue(bytes(label.attachment_id.raw).startswith(b'%PDF'))
        self.assertTrue(label.attachment_id.name.startswith('LabelShipping-zivoit_shipstation-'))
        self.assertEqual(picking.ss_status, 'label')
        self.assertIn('track.example.com', picking.carrier_tracking_url)
        self.assertEqual(self.fake.last('POST', '/v2/rates')['shipment']['warehouse_id'], 'se-501')

    def test_label_before_validation_is_not_bought_twice(self):
        picking = self.make_order(self.method).picking_ids
        self.compare(picking).line_ids[0].action_buy()
        self.assertEqual(picking.state, 'assigned')
        self.assertTrue(picking.carrier_tracking_ref)
        with self.assertRaises(UserError):
            picking.action_ss_compare()
        picking.button_validate()
        self.assertEqual(picking.state, 'done')
        self.assertEqual(len(self.fake.labels), 1)

    def test_multi_package(self):
        picking = self.make_order(self.method, quantity=4).picking_ids
        line = picking.move_line_ids
        line.quantity = 1
        line.copy({'quantity': 3, 'picking_id': picking.id, 'move_id': line.move_id.id})
        Package = self.env['stock.package']
        for index, move_line in enumerate(picking.move_line_ids):
            move_line.result_package_id = Package.create({'name': f'PACK-SS-{index}', 'package_type_id': self.box.id})
        picking.send_to_shipper()
        sent = self.fake.last('POST', '/v2/rates')['shipment']['packages']
        self.assertEqual(len(sent), 2)
        self.assertEqual([p['label_messages']['reference3'] for p in sent], ['1/2', '2/2'])
        self.assertIn(', ', picking.ss_label_ids.tracking_number)

    def test_test_mode_never_charges(self):
        self.account.test_mode = True
        picking = self.make_order(self.method).picking_ids
        picking.send_to_shipper()
        self.assertFalse(self.fake.count('POST', '/v2/labels/rates/.*'))
        self.assertTrue(self.fake.last('POST', '/v2/labels')['test_label'])
        self.assertTrue(picking.ss_label_ids.is_test)

    def test_void(self):
        picking = self.make_order(self.method).picking_ids
        picking.send_to_shipper()
        label = picking.ss_label_ids
        label.action_void()
        self.assertEqual(label.state, 'voided')
        self.assertFalse(picking.carrier_tracking_ref)
        self.assertEqual(picking.ss_status, 'none')
        picking.send_to_shipper()
        self.assertEqual(len(picking._ss_active_labels()), 1)
        self.assertEqual(len(self.fake.labels), 2)

    def test_cancel_from_delivery(self):
        picking = self.make_order(self.method).picking_ids
        picking.button_validate()
        picking.cancel_shipment()
        self.assertFalse(picking.carrier_tracking_ref)
        self.assertEqual(picking.ss_label_ids.state, 'voided')

    def test_used_label_cannot_be_voided(self):
        picking = self.make_order(self.method).picking_ids
        picking.send_to_shipper()
        picking.ss_label_ids.tracking_status = 'in_transit'
        with self.assertRaises(UserError):
            picking.ss_label_ids.action_void()

    def test_return_label(self):
        picking = self.make_order(self.method).picking_ids
        picking.button_validate()
        picking.ss_label_ids.action_create_return()
        returned = picking.ss_label_ids.filtered('is_return')
        self.assertEqual(len(returned), 1)
        self.assertEqual(picking._ss_active_labels(), picking.ss_label_ids - returned)
        self.assertEqual(picking.return_label_ids, returned.attachment_id)
        picking.ss_label_ids.filtered(lambda l: not l.is_return).action_create_return()
        self.assertEqual(len(picking.ss_label_ids), 2, "The existing return label is reused")

    def test_automatic_return_label(self):
        self.method.return_label_on_delivery = True
        picking = self.make_order(self.method).picking_ids
        picking.button_validate()
        self.assertEqual(len(picking.ss_label_ids.filtered('is_return')), 1)

    def test_insurance(self):
        self.method.write({'ss_insurance': 'parcelguard', 'shipping_insurance': 50})
        picking = self.make_order(self.method).picking_ids
        picking.send_to_shipper()
        shipment = self.fake.last('POST', '/v2/rates')['shipment']
        self.assertEqual(shipment['insurance_provider'], 'parcelguard')
        self.assertEqual(shipment['packages'][0]['insured_value'], {'currency': 'usd', 'amount': 40.0})

    def test_international_customs(self):
        self.customer.write({'country_id': self.env.ref('base.fr').id, 'state_id': False, 'zip': '75001', 'city': 'Paris'})
        picking = self.make_order(self.method).picking_ids
        with self.assertRaises(UserError):  # HS code missing
            picking.send_to_shipper()
        self.lamp.write({'hs_code': '940520', 'country_of_origin': self.env.ref('base.us').id})
        picking.send_to_shipper()
        shipment = self.fake.last('POST', '/v2/rates')['shipment']
        self.assertEqual(shipment['customs'], {'contents': 'merchandise', 'non_delivery': 'return_to_sender'})
        line = shipment['packages'][0]['products'][0]
        self.assertEqual((line['harmonized_tariff_code'], line['quantity'], line['value']['amount']), ('940520', 2, 40.0))

    def test_price_guard(self):
        self.account.price_guard = 10
        order = self.make_order(confirm=False)
        order.set_delivery_line(self.method, 2.0)  # quoted far too low
        order.action_confirm()
        picking = order.picking_ids
        picking.action_assign()
        with self.assertRaises(UserError) as caught:
            picking.send_to_shipper()
        self.assertIn('Price guard', caught.exception.args[0])
        self.assertFalse(self.fake.labels)
        self.compare(picking).line_ids[0].action_buy()  # a shipping manager may accept the price
        self.assertEqual(len(self.fake.labels), 1)
        self.assertTrue(picking.ss_label_ids.difference > 0)

    def test_stock_user_can_ship_but_not_exceed_quote(self):
        self.account.price_guard = 10
        user = new_test_user(
            self.env, 'ss_packer', groups='stock.group_stock_user', company_id=self.company.id, company_ids=[(6, 0, self.company.ids)])
        order = self.make_order(confirm=False)
        order.set_delivery_line(self.method, 2.0)
        order.action_confirm()
        order.picking_ids.action_assign()
        picking = order.picking_ids.with_user(user)
        action = picking.action_ss_compare()
        wizard = self.env['zivoit.shipstation.rate.wizard'].with_user(user).browse(action['res_id'])
        with self.assertRaises(UserError):
            wizard.line_ids[0].action_buy()
        normal = self.make_order(self.method).picking_ids.with_user(user)
        action = normal.action_ss_compare()
        wizard = self.env['zivoit.shipstation.rate.wizard'].with_user(user).browse(action['res_id'])
        wizard.line_ids[0].action_buy()
        self.assertEqual(len(normal.ss_label_ids), 1)
        normal.ss_label_ids.action_print()
        normal.button_validate()
        self.assertEqual(normal.state, 'done')
        normal.ss_label_ids.action_void()
        self.assertEqual(normal.ss_label_ids.state, 'voided')

    # -- Never pay twice -----------------------------------------------------

    def test_label_lost_by_rollback_is_recovered(self):
        picking = self.make_order(self.method).picking_ids
        data = picking._ss_buy_v2(self.method._ss_options(picking))  # paid, but Odoo never stored the label
        self.assertFalse(picking.ss_label_ids)
        picking.send_to_shipper()
        self.assertEqual(len(self.fake.labels), 1)
        self.assertEqual(picking.ss_label_ids.external_id, data['external_id'])

    def test_timeout_after_purchase_is_recovered(self):
        picking = self.make_order(self.method).picking_ids
        self.fake.fail_next.append(('/v2/labels/rates/.*', 'lost'))
        self.fails(picking._ss_buy)
        self.assertEqual(len(self.fake.labels), 1)
        picking.send_to_shipper()
        self.assertEqual(len(self.fake.labels), 1, "The label paid during the timeout must be reused")
        self.assertEqual(picking.ss_label_ids.external_id, next(iter(self.fake.labels)))

    def test_timeout_before_purchase_buys_again(self):
        picking = self.make_order(self.method).picking_ids
        self.fake.fail_next.append(('/v2/labels/rates/.*', 'timeout'))
        self.fails(picking._ss_buy)
        picking.send_to_shipper()
        self.assertEqual(len(self.fake.labels), 1)

    def test_failed_download_keeps_the_label(self):
        picking = self.make_order(self.method).picking_ids
        self.fake.fail_next.append(('/files/.*', (500, {}, {})))
        picking.send_to_shipper()
        self.assertTrue(picking.carrier_tracking_ref)
        self.assertFalse(picking.ss_label_ids.attachment_id)
        self.run_jobs()
        self.assertTrue(picking.ss_label_ids.attachment_id)

    # -- Export --------------------------------------------------------------

    def test_export_is_idempotent_and_follows_changes(self):
        picking = self.make_order(self.method).picking_ids
        picking.action_ss_export()
        first = picking.ss_remote_ref
        self.assertEqual(picking.ss_status, 'exported')
        payload = self.fake.last('POST', '/v2/shipments')['shipments'][0]
        self.assertEqual(payload['items'][0]['sku'], 'SS-LAMP')
        self.assertEqual(payload['amount_paid']['amount'], 80.0)
        self.assertTrue(payload['create_sales_order'])
        picking.action_ss_export()
        self.assertEqual(self.fake.count('POST', '/v2/shipments'), 1)
        self.customer.street = '1 New Street'
        picking.action_ss_export()
        self.assertNotEqual(picking.ss_remote_ref, first)
        self.assertEqual(self.fake.shipments[first]['status'], 'cancelled')
        picking.send_to_shipper()
        self.assertEqual(self.fake.last('POST', '/v2/rates')['shipment_id'], picking.ss_remote_ref)
        self.assertEqual(picking.ss_label_ids.shipment_ref, picking.ss_remote_ref)

    def test_automatic_export_and_cancel(self):
        picking = self.make_order(self.method).picking_ids
        self.env['zivoit.shipstation.account']._cron_dispatch()
        self.env['zivoit.shipstation.account']._cron_dispatch()
        jobs = self.env['zivoit.shipstation.job'].search([('res_id', '=', picking.id), ('kind', '=', 'export')])
        self.assertEqual(len(jobs), 1, "The same job is never queued twice")
        self.run_jobs()
        self.assertEqual(jobs.state, 'done')
        self.assertTrue(picking.ss_remote_ref)
        reference = picking.ss_remote_ref
        picking.action_cancel()
        self.assertEqual(self.fake.shipments[reference]['status'], 'cancelled')

    def test_shipped_in_shipstation(self):
        picking = self.make_order(self.method).picking_ids
        picking.action_ss_export()
        self.fake.make_label(picking.ss_remote_ref, 'se-102', 'ups', 'ups_ground', 14.5)
        self.account._sync_shipments()
        self.assertEqual(picking.state, 'done')
        self.assertEqual(picking.ss_label_ids.origin, 'shipstation')
        self.assertEqual(picking.carrier_price, 14.5)
        self.assertTrue(picking.carrier_tracking_ref.startswith('1Z'))
        self.account._sync_shipments()
        self.assertEqual(len(picking.ss_label_ids), 1)
        # voided over there
        next(iter(self.fake.labels.values())).update(voided=True, status='voided')
        self.account._sync_shipments()
        self.assertEqual(picking.ss_label_ids.state, 'voided')
        self.assertFalse(picking.carrier_tracking_ref)

    def test_marked_as_shipped_in_shipstation(self):
        picking = self.make_order(self.method).picking_ids
        picking.action_ss_export()
        self.fake.fulfillments.append({
            'fulfillment_id': 'f1', 'shipment_id': picking.ss_remote_ref, 'tracking_number': 'LOCAL-1', 'voided': False,
            'fulfillment_carrier_friendly_name': 'Local Courier', 'fulfillment_fee': {'currency': 'usd', 'amount': 4.0}})
        self.account._sync_shipments()
        self.assertEqual((picking.state, picking.carrier_tracking_ref), ('done', 'LOCAL-1'))

    # -- Bulk, jobs ----------------------------------------------------------

    def test_bulk_labels_and_merged_pdf(self):
        pickings = self.env['stock.picking']
        for _index in range(3):
            pickings |= self.make_order(self.method).picking_ids
        pickings.action_ss_queue_labels()
        self.assertFalse(self.fake.labels)
        self.run_jobs()
        self.assertEqual(len(self.fake.labels), 3)
        self.assertTrue(all(pickings.mapped('carrier_tracking_ref')))
        action = pickings.action_ss_print_labels()
        attachment = self.env['ir.attachment'].browse(int(action['url'].split('/')[3].split('?')[0]))
        self.assertTrue(bytes(attachment.raw).startswith(b'%PDF'))
        self.assertEqual(attachment.name.split('-')[-1], '3.pdf')

    def test_merge_other_formats(self):
        pickings = self.make_order(self.method).picking_ids | self.make_order(self.method).picking_ids
        for picking in pickings:
            picking.send_to_shipper()
        labels = pickings.ss_label_ids
        labels.label_format = 'zpl'
        labels[0].attachment_id.raw = b'^XA1^XZ'
        labels[1].attachment_id.raw = b'^XA2^XZ'
        merged = labels._merge_documents()
        self.assertEqual(bytes(merged.raw).count(b'^XA'), 2)
        self.assertTrue(merged.name.endswith('.zpl'))
        labels.label_format = 'png'
        for label in labels:
            output = io.BytesIO()
            Image.new('RGB', (20, 30), 'white').save(output, format='PNG')
            label.attachment_id.raw = output.getvalue()
        self.assertTrue(bytes(labels._merge_documents().raw).startswith(b'%PDF'))

    def test_typed_weight_is_respected(self):
        picking = self.make_order(self.method).picking_ids
        picking.shipping_weight = 5
        picking.send_to_shipper()
        weight = self.fake.last('POST', '/v2/rates')['shipment']['packages'][0]['weight']['value']
        self.assertAlmostEqual(weight, 176.37, places=1)

    def test_one_failure_does_not_block_the_others(self):
        good = self.make_order(self.method).picking_ids
        bad = self.make_order(self.method).picking_ids
        bad.partner_id = self.customer.copy({'name': 'No Zip', 'zip': False})
        (bad | good).action_ss_queue_labels()
        self.run_jobs()
        self.assertTrue(good.carrier_tracking_ref)
        self.assertIn('ZIP code', bad.ss_error)
        job = self.env['zivoit.shipstation.job'].search([('res_id', '=', bad.id), ('kind', '=', 'label')])
        self.assertEqual(job.state, 'failed')
        self.assertTrue(bad.activity_ids)
        bad.partner_id.zip = '20500'
        job.action_retry()
        self.run_jobs()
        self.assertTrue(bad.carrier_tracking_ref)
        self.assertFalse(bad.ss_error)

    def test_rate_limit_pauses_the_queue(self):
        picking = self.make_order(self.method).picking_ids
        picking.action_ss_queue_labels()
        self.fake.fail_next.append(('/v2/rates', (429, {'X-Rate-Limit-Reset': '55'}, {})))
        self.run_jobs()
        job = self.env['zivoit.shipstation.job'].search([('res_id', '=', picking.id), ('kind', '=', 'label')])
        self.assertEqual((job.state, job.attempts), ('pending', 0))
        self.assertGreater(job.next_try, fields.Datetime.now() + timedelta(seconds=30))

    def test_server_error_is_retried_later(self):
        picking = self.make_order(self.method).picking_ids
        picking.action_ss_queue_labels()
        self.fake.fail_next.append(('/v2/rates', (502, {}, {})))
        self.run_jobs()
        job = self.env['zivoit.shipstation.job'].search([('res_id', '=', picking.id), ('kind', '=', 'label')])
        self.assertEqual((job.state, job.attempts), ('pending', 1))
        self.assertFalse(self.fake.labels)
        job.next_try = fields.Datetime.now() - timedelta(minutes=1)
        self.run_jobs()
        self.assertEqual(job.state, 'done')

    # -- Rules ---------------------------------------------------------------

    def test_rules(self):
        Rule = self.env['zivoit.shipstation.rule']
        heavy = Rule.create({
            'name': 'Heavy', 'account_id': self.account.id, 'min_weight': 20, 'strategy': 'service', 'sequence': 1,
            'service_id': self.service(self.account, 'ups_ground').id, 'confirmation': 'signature'})
        state = Rule.create({
            'name': 'ZIP 205', 'account_id': self.account.id, 'zip_prefixes': '205, 206', 'strategy': 'fastest', 'sequence': 2})
        light, big = self.make_order(self.method).picking_ids, self.make_order(self.method, quantity=15).picking_ids
        light.send_to_shipper()
        big.send_to_shipper()
        self.assertEqual(light.ss_label_ids.service_id.code, 'ups_next_day_air')
        self.assertEqual(big.ss_label_ids.service_id.code, 'ups_ground')
        self.assertEqual(self.fake.last('POST', '/v2/rates')['shipment']['confirmation'], 'signature')
        self.assertEqual((heavy.use_count, state.use_count), (1, 1))
        self.method.ss_use_rules = False
        other = self.make_order(self.method).picking_ids
        other.send_to_shipper()
        self.assertEqual(other.ss_label_ids.service_id.code, 'usps_ground_advantage')

    def test_rule_conditions(self):
        Rule = self.env['zivoit.shipstation.rule']
        facts = self.make_order(self.method).picking_ids._ss_facts()
        category = self.env['product.category'].create({'name': 'Parent'})
        self.lamp.categ_id = self.env['product.category'].create({'name': 'Child', 'parent_id': category.id})
        tag = self.env['product.tag'].create({'name': 'Fragile'})
        cases = [
            ({}, True), ({'destination': 'domestic'}, True), ({'destination': 'international'}, False),
            ({'country_ids': [(6, 0, self.env.ref('base.fr').ids)]}, False), ({'max_value': 50}, False),
            ({'min_value': 50, 'max_value': 100}, True), ({'categ_ids': [(6, 0, category.ids)]}, True),
            ({'tag_ids': [(6, 0, tag.ids)]}, False), ({'warehouse_ids': [(6, 0, self.warehouse.ids)]}, True),
            ({'zip_prefixes': '9'}, False), ({'max_weight': 1}, False),
        ]
        for values, expected in cases:
            rule = Rule.create(dict(values, name='x', account_id=self.account.id, strategy='cheapest'))
            self.assertEqual(rule._matches(facts), expected, values)

    # -- Tracking ------------------------------------------------------------

    def tracking(self, code, detail='', when='2026-12-30T10:00:00Z', **extra):
        return {
            'tracking_number': 'x', 'status_code': code, 'status_description': f'Status {code}', 'carrier_status_code': 'c',
            'estimated_delivery_date': '2027-01-02T00:00:00Z', 'events': [{
                'occurred_at': when, 'status_code': code, 'status_detail_code': detail, 'description': f'Event {code}',
                'city_locality': 'Memphis', 'state_province': 'TN', 'country_code': 'US'}], **extra}

    def test_tracking_lifecycle(self):
        self.account.notify_customer = True
        picking = self.make_order(self.method).picking_ids
        picking.button_validate()
        label = picking.ss_label_ids
        self.fake.tracking[label.external_id] = self.tracking('IT')
        label.action_track()
        label.action_track()
        self.assertEqual((label.tracking_status, picking.ss_status), ('in_transit', 'transit'))
        self.assertEqual(len(label.event_ids), 1)
        self.assertEqual(label.event_ids.location, 'Memphis, TN, US')
        self.fake.tracking[label.external_id] = self.tracking('IT', 'OUT_FOR_DELIVERY', '2026-12-31T08:00:00Z')
        label.action_track()
        self.assertEqual(label.tracking_status, 'out_for_delivery')
        self.fake.tracking[label.external_id] = self.tracking(
            'DE', 'DELIVERED', '2026-12-31T15:00:00Z', actual_delivery_date='2026-12-31T15:00:00Z')
        label.action_track()
        self.assertEqual(picking.ss_status, 'delivered')
        self.assertEqual(str(label.delivered_at), '2026-12-31 15:00:00')
        mails = self.env['mail.mail'].sudo().search([('model', '=', label._name), ('res_id', '=', label.id)])
        self.assertEqual(len(mails), 3)
        self.assertIn('in transit', ' '.join(mails.mapped('subject')))
        self.assertIn('/shipstation/track/', mails[0].body_html)

    def test_exception_and_late(self):
        picking = self.make_order(self.method).picking_ids
        picking.button_validate()
        label = picking.ss_label_ids
        self.fake.tracking[label.external_id] = self.tracking('EX', exception_description='Address not found')
        label.action_track()
        self.assertEqual(picking.ss_status, 'exception')
        self.assertIn('Address not found', picking.activity_ids.note)
        label.estimated_date = fields.Date.today() - timedelta(days=5)
        self.env['zivoit.shipstation.label']._flag_late_parcels()
        self.assertTrue(label.is_late)
        self.assertEqual(len(picking.activity_ids), 2)

    def test_polling_stops_when_delivered(self):
        picking = self.make_order(self.method).picking_ids
        picking.button_validate()
        label = picking.ss_label_ids
        self.assertIn(label, label._to_refresh(self.account))
        label.last_refresh = fields.Datetime.now()
        self.assertNotIn(label, label._to_refresh(self.account))
        label.write({'last_refresh': False, 'tracking_status': 'delivered'})
        self.assertNotIn(label, label._to_refresh(self.account))

    # -- Manifest ------------------------------------------------------------

    def test_manifest(self):
        for _index in range(2):
            self.make_order(self.method).picking_ids.button_validate()
        wizard = self.env['zivoit.shipstation.manifest.wizard'].create({'account_id': self.account.id})
        self.assertEqual(wizard.label_count, 2)
        action = wizard.action_create()
        manifest = self.env['zivoit.shipstation.manifest'].browse(action['res_id'])
        self.assertEqual((manifest.parcel_count, len(manifest.label_ids)), (2, 2))
        manifest.action_print()
        self.assertTrue(bytes(manifest.attachment_id.raw).startswith(b'%PDF'))
        wizard.invalidate_recordset()
        self.assertFalse(self.env['zivoit.shipstation.manifest.wizard'].create({'account_id': self.account.id}).label_count)

    def test_real_cost_invoicing(self):
        self.method.invoice_policy = 'real'
        order = self.make_order(confirm=False)
        order.set_delivery_line(self.method, 0.0)
        order.action_confirm()
        picking = order.picking_ids
        picking.action_assign()
        picking.button_validate()
        self.assertAlmostEqual(order.order_line.filtered('is_delivery').price_unit, picking.ss_label_ids.total_cost)

    def test_account_with_labels_is_protected(self):
        self.make_order(self.method).picking_ids.button_validate()
        with self.assertRaises(UserError):
            self.account.unlink()

    def test_vacuum(self):
        with patch.object(fields.Datetime, 'now', return_value=fields.Datetime.now() + timedelta(days=100)):
            self.env['zivoit.shipstation.log']._gc_logs()
            self.env['zivoit.shipstation.job']._gc_jobs()
            self.env['zivoit.shipstation.purchase']._gc_purchases()
        self.assertFalse(self.env['zivoit.shipstation.log'].search([('account_id', '=', self.account.id)]))
