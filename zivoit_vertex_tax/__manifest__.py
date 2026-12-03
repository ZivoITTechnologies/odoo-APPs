# -*- coding: utf-8 -*-
# Part of ZivoIT Technologies. See LICENSE file for full copyright and licensing details.
{
    'name': 'Vertex Tax Connector | Vertex O Series Sales Tax Integration',
    'version': '19.0.1.0.0',
    'category': 'Accounting/Accounting',
    'summary': 'Real-time Vertex O Series sales & use tax calculation for Odoo '
               'quotations, sales orders, customer invoices and credit notes, '
               'with address cleansing, tax commit, jurisdiction breakdown and audit logs. '
               'Vertex | Vertex O Series | Vertex Cloud | Sales Tax | Use Tax | US Sales Tax '
               '| Tax Engine | Tax Compliance | AvaTax alternative',
    'description': """
Vertex O Series Tax Connector for Odoo 19
=========================================
* OAuth 2.0 (client credentials) for O Series Cloud (VERX IDP & legacy), On-Demand and On-Premise
* Quotation tax calculation on sales orders (QUOTATION message)
* Invoice tax calculation and commit on posting (INVOICE message)
* Credit notes sent as negative transactions; transaction delete on reset to draft / cancel
* Address cleansing and Tax Area ID lookup on customers
* Vertex product class mapping on products and product categories
* Customer codes, tax exemption and exemption certificates
* Per-jurisdiction tax breakdown on every document
* Full request / response API logs with automatic purge
* Built-in Simulation Mode to test the full flow before Vertex credentials arrive
* Multi-company, bulk recompute wizard, block or warn on API errors
    """,
    'author': 'Zivo IT Technologies',
    'maintainer': 'Zivo IT Technologies',
    'company': 'Zivo IT Technologies',
    'website': 'https://www.zivoit.com',
    'support': 'info@zivoit.com',
    'depends': ['account', 'sale_management'],
    'external_dependencies': {'python': ['requests']},
    'data': [
        'security/vertex_security.xml',
        'security/ir.model.access.csv',
        'data/ir_cron_data.xml',
        'views/vertex_config_views.xml',
        'views/vertex_log_views.xml',
        'views/vertex_tax_line_views.xml',
        'views/account_fiscal_position_views.xml',
        'views/account_tax_views.xml',
        'views/res_partner_views.xml',
        'views/product_views.xml',
        'views/sale_order_views.xml',
        'views/account_move_views.xml',
        'wizard/vertex_bulk_compute_views.xml',
        'views/vertex_menus.xml',
    ],
    'images': ['static/description/banner.png'],
    'license': 'OPL-1',
    'price': 189.0,
    'currency': 'USD',
    'installable': True,
    'application': True,
    'auto_install': False,
}
