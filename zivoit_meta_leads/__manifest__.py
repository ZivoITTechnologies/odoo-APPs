# -*- coding: utf-8 -*-
# Part of ZivoIT Technologies. See LICENSE file for full copyright and licensing details.
{
    'name': 'Meta Lead Ads Connector | Facebook & Instagram Leads to Odoo CRM | ZivoIT',
    'version': '19.0.1.0.6',
    'summary': 'Facebook & Instagram Lead Ads to Odoo CRM in real time: signed webhooks, '
               'polling and backfill, multi-page, per-form field mapping, routing rules with '
               'round-robin, duplicate merge, UTM attribution, Conversions API feedback and a '
               'live dashboard.',
    'description': """
Meta Lead Ads Connector by ZivoIT
=================================
Capture every Facebook and Instagram Lead Ad submission in Odoo CRM within seconds.

* Real-time webhooks with X-Hub-Signature-256 verification, plus scheduled polling and historical backfill
* Multiple Meta apps, Business accounts, Pages and forms, in multiple companies
* One-click discovery of Pages and Lead Forms, automatic page subscription
* Per-form field mapping to any CRM lead field, including custom fields
* Routing rules by form, platform, campaign or answer, with round-robin salespeople
* Duplicate detection by email and phone with Create / Merge / Skip policies
* UTM attribution: campaign, ad set, ad, platform (Facebook / Instagram), organic flag
* Conversions API for CRM: send stage changes back to Meta to optimise ad delivery
* Speed-to-lead tracking, follow-up activities and an OWL dashboard
* Event queue with retry and backoff, test-lead simulator, token health monitoring
""",
    'category': 'Sales/CRM',
    'author': 'ZivoIT Technologies',
    'maintainer': 'ZivoIT Technologies',
    'company': 'ZivoIT Technologies',
    'website': 'https://www.zivoit.com',
    'support': 'info@zivoit.com',
    'license': 'OPL-1',
    'price': 19.0,
    'currency': 'USD',
    'depends': ['crm', 'mail', 'utm', 'phone_validation'],
    'external_dependencies': {'python': ['requests']},
    'data': [
        'security/zivoit_meta_security.xml',
        'security/ir.model.access.csv',
        'data/utm_data.xml',
        'data/ir_cron_data.xml',
        'wizard/meta_backfill_wizard_views.xml',
        'wizard/meta_simulate_wizard_views.xml',
        'views/meta_account_views.xml',
        'views/meta_page_form_views.xml',
        'views/meta_routing_rule_views.xml',
        'views/meta_lead_log_views.xml',
        'views/crm_lead_views.xml',
        'views/zivoit_meta_menus.xml',
    ],
    'assets': {
        'web.assets_backend': [
            'zivoit_meta_leads/static/src/dashboard/meta_dashboard.js',
            'zivoit_meta_leads/static/src/dashboard/meta_dashboard.xml',
            'zivoit_meta_leads/static/src/dashboard/meta_dashboard.scss',
        ],
        'web.assets_tests': [
            'zivoit_meta_leads/static/tests/tours/meta_dashboard_tour.js',
        ],
    },
    'images': ['static/description/banner.png'],
    'application': True,
    'installable': True,
    'auto_install': False,
}
