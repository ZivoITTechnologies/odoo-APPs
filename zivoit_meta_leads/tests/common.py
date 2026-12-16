# -*- coding: utf-8 -*-
import time
from contextlib import contextmanager
from unittest.mock import patch

from odoo.tests.common import TransactionCase

from odoo.addons.zivoit_meta_leads.models.meta_api import MetaGraphClient

CLIENT = 'odoo.addons.zivoit_meta_leads.models.meta_api.MetaGraphClient'


def meta_lead(leadgen_id='9001', form_id='FORM1', platform='fb', created=None, **answers):
    answers = answers or {'full_name': 'Ravi Kumar', 'email': 'Ravi.Kumar@Example.com',
                          'phone_number': '+91 98765 11111', 'city': 'Hyderabad'}
    return {
        'id': leadgen_id,
        'created_time': created or time.strftime('%Y-%m-%dT%H:%M:%S+0000', time.gmtime(time.time() - 30)),
        'form_id': form_id, 'ad_id': 'AD1', 'ad_name': 'Kitchen Carousel', 'adset_id': 'AS1',
        'adset_name': 'Hyderabad 25-45', 'campaign_id': 'C1', 'campaign_name': 'Winter Campaign',
        'platform': platform, 'is_organic': False,
        'field_data': [{'name': k, 'values': [v]} for k, v in answers.items()],
    }


class MetaCommon(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env = cls.env(context=dict(cls.env.context, tracking_disable=True))
        cls.company = cls.env.company
        cls.company.country_id = cls.env.ref('base.in')
        cls.team = cls.env['crm.team'].create({'name': 'Meta Team'})
        cls.user_a = cls.env['res.users'].create({
            'name': 'Sales A', 'login': 'meta_sales_a', 'email': 'a@zivo.test',
            'group_ids': [(6, 0, [cls.env.ref('sales_team.group_sale_salesman').id])]})
        cls.user_b = cls.env['res.users'].create({
            'name': 'Sales B', 'login': 'meta_sales_b', 'email': 'b@zivo.test',
            'group_ids': [(6, 0, [cls.env.ref('sales_team.group_sale_salesman').id])]})
        cls.account = cls.env['zivoit.meta.account'].create({
            'name': 'Zivo Demo', 'app_id': '111', 'app_secret': 'shhh-secret', 'access_token': 'USER-TOKEN',
            'state': 'connected', 'team_id': cls.team.id, 'user_id': cls.user_a.id,
            'duplicate_policy': 'merge', 'sync_mode': 'both',
        })
        cls.page = cls.env['zivoit.meta.page'].create({
            'name': 'Zivo Interiors', 'page_id': 'PAGE1', 'account_id': cls.account.id,
            'page_access_token': 'PAGE-TOKEN'})
        cls.form = cls.env['zivoit.meta.form'].create({
            'name': 'Kitchen Quote', 'form_id': 'FORM1', 'account_id': cls.account.id, 'page_id': cls.page.id})
        cls.form._sync_questions([
            {'key': 'full_name', 'label': 'Full name', 'type': 'FULL_NAME'},
            {'key': 'email', 'label': 'Email', 'type': 'EMAIL'},
            {'key': 'phone_number', 'label': 'Phone', 'type': 'PHONE'},
            {'key': 'city', 'label': 'City', 'type': 'CITY'},
            {'key': 'budget', 'label': 'What is your budget?', 'type': 'CUSTOM'},
        ])
        cls.Log = cls.env['zivoit.meta.lead.log']

    @contextmanager
    def mock_client(self, **methods):
        patchers = [patch.object(MetaGraphClient, name, autospec=True, side_effect=fn) for name, fn in methods.items()]
        mocks = [p.start() for p in patchers]
        try:
            yield dict(zip(methods, mocks))
        finally:
            for p in patchers:
                p.stop()

    def ingest(self, data, source='poll', account=None):
        log, created = self.Log._ingest(account or self.account, data, source=source, page=self.page)
        log._process()
        return log
