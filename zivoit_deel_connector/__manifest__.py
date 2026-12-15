# -*- coding: utf-8 -*-
# Copyright 2026 Zivo IT Technologies (Shrisampadha Private Limited)
# License OPL-1 (https://www.odoo.com/documentation/19.0/legal/licenses.html)
{
    'name': 'Deel Connector | Deel Odoo Integration | Deel HR Payroll EOR Contractor Sync',
    'version': '19.0.1.0.1',
    'summary': 'Two-way Deel ⇄ Odoo connector: sync Deel people, departments, legal entities, '
               'EOR & contractor contracts, invoices to vendor bills, timesheets, time off and '
               'real-time webhooks. Deel integration, Deel API, global payroll, employer of record.',
    'description': """
Deel ⇄ Odoo Connector by Zivo IT Technologies
=============================================

Connect your Deel account (global payroll, Employer of Record, contractor
management and HRIS) to Odoo 19 and keep your workforce, contracts and
workforce costs in one place.

Key features
------------
* Secure connection with a Deel API token (production, sandbox or offline demo mode)
* Test connection, scheduled synchronisation and one-click manual sync
* People  -> Employees (match by Deel ID or work email, auto-create, manager hierarchy)
* Departments -> HR Departments, Legal entities -> Deel Legal Entities
* EOR, contractor (fixed, pay-as-you-go, milestone) and global payroll contracts
* Contractors created as vendors (res.partner) automatically
* Deel worker invoices and Deel fee invoices imported and converted into
  Odoo vendor bills (draft or posted) with a separate Deel fee line
* Timesheets pulled from Deel and Odoo timesheets pushed to Deel time-based contracts
* Time off requests with calendar view
* Real-time webhooks with HMAC-SHA256 signature verification (x-deel-signature)
* Retry with exponential back-off for rate limits (HTTP 429) and server errors
* Full sync log with created / updated / failed counters and duration
* Pivot and graph analysis of global workforce cost by country, currency and month
* Multi-company, multi-currency, access rights (Deel User / Deel Manager)
""",
    'category': 'Human Resources',
    'author': 'Zivo IT Technologies',
    'maintainer': 'Zivo IT Technologies',
    'company': 'Zivo IT Technologies',
    'website': 'https://www.zivoit.com',
    'support': 'info@zivoit.com',
    'license': 'OPL-1',
    'price': 159.00,
    'currency': 'USD',
    'depends': [
        'base',
        'mail',
        'hr',
        'hr_timesheet',
        'account',
    ],
    'external_dependencies': {
        'python': ['requests'],
    },
    'data': [
        'security/deel_security.xml',
        'security/ir.model.access.csv',
        'data/ir_cron_data.xml',
        'data/ir_sequence_data.xml',
        'wizard/deel_sync_wizard_views.xml',
        'views/deel_backend_views.xml',
        'views/deel_contract_views.xml',
        'views/deel_invoice_views.xml',
        'views/deel_timesheet_views.xml',
        'views/deel_time_off_views.xml',
        'views/deel_legal_entity_views.xml',
        'views/deel_sync_log_views.xml',
        'views/deel_webhook_event_views.xml',
        'views/hr_employee_views.xml',
        'views/account_move_views.xml',
        'views/account_analytic_line_views.xml',
        'views/deel_menus.xml',
    ],
    'assets': {
        'web.assets_backend': [
            'zivoit_deel_connector/static/src/scss/deel_connector.scss',
        ],
    },
    'images': [
        'static/description/banner.png',
    ],
    'installable': True,
    'application': True,
    'auto_install': False,
}
