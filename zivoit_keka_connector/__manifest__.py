# -*- coding: utf-8 -*-
# Copyright 2026 Zivo IT Technologies (Shrisampadha Private Limited)
# License OPL-1 (https://www.odoo.com/documentation/19.0/legal/licenses.html)
{
    'name': 'Keka HR Odoo Connector | Keka HRMS Integration | Employees, Attendance, Leave Sync',
    'version': '19.0.1.0.1',
    'category': 'Human Resources',
    'summary': 'Two-way Keka HRMS and Odoo integration: sync employees, departments, '
               'job titles, locations, attendance, leave types, leave requests and leave '
               'balances. Push Odoo time off and biometric punches back to Keka. '
               'Keka connector, Keka integration, Keka HR, Keka HRMS, Keka API, '
               'Keka payroll, HRMS connector, India HR, attendance sync, leave sync',
    'description': """
Keka HR Odoo Connector
======================
Connect Keka HRMS with Odoo 19 (Community and Enterprise).

* Secure OAuth 2.0 (kekaapi grant) with automatic token renewal
* Production and Sandbox environments, multi-company, multiple Keka tenants
* Import employees with managers, departments, job titles and work locations
* Import attendance (first in / last out) into Odoo Attendances
* Import leave types and leave requests with their approval status
* Leave balance snapshot per employee and leave type
* Push Odoo time off requests to Keka
* Push Odoo attendance punches to Keka (Attendance Log Ingestion API)
* Create new Odoo employees in Keka and push personal detail changes
* Incremental sync, 90-day date windows, 50 requests/minute rate limiter, 429 retry
* Scheduled sync, detailed sync logs and error reporting
""",
    'author': 'Zivo IT Technologies',
    'maintainer': 'Zivo IT Technologies',
    'company': 'Zivo IT Technologies',
    'website': 'https://www.zivoit.com',
    'support': 'info@zivoit.com',
    'depends': ['hr', 'hr_attendance', 'hr_holidays', 'mail'],
    'external_dependencies': {'python': ['requests']},
    'data': [
        'security/keka_security.xml',
        'security/ir.model.access.csv',
        'data/ir_cron.xml',
        'views/keka_connection_views.xml',
        'views/keka_sync_log_views.xml',
        'views/keka_leave_balance_views.xml',
        'views/hr_views.xml',
        'wizard/keka_sync_wizard_views.xml',
        'views/keka_menus.xml',
    ],
    'images': ['static/description/banner.png'],
    'price': 109.00,
    'currency': 'USD',
    'license': 'OPL-1',
    'installable': True,
    'application': True,
    'auto_install': False,
}
