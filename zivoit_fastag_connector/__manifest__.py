# Part of ZivoIT Technologies. See LICENSE file for full copyright and licensing details.
{
    'name': 'FASTag Odoo Connector | Toll Expense Management for Fleet, Logistics and Transport',
    'version': '19.0.1.0.0',
    'category': 'Human Resources/Fleet',
    'summary': 'Bring FASTag tolls into Odoo by API, webhook or bank statement. Track toll cost per '
               'vehicle, driver and trip, catch double deductions, claim refunds, watch wallet '
               'balances and post toll expenses to accounting. FASTag integration, toll management, '
               'NETC, fleet expense, transport, logistics, delivery, truck, India.',
    'description': """
FASTag Odoo Connector by ZivoIT Technologies
============================================
* Import toll crossings by REST API, webhook, or CSV / Excel bank statement
* Match each crossing with the vehicle, driver and trip
* Find double deductions, wrong vehicle class, wrong rate and impossible journeys
* Prepare disputes with a PDF letter, deadline and refund matching
* Low balance warnings and recharge suggestions
* Fleet costs, journal entries per vehicle, and toll billing to customers
* Dashboard, toll analysis and vehicle toll statement
""",
    'author': 'ZivoIT Technologies',
    'maintainer': 'ZivoIT Technologies',
    'company': 'ZivoIT Technologies',
    'website': 'https://www.zivoit.com',
    'support': 'info@zivoit.com',
    'license': 'OPL-1',
    'price': 21.0,
    'currency': 'USD',
    'depends': ['account_fleet'],
    'external_dependencies': {'python': ['requests', 'openpyxl', 'xlrd']},
    'data': [
        'security/fastag_security.xml',
        'security/ir.model.access.csv',
        'data/fastag_data.xml',
        'report/fastag_reports.xml',
        'data/mail_template_data.xml',
        'views/fastag_transaction_views.xml',
        'views/fastag_account_views.xml',
        'views/fastag_tag_views.xml',
        'views/fastag_dispute_views.xml',
        'views/fastag_trip_views.xml',
        'views/fleet_vehicle_views.xml',
        'views/res_config_settings_views.xml',
        'views/wizard_views.xml',
        'views/fastag_menus.xml',
    ],
    'demo': ['demo/fastag_demo.xml'],
    'assets': {
        'web.assets_backend': [
            'zivoit_fastag_connector/static/src/dashboard/*',
        ],
    },
    'images': ['static/description/banner.png'],
    'installable': True,
    'application': True,
}
