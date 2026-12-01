# -*- coding: utf-8 -*-
# Part of ZivoIT DropShip Control Tower AI. See LICENSE file for full copyright and licensing details.
{
    'name': 'DropShip Control Tower AI | Multi-Vendor Dropship Routing, Margin Guard, Supplier SLA, RMA & GST',
    'version': '19.0.1.0.0',
    'summary': 'Smart multi-vendor dropship routing, margin guard, supplier portal & SLA watchdog, '
               'multi-package tracking, dropship RMA, vendor bill matching, India Bill-to/Ship-to GST '
               'and AI assistants for Odoo 19.',
    'description': """
DropShip Control Tower AI by ZivoIT Technologies
================================================
Run dropshipping by exception inside Odoo 19:

* Smart Sourcing Engine: own stock first, then the best supplier by live stock, landed cost,
  lead time, region and supplier score, with a full decision log.
* Supplier Feed Hub: import supplier stock, cost and lead time from CSV/XLSX.
* Margin Guard: block or flag orders that would ship below your margin floor.
* Supplier Portal & SLA Watchdog: acknowledgement, dispatch and tracking deadlines with exceptions.
* Shipments: several packages and carriers per dropship order, tracking-number validation.
* Dropship RMA: customer credit note and supplier refund linked in one record.
* Vendor bill matching against the dropship purchase order and shipments.
* India GST: Bill-to/Ship-to data for e-way bills (Ship-to GSTIN or URP, dispatch-from supplier).
* AI layer (OpenAI, Anthropic Claude, Google Gemini or offline rules): delay risk,
  supplier email reader, return-reason classifier and a control-tower copilot.
""",
    'category': 'Inventory/Purchase',
    'author': 'ZivoIT Technologies',
    'maintainer': 'ZivoIT Technologies',
    'company': 'Shrisampadha Private Limited (Trade Name: Zivo IT Technologies)',
    'website': 'https://www.zivoit.com',
    'support': 'info@zivoit.com',
    'license': 'OPL-1',
    'price': 399.00,
    'currency': 'USD',
    'depends': [
        'sale_management',
        'sale_stock',
        'purchase_stock',
        'stock_dropshipping',
        'sale_purchase_stock',
        'account',
        'portal',
        'mail',
    ],
    'external_dependencies': {'python': []},
    'data': [
        'security/zivo_ds_security.xml',
        'security/ir.model.access.csv',
        'data/ir_sequence_data.xml',
        'data/zivo_ds_data.xml',
        'data/ir_cron_data.xml',
        'data/mail_template_data.xml',
        'report/zivo_ds_reports.xml',
        'wizard/zivo_ds_copilot_views.xml',
        'wizard/zivo_ds_email_reader_views.xml',
        'wizard/zivo_ds_feed_import_views.xml',
        'views/zivo_ds_exception_views.xml',
        'views/zivo_ds_routing_views.xml',
        'views/zivo_ds_feed_views.xml',
        'views/zivo_ds_shipment_views.xml',
        'views/zivo_ds_rma_views.xml',
        'views/zivo_ds_scorecard_views.xml',
        'views/res_partner_views.xml',
        'views/sale_order_views.xml',
        'views/purchase_order_views.xml',
        'views/stock_picking_views.xml',
        'views/account_move_views.xml',
        'views/res_config_settings_views.xml',
        'views/portal_templates.xml',
        'views/zivo_ds_menus.xml',
    ],
    'demo': [
        'data/zivo_ds_demo.xml',
    ],
    'assets': {
        'web.assets_backend': [
            'zivoit_dropship_ai/static/src/dashboard/*',
            'zivoit_dropship_ai/static/src/scss/*.scss',
        ],
    },
    'images': [
        'static/description/banner.png',
    ],
    'installable': True,
    'application': True,
    'auto_install': False,
}
