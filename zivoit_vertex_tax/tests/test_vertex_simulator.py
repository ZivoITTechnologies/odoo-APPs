# -*- coding: utf-8 -*-
from odoo.tests import BaseCase, tagged

from odoo.addons.zivoit_vertex_tax.models import vertex_simulator as sim


@tagged('post_install', '-at_install', 'vertex')
class TestVertexSimulator(BaseCase):

    def _payload(self, state='CA', exempt=False, product_class='GENERAL', amount=100.0):
        return {
            'saleMessageType': 'QUOTATION',
            'customer': {'destination': {'mainDivision': state, 'country': 'US',
                                         'postalCode': '90012'},
                         'isTaxExempt': exempt},
            'lineItems': [{'lineItemNumber': 1, 'extendedPrice': amount,
                           'product': {'productClass': product_class}}],
        }

    def test_response_shape_and_rate(self):
        res = sim.simulate_supplies(self._payload())
        data = res['data']
        self.assertEqual(data['totalTax'], 9.5)
        self.assertEqual(data['lineItems'][0]['lineItemNumber'], 1)
        types = [t['jurisdiction']['jurisdictionType'] for t in data['lineItems'][0]['taxes']]
        self.assertEqual(types, ['STATE', 'COUNTY', 'DISTRICT'])
        self.assertAlmostEqual(sum(t['calculatedTax'] for t in data['lineItems'][0]['taxes']), 9.5)

    def test_no_tax_state(self):
        self.assertEqual(sim.simulate_supplies(self._payload('OR'))['data']['totalTax'], 0.0)

    def test_exempt_customer_and_class(self):
        self.assertEqual(sim.simulate_supplies(self._payload(exempt=True))['data']['totalTax'], 0.0)
        self.assertEqual(sim.simulate_supplies(
            self._payload(product_class='EXEMPT'))['data']['totalTax'], 0.0)

    def test_reduced_class(self):
        # half rate, rounded per jurisdiction like Vertex does
        self.assertAlmostEqual(sim.simulate_supplies(
            self._payload(product_class='FOOD'))['data']['totalTax'], 4.75, delta=0.02)

    def test_negative_amounts_for_credits(self):
        self.assertEqual(sim.simulate_supplies(self._payload(amount=-100))['data']['totalTax'], -9.5)

    def test_address_lookup(self):
        res = sim.simulate_address_lookup({'postalAddress': {
            'streetAddress1': '200 santa monica blvd', 'city': 'los angeles',
            'mainDivision': 'CA', 'postalCode': '90012', 'country': 'US'}})
        result = res['data']['lookupResults'][0]
        self.assertTrue(result['taxAreaId'])
        addr = result['postalAddresses'][0]
        self.assertEqual(addr['city'], 'LOS ANGELES')
        self.assertTrue(addr['postalCode'].startswith('90012-'))
