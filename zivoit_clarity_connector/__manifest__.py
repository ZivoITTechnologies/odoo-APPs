# -*- coding: utf-8 -*-
# Part of Zivo IT Technologies. See LICENSE file for full copyright and licensing details.
{
    'name': 'Broadcom Clarity PPM Connector | Clarity ⇄ Odoo Projects, Tasks & Timesheets',
    'version': '19.0.1.0.0',
    'summary': 'Two-way Broadcom Clarity (Clarity PPM / CA PPM) integration for Odoo 19: sync projects, '
               'WBS tasks, assignments, resources and timesheets through the Clarity REST API, '
               'with API-key auth, incremental sync, custom attribute mapping and real-time webhook.',
    'description': """
Broadcom Clarity PPM Connector for Odoo 19
==========================================
Connect Odoo with Broadcom Clarity (formerly CA PPM / CA Clarity PPM) – SaaS, GCP or On-Premise.

* Clarity Resources -> Odoo Employees (match by email or name, optional auto-create)
* Clarity Projects / Investments -> Odoo Projects (status, stage, % complete, manager, schedule)
* Clarity Tasks / WBS (with parent tasks, milestones, assignments) -> Odoo Tasks
* Odoo Projects and Tasks -> Clarity (optional push)
* Odoo Timesheets -> Clarity Timesheets & Time Entries (per time period, idempotent, optional submit)
* Clarity approved Timesheets -> Odoo Timesheets (for costing / invoicing)
* Incremental sync on lastUpdatedDate, hourly scheduler, selective & full re-sync wizard
* Custom attribute mapping (Clarity Studio attributes <-> any Odoo field)
* Secure inbound webhook for real-time pushes from Clarity processes / GEL / AI agents
* Detailed sync logs, retry with back-off, multi-company, multiple Clarity connections
    """,
    'category': 'Services/Project',
    'author': 'Zivo IT Technologies',
    'company': 'Zivo IT Technologies',
    'maintainer': 'Zivo IT Technologies',
    'website': 'https://www.zivoit.com',
    'support': 'info@zivoit.com',
    'license': 'OPL-1',
    'price': 159.00,
    'currency': 'USD',
    'depends': ['project', 'hr_timesheet', 'mail'],
    'external_dependencies': {'python': ['requests']},
    'data': [
        'security/clarity_security.xml',
        'security/ir.model.access.csv',
        'data/ir_cron_data.xml',
        'views/clarity_instance_views.xml',
        'views/clarity_sync_log_views.xml',
        'views/project_views.xml',
        'views/menus.xml',
    ],
    'images': ['static/description/banner.png'],
    'installable': True,
    'application': True,
    'auto_install': False,
}
