# -*- coding: utf-8 -*-
import io
import json
import re
import zipfile

from odoo.tests import HttpCase, new_test_user, tagged


@tagged('post_install', '-at_install', 'zrs')
class TestHttp(HttpCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.partner = cls.env['res.partner'].create({'name': 'Http Partner', 'ref': 'HTTP-1', 'city': 'Pune'})
        cls.template = cls.env['zrs.template'].create({
            'name': 'Http Card', 'model_id': cls.env['ir.model']._get('res.partner').id,
            'sample_res_id': cls.partner.id,
            'element_ids': [(0, 0, {'element_type': 'heading', 'content': 'Card {{name}}'}),
                            (0, 0, {'element_type': 'field', 'field_path': 'city'})],
        })
        new_test_user(cls.env, login='zrs_http_designer', password='zrs_http_designer',
                      groups='base.group_user,zivoit_report_studio.group_zrs_designer')
        new_test_user(cls.env, login='zrs_portal', password='zrs_portal', groups='base.group_portal')

    def test_preview_route(self):
        self.authenticate('admin', 'admin')
        response = self.url_open('/zivoit_report_studio/preview/%s?res_id=%s' % (self.template.id, self.partner.id))
        self.assertEqual(response.status_code, 200)
        text = re.sub(r'\s+', ' ', re.sub(r'<[^>]+>', ' ', response.text))
        self.assertIn('Card Http Partner', text)
        self.assertIn('Pune', text)
        response = self.url_open('/zivoit_report_studio/preview/%s' % self.template.id)
        self.assertIn('Http Partner', response.text)
        response = self.url_open('/zivoit_report_studio/preview/999999')
        self.assertEqual(response.status_code, 404)
        response = self.url_open('/zivoit_report_studio/preview/%s?res_id=abc' % self.template.id)
        self.assertEqual(response.status_code, 400)

    def test_xlsx_and_export_routes(self):
        self.authenticate('admin', 'admin')
        response = self.url_open('/zivoit_report_studio/xlsx/%s?res_ids=%s' % (self.template.id, self.partner.id))
        self.assertEqual(response.status_code, 200)
        self.assertIn('spreadsheetml', response.headers['Content-Type'])
        with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
            self.assertIn('xl/workbook.xml', archive.namelist())
        response = self.url_open('/zivoit_report_studio/export/%s' % self.template.id)
        self.assertEqual(response.status_code, 200)
        data = json.loads(response.content)
        self.assertEqual(data['model'], 'res.partner')
        self.assertEqual(len(data['elements']), 2)

    def test_routes_require_login(self):
        response = self.url_open('/zivoit_report_studio/preview/%s' % self.template.id, allow_redirects=False)
        self.assertIn(response.status_code, (302, 303))

    def test_portal_user_denied(self):
        self.authenticate('zrs_portal', 'zrs_portal')
        response = self.url_open('/zivoit_report_studio/export/%s' % self.template.id)
        self.assertNotEqual(response.status_code, 200)

    def test_designer_tour(self):
        self.start_tour('/odoo/action-zrs_designer?template_id=%s' % self.template.id, 'zrs_designer_tour',
                        login='zrs_http_designer')
        self.template.invalidate_recordset()
        self.assertEqual(self.template.state, 'published')
        self.assertEqual(self.template.layout, 'clean')
        self.assertIn('Tour Heading', ' '.join(c for c in self.template.element_ids.mapped('content') if c))
        heading = self.template.element_ids.filtered(lambda e: (e.content or '').startswith('Tour Heading'))
        self.assertEqual(heading.col_span, '6')
        self.assertEqual(len(self.template.element_ids), 3)
        self.assertTrue(self.template.report_action_id.binding_model_id)
