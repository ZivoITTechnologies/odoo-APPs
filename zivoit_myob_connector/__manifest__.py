# -*- coding: utf-8 -*-
# Part of Zivo IT Technologies. See LICENSE file for full copyright and licensing details.
{
    'name': 'MYOB Odoo Connector | MYOB Business AccountRight Integration | Two-Way Sync',
    'version': '19.0.1.0.2',
    'category': 'Accounting/Accounting',
    'summary': 'Two-way MYOB Business / AccountRight and Odoo connector: customers, '
               'suppliers, items, invoices, bills, payments, chart of accounts and '
               'tax codes with OAuth 2.0, granular scopes, scheduled sync and sync logs. '
               'MYOB integration, MYOB sync, AccountRight connector, MYOB accounting.',
    'description': """
MYOB Odoo Connector by Zivo IT Technologies
===========================================
Connect Odoo 19 with MYOB Business (AccountRight online company files):

* Secure OAuth 2.0 with MYOB granular data scopes (mandatory from 2026)
* Automatic access-token refresh, retry with back-off on rate limits
* Import chart of accounts and tax codes, auto-map MYOB tax codes to Odoo taxes
* Two-way sync of customers, suppliers and items (products)
* Export customer invoices and vendor bills (Item and Service layouts)
* Import MYOB sale invoices and purchase bills into Odoo
* Export customer and supplier payments, applied to the matching MYOB invoice/bill
* RowVersion-based safe updates, duplicate protection through record mapping
* Scheduled sync (cron), manual sync wizard, one-click "Send to MYOB" buttons
* Detailed sync logs with request payloads and error messages
* Multi-company, multi company-file support
""",
    'author': 'Zivo IT Technologies',
    'maintainer': 'Zivo IT Technologies',
    'company': 'Zivo IT Technologies',
    'website': 'https://www.zivoit.com',
    'support': 'info@zivoit.com',
    'license': 'OPL-1',
    'price': 59.0,
    'currency': 'USD',
    'depends': ['account', 'product', 'mail'],
    'external_dependencies': {'python': ['requests']},
    'data': [
        'security/myob_security.xml',
        'security/ir.model.access.csv',
        'data/ir_cron_data.xml',
        'views/myob_backend_views.xml',
        'views/myob_master_data_views.xml',
        'views/myob_mapping_views.xml',
        'views/myob_sync_log_views.xml',
        'views/res_partner_views.xml',
        'views/product_views.xml',
        'views/account_move_views.xml',
        'wizard/myob_sync_wizard_views.xml',
        'views/myob_menus.xml',
    ],
    'images': ['static/description/banner.png'],
    'installable': True,
    'application': True,
    'auto_install': False,
}
