import base64

from odoo.tests import TransactionCase, new_test_user
from odoo.tools import file_open


class SalesRepCommon(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env['sales.rep.agent'].with_context(active_test=False).search([]).unlink()
        cls.env.company.name = 'ZivoIT Technologies'
        cls.owner = new_test_user(cls.env, 'sr_owner', groups='zivoit_sales_rep_ai.group_manager', email='owner@zivo.example', tz='Asia/Kolkata')
        cls.rep = new_test_user(cls.env, 'sr_rep', groups='zivoit_sales_rep_ai.group_user', email='rep@zivo.example', tz='Asia/Kolkata')
        cls.agent = cls.env['sales.rep.agent'].create({
            'name': 'Zivi', 'business_name': 'ZivoIT', 'user_id': cls.owner.id, 'widget_enabled': True})
        with file_open('zivoit_sales_rep_ai/tests/zivoit_like_knowledge.json', 'rb') as handle:
            cls.env['sales.rep.import'].create({'source': 'file', 'file': base64.b64encode(handle.read())}).action_import()
        cls.odoo = cls.env['sales.rep.service'].search([('name', '=', 'Odoo implementation')], limit=1)
        cls.us, cls.uk, cls.de = (cls.env.ref(f'base.{c}') for c in ('us', 'uk', 'de'))

    def _lead(self, **vals):
        return self.env['crm.lead'].create(dict({
            'name': 'Odoo project', 'type': 'lead', 'partner_name': 'Acme Tools', 'contact_name': 'Dana Lee',
            'email_from': 'dana@acme.example', 'phone': '+1 201 555 0123', 'country_id': self.us.id,
            'user_id': self.owner.id, 'sr_service_id': self.odoo.id}, **vals))
