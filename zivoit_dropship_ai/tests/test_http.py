# -*- coding: utf-8 -*-
import json

from odoo.tests import HttpCase, tagged


@tagged('post_install', '-at_install', 'zivo_ds')
class TestHttp(HttpCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env
        env['zivo.ds.routing.rule'].search([]).write({'active': False})
        env['zivo.ds.margin.policy'].search([]).write({'active': False})
        env['zivo.ds.routing.rule'].create({'name': 'r', 'strategy': 'cheapest'})
        route = env.ref('stock_dropshipping.route_drop_shipping')
        route.company_id = False
        cls.supplier = env['res.partner'].create({'name': 'Portal Supplier', 'zivo_ds_is_supplier': True,
                                                  'email': 'portal.supplier@example.com', 'is_company': True})
        cls.supplier.action_zivo_ds_generate_api_key()
        cls.portal_user = env['res.users'].create({
            'name': 'Portal Supplier User', 'login': 'zivo_portal_supplier', 'password': 'zivo_portal_supplier',
            'email': 'portal.user@example.com', 'parent_id': cls.supplier.id,
            'group_ids': [(6, 0, [env.ref('base.group_portal').id])]})
        product = env['product.product'].create({
            'name': 'HTTP Lamp', 'default_code': 'DS-LAMP', 'type': 'consu', 'list_price': 900.0,
            'route_ids': [(6, 0, route.ids)], 'taxes_id': [(5, 0, 0)]})
        env['product.supplierinfo'].create({'partner_id': cls.supplier.id, 'product_tmpl_id': product.product_tmpl_id.id,
                                            'price': 400.0})
        customer = env['res.partner'].create({'name': 'Ravi Buyer', 'email': 'ravi@example.com', 'city': 'Pune'})
        so = env['sale.order'].create({'partner_id': customer.id, 'order_line': [
            (0, 0, {'product_id': product.id, 'product_uom_qty': 1, 'price_unit': 900.0, 'tax_ids': [(5, 0, 0)]})]})
        so.action_confirm()
        cls.po = so.order_line.purchase_line_ids.order_id
        cls.po.button_confirm()
        cls.product = product

    def _post_json(self, path, payload, key=None):
        headers = {'Content-Type': 'application/json', 'X-Api-Key': key if key is not None else self.supplier.zivo_ds_api_key}
        return self.url_open(path, data=json.dumps(payload), headers=headers)

    def test_01_api_auth_ack_tracking_status_stock(self):
        res = self._post_json('/zivo_dropship/api/v1/ack', {'po': self.po.name}, key='wrong-key-wrong-key-wrong')
        self.assertEqual(res.status_code, 401)
        res = self._post_json('/zivo_dropship/api/v1/ack', {'po': self.po.name})
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(res.json()['ack_state'], 'acknowledged')
        res = self._post_json('/zivo_dropship/api/v1/tracking', {'po': self.po.name, 'carrier': 'fedex',
                                                                 'tracking': '123456789012', 'eta': '2026-12-20'})
        self.assertEqual(res.status_code, 200, res.text)
        self.assertTrue(res.json()['valid'])
        res = self._post_json('/zivo_dropship/api/v1/status', {'tracking': '123456789012', 'status': 'delivered',
                                                               'location': 'Pune'})
        self.assertEqual(res.json()['state'], 'delivered')
        res = self._post_json('/zivo_dropship/api/v1/stock', {'lines': [{'sku': 'DS-LAMP', 'qty': 17, 'cost': 410}]})
        self.assertEqual(res.json()['updated'], 1)
        self.po.invalidate_recordset()
        self.assertTrue(self.po.zivo_ds_dispatch_date)
        line = self.env['zivo.ds.feed.line'].search([('partner_id', '=', self.supplier.id)])
        self.assertEqual(line.qty_available, 17)
        res = self._post_json('/zivo_dropship/api/v1/tracking', {'po': 'P-DOES-NOT-EXIST', 'tracking': 'X'})
        self.assertEqual(res.status_code, 404)

    def test_02_portal_supplier_flow(self):
        self.authenticate('zivo_portal_supplier', 'zivo_portal_supplier')
        res = self.url_open('/my/dropship?filterby=all')
        self.assertEqual(res.status_code, 200)
        self.assertIn(self.po.name, res.text)
        res = self.url_open('/my/dropship/%s' % self.po.id)
        self.assertEqual(res.status_code, 200)
        self.assertIn('Accept order', res.text)
        self.assertIn('Ravi Buyer', res.text)
        res = self.url_open('/my/dropship/%s/ack' % self.po.id, data={'decision': 'accept', 'csrf_token': self._csrf()})
        self.assertEqual(res.status_code, 200)
        self.po.invalidate_recordset()
        self.assertEqual(self.po.zivo_ds_ack_state, 'acknowledged')
        res = self.url_open('/my/dropship/%s/tracking' % self.po.id, data={
            'carrier': 'delhivery', 'tracking_ref': '555566667777, 555566668888', 'csrf_token': self._csrf()})
        self.assertEqual(res.status_code, 200)
        self.po.invalidate_recordset()
        self.assertEqual(len(self.po.zivo_ds_shipment_ids), 2)
        self.assertTrue(all(s.source == 'portal' for s in self.po.zivo_ds_shipment_ids))

    def test_03_other_supplier_cannot_see_po(self):
        other = self.env['res.partner'].create({'name': 'Other Supplier', 'is_company': True})
        self.env['res.users'].create({
            'name': 'Other', 'login': 'zivo_other', 'password': 'zivo_other_pw1', 'parent_id': other.id,
            'group_ids': [(6, 0, [self.env.ref('base.group_portal').id])]})
        self.authenticate('zivo_other', 'zivo_other_pw1')
        res = self.url_open('/my/dropship?filterby=all')
        self.assertNotIn(self.po.name, res.text)
        res = self.url_open('/my/dropship/%s' % self.po.id, allow_redirects=False)
        self.assertIn(res.status_code, (302, 303))

    def _csrf(self):
        res = self.url_open('/my/dropship/%s' % self.po.id)
        import re
        return re.search(r'name="csrf_token" value="([^"]+)"', res.text).group(1)
