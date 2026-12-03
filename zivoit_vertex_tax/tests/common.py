# -*- coding: utf-8 -*-
from odoo import Command
from odoo.addons.account.tests.common import AccountTestInvoicingCommon


class VertexCommon(AccountTestInvoicingCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.user.group_ids += cls.env.ref('sales_team.group_sale_manager')
        cls.us = cls.env.ref('base.us')
        cls.ca_state = cls.env.ref('base.state_us_5')   # California
        cls.or_state = cls.env.ref('base.state_us_37')  # Oregon
        company = cls.env.company
        company.partner_id.write({
            'street': '1 Market St', 'city': 'San Francisco', 'zip': '94105',
            'state_id': cls.ca_state.id, 'country_id': cls.us.id,
        })
        cls.tax_account = cls.env['account.account'].create({
            'name': 'Sales Tax Payable (Vertex)', 'code': 'VTX2100',
            'account_type': 'liability_current',
        })
        cls.config = cls.env['vertex.config'].create({
            'name': 'Vertex Test',
            'company_id': company.id,
            'use_simulator': True,
            'apply_to_all': True,
            'company_code': 'ZIVO',
            'tax_account_id': cls.tax_account.id,
        })
        cls.customer_ca = cls.env['res.partner'].create({
            'name': 'Golden Gate Retail', 'is_company': True,
            'street': '200 Santa Monica Blvd', 'city': 'Los Angeles', 'zip': '90012',
            'state_id': cls.ca_state.id, 'country_id': cls.us.id,
        })
        cls.customer_or = cls.env['res.partner'].create({
            'name': 'Portland Supplies', 'is_company': True,
            'street': '10 Pine St', 'city': 'Portland', 'zip': '97204',
            'state_id': cls.or_state.id, 'country_id': cls.us.id,
        })
        cls.customer_exempt = cls.env['res.partner'].create({
            'name': 'City School District', 'is_company': True,
            'street': '5 School Rd', 'city': 'Los Angeles', 'zip': '90012',
            'state_id': cls.ca_state.id, 'country_id': cls.us.id,
            'vertex_tax_exempt': True, 'vertex_exemption_certificate': 'EX-12345',
        })
        cls.customer_be = cls.env['res.partner'].create({
            'name': 'Brussels Trading', 'is_company': True, 'zip': '1000',
            'city': 'Brussels', 'country_id': cls.env.ref('base.be').id,
        })
        cls.prod_general = cls.env['product.product'].create({
            'name': 'Office Chair', 'default_code': 'CHAIR-01', 'list_price': 100.0,
            'type': 'consu', 'vertex_product_class': 'GENERAL',
            'taxes_id': [Command.set(cls.company_data['default_tax_sale'].ids)],
        })
        cls.prod_exempt = cls.env['product.product'].create({
            'name': 'Prescription Glasses', 'default_code': 'RX-01', 'list_price': 50.0,
            'type': 'consu', 'vertex_product_class': 'EXEMPT',
        })

    def _create_order(self, partner, lines=None):
        lines = lines or [(self.prod_general, 2, 100.0), (self.prod_exempt, 1, 50.0)]
        return self.env['sale.order'].create({
            'partner_id': partner.id,
            'order_line': [Command.create({
                'product_id': p.id, 'product_uom_qty': q, 'price_unit': price,
            }) for p, q, price in lines],
        })

    def _create_invoice(self, partner, move_type='out_invoice', lines=None):
        lines = lines or [(self.prod_general, 2, 100.0)]
        return self.env['account.move'].create({
            'move_type': move_type,
            'partner_id': partner.id,
            'invoice_date': '2026-12-01',
            'invoice_line_ids': [Command.create({
                'product_id': p.id, 'quantity': q, 'price_unit': price,
            }) for p, q, price in lines],
        })
