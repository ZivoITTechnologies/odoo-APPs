# -*- coding: utf-8 -*-
# Part of Zivo IT Technologies. See LICENSE file for full copyright and licensing details.
{
    'name': 'Xero Odoo Connector | Two-Way Xero Accounting Sync (Granular Scopes Ready)',
    'version': '19.0.1.0.2',
    'summary': 'Two-way Xero - Odoo sync: contacts, products, invoices, bills, credit notes, '
               'payments, chart of accounts and tax rates with OAuth 2.0, webhooks and auto-sync.',
    'description': """
Xero Odoo Connector by Zivo IT Technologies
===========================================
Connect one or more Xero organisations to Odoo 19 and keep accounting data in sync.

* Secure OAuth 2.0 authorization-code flow with automatic token refresh
* New Xero granular scopes (apps created after 2 March 2026) + legacy broad scopes
* Multi-organisation and multi-company
* Import / export contacts, items, invoices, bills, credit notes and payments
* Import chart of accounts and tax rates with automatic mapping
* Real-time Xero webhooks (HMAC-SHA256 verified) for contacts and invoices
* Incremental sync with If-Modified-Since, paging and rate-limit handling (HTTP 429)
* Per-record "Push to Xero" buttons, bulk export actions and detailed sync logs
    """,
    'author': 'Zivo IT Technologies',
    'maintainer': 'Zivo IT Technologies',
    'company': 'Zivo IT Technologies',
    'website': 'https://www.zivoit.com',
    'support': 'info@zivoit.com',
    'category': 'Accounting/Accounting',
    'license': 'OPL-1',
    'price': 59.00,
    'currency': 'USD',
    'depends': ['mail', 'account', 'product'],
    'external_dependencies': {'python': ['requests']},
    'data': [
        'security/xero_security.xml',
        'security/ir.model.access.csv',
        'data/ir_cron_data.xml',
        'views/xero_instance_views.xml',
        'views/xero_mapping_views.xml',
        'views/xero_sync_log_views.xml',
        'views/xero_webhook_event_views.xml',
        'views/res_partner_views.xml',
        'views/product_views.xml',
        'views/account_move_views.xml',
        'views/account_payment_views.xml',
        'wizard/xero_sync_wizard_views.xml',
        'views/xero_menus.xml',
    ],
    'images': ['static/description/banner.png'],
    'installable': True,
    'application': True,
    'auto_install': False,
}
