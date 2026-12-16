# -*- coding: utf-8 -*-
import json
import time

from odoo import _, api, fields, models


class ZivoitMetaSimulateWizard(models.TransientModel):
    _name = 'zivoit.meta.simulate.wizard'
    _description = 'Send a Test Meta Lead'

    account_id = fields.Many2one('zivoit.meta.account', required=True)
    form_id = fields.Many2one('zivoit.meta.form', domain="[('account_id', '=', account_id)]")
    full_name = fields.Char(default='Priya Sharma', required=True)
    email = fields.Char(default='priya.sharma@example.com')
    phone = fields.Char(default='+91 98765 43210')
    company_name = fields.Char(default='Sharma Interiors')
    city = fields.Char(default='Hyderabad')
    extra_answers = fields.Text(
        'Extra Answers', default='budget: 5-10 Lakhs\npreferred_time: Morning',
        help='One "question_key: answer" per line.')
    platform = fields.Selection([('fb', 'Facebook'), ('ig', 'Instagram')], default='fb', required=True)
    campaign_name = fields.Char(default='Winter Lead Campaign')
    adset_name = fields.Char(default='Hyderabad 25-45')
    ad_name = fields.Char(default='Carousel - Modular Kitchens')

    @api.model
    def default_get(self, fields_list):
        res = super().default_get(fields_list)
        if not res.get('account_id') and self.env.context.get('active_model') == 'zivoit.meta.account':
            res['account_id'] = self.env.context.get('active_id')
        return res

    def _build_lead(self):
        self.ensure_one()
        field_data = []
        for key, value in (('full_name', self.full_name), ('email', self.email), ('phone_number', self.phone),
                           ('company_name', self.company_name), ('city', self.city)):
            if value:
                field_data.append({'name': key, 'values': [value]})
        for line in (self.extra_answers or '').splitlines():
            if ':' in line:
                key, value = line.split(':', 1)
                if key.strip():
                    field_data.append({'name': key.strip(), 'values': [value.strip()]})
        now = int(time.time())
        return {
            'id': 'TEST-%s-%s' % (now, self.id),
            'created_time': time.strftime('%Y-%m-%dT%H:%M:%S+0000', time.gmtime(now)),
            'form_id': self.form_id.form_id if self.form_id else 'TEST-FORM',
            'ad_id': '120200000000000001', 'ad_name': self.ad_name,
            'adset_id': '120200000000000002', 'adset_name': self.adset_name,
            'campaign_id': '120200000000000003', 'campaign_name': self.campaign_name,
            'platform': self.platform, 'is_organic': False, 'field_data': field_data,
        }

    def action_send(self):
        self.ensure_one()
        data = self._build_lead()
        Log = self.env['zivoit.meta.lead.log']
        log, _created = Log._ingest(self.account_id, data, source='simulate', form=self.form_id,
                                    page=self.form_id.page_id, raw={'simulated': True, 'lead': data}, is_test=True)
        log._process()
        if log.lead_id:
            return {'type': 'ir.actions.act_window', 'res_model': 'crm.lead', 'res_id': log.lead_id.id,
                    'view_mode': 'form', 'target': 'current'}
        return {'type': 'ir.actions.act_window', 'res_model': 'zivoit.meta.lead.log', 'res_id': log.id,
                'view_mode': 'form', 'target': 'current', 'name': _('Test Lead')}
