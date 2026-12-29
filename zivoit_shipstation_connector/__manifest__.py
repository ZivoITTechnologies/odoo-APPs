{
    'name': 'ShipStation Odoo Connector | Rate Shopping, Labels, Tracking, Returns (API V1 & V2)',
    'version': '19.0.1.0.0',
    'category': 'Supply Chain/Delivery',
    'summary': 'ShipStation connector for Odoo: compare UPS, FedEx, USPS and DHL rates, buy shipping labels in bulk, '
               'live tracking, return labels, end-of-day manifests, shipping rules, order import and cost analysis',
    'description': """
ShipStation Odoo Connector by ZivoIT
====================================
Compare carriers, print labels and follow every parcel without leaving Odoo.
Works with ShipStation API V2 and V1, on Odoo Community and Enterprise.
""",
    'author': 'ZivoIT Technologies',
    'maintainer': 'ZivoIT Technologies',
    'website': 'https://www.zivoit.com',
    'support': 'info@zivoit.com',
    'license': 'OPL-1',
    'price': 29.00,
    'currency': 'USD',
    'depends': ['mail', 'sale_management', 'stock_delivery'],
    'data': [
        'security/shipstation_security.xml',
        'security/ir.model.access.csv',
        'security/ir_rules.xml',
        'data/shipstation_data.xml',
        'views/shipstation_label_views.xml',
        'views/shipstation_account_views.xml',
        'views/shipstation_wizard_views.xml',
        'views/delivery_views.xml',
        'views/portal_templates.xml',
        'views/menus.xml',
    ],
    'images': ['static/description/banner.png'],
    'installable': True,
    'application': True,
}
