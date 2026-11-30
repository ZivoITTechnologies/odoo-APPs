# -*- coding: utf-8 -*-
# Part of Zivo IT Technologies. See LICENSE file for full copyright and licensing details.
{
    'name': 'ZivoIT Report Studio AI - No-Code PDF, Excel & Label Report Designer',
    'version': '19.0.1.0.0',
    'category': 'Productivity',
    'summary': 'No-code report designer for Odoo 19: design PDF documents, Excel exports and '
               'barcode / QR labels for any model with drag and drop, live preview and AI layout '
               'generation. 31 ready layouts, conditional sections, version history, scheduled emails.',
    'description': """
ZivoIT Report Studio AI
=======================
Design professional PDF reports, Excel exports and barcode / QR labels for ANY Odoo model
with a drag-and-drop designer - no QWeb, no XML, no developer.

* Visual drag-and-drop designer with live preview on real records
* Works on any model: Sales, Invoices, Purchase, Inventory, Contacts, Products, custom models
* 15 building blocks: headings, rich text with field placeholders, fields, field blocks,
  totals, line tables with sums, address blocks, images & logos, barcodes, QR codes,
  signatures, terms & conditions, separators, spacers and page breaks
* Conditional sections and filtered line tables using standard Odoo domains
* Company document layout, clean layout or internal layout; portrait / landscape; colours & fonts
* Excel export: one sheet per document or one row per record
* Barcode & QR label designer for A4 sheets or label rolls
* AI layout generation from a plain-English prompt or a photo / PDF of your old ERP document
  (any OpenAI-compatible API), plus a built-in offline smart layout generator
* Template gallery with 30+ ready layouts
* Version history with one-click restore, JSON export / import between databases
* Scheduled email of reports (daily / weekly / monthly)
* Multi-company, multi-language and access rights
    """,
    'author': 'Zivo IT Technologies',
    'maintainer': 'Zivo IT Technologies',
    'company': 'Zivo IT Technologies',
    'website': 'https://www.zivoit.com',
    'support': 'info@zivoit.com',
    'license': 'OPL-1',
    'price': 350.0,
    'currency': 'USD',
    'depends': ['base', 'web', 'mail'],
    'external_dependencies': {'python': ['xlsxwriter']},
    'data': [
        'security/zrs_security.xml',
        'security/ir.model.access.csv',
        'data/zrs_cron.xml',
        'data/zrs_gallery_data.xml',
        'views/zrs_template_views.xml',
        'views/zrs_element_views.xml',
        'views/zrs_version_views.xml',
        'views/zrs_gallery_views.xml',
        'wizard/zrs_ai_wizard_views.xml',
        'wizard/zrs_import_wizard_views.xml',
        'views/res_config_settings_views.xml',
        'views/zrs_menus.xml',
        'data/zrs_resync.xml',
    ],
    'assets': {
        'web.assets_backend': [
            'zivoit_report_studio/static/src/designer/designer.scss',
            'zivoit_report_studio/static/src/designer/designer.js',
            'zivoit_report_studio/static/src/designer/designer.xml',
        ],
        'web.report_assets_common': [
            'zivoit_report_studio/static/src/scss/zrs_report.scss',
        ],
        'web.assets_tests': [
            'zivoit_report_studio/static/tests/tours/zrs_designer_tour.js',
        ],
    },
    'images': [
        'static/description/banner.png',
        'static/description/icon.png',
    ],
    'installable': True,
    'application': True,
    'auto_install': False,
}
