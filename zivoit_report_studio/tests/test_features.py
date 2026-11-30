# -*- coding: utf-8 -*-
import base64
import io
import json
import zipfile
from unittest.mock import patch

from dateutil.relativedelta import relativedelta

from odoo import fields
from odoo.exceptions import UserError
from odoo.tests import tagged

from .common import ZrsCommon


def xlsx_text(content):
    """Return all strings and sheet XML of an xlsx file."""
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        names = archive.namelist()
        text = ''
        for name in names:
            if name.startswith('xl/') and name.endswith('.xml'):
                text += archive.read(name).decode('utf-8')
        return names, text


class FakeResponse:
    def __init__(self, payload, status=200):
        self.payload = payload
        self.status_code = status
        self.text = json.dumps(payload)

    def json(self):
        return self.payload


@tagged('post_install', '-at_install', 'zrs')
class TestExcel(ZrsCommon):

    def test_document_mode(self):
        template = self.make_partner_template(report_kind='excel')
        content = template.render_xlsx(self.partner)
        names, text = xlsx_text(content)
        self.assertIn('xl/workbook.xml', names)
        self.assertIn('Customer Zivo Test Customer', text)
        self.assertIn('Child Two', text)
        self.assertIn('customer@zivo-test.example', text)
        self.assertIn('VIP ONLY CUST-001', text)
        self.assertNotIn('NEVER SHOWN', text)

    def test_list_mode_and_sum(self):
        template = self.Template.create({
            'name': 'Companies', 'model_id': self.env['ir.model']._get('res.company').id,
            'report_kind': 'excel', 'excel_mode': 'list',
            'element_ids': [(0, 0, {'element_type': 'heading', 'content': 'Company List'}),
                            (0, 0, {'element_type': 'fields_block', 'line_ids': [
                                (0, 0, {'field_path': 'name', 'label': 'Company Name'}),
                                (0, 0, {'field_path': 'currency_id', 'label': 'Currency'})]})],
        })
        content = template.render_xlsx(self.env['res.company'].search([]))
        _names, text = xlsx_text(content)
        self.assertIn('Company Name', text)
        self.assertIn(self.env.company.name, text)
        self.assertIn(self.env.company.currency_id.name, text)

    def test_server_action_binding(self):
        template = self.make_partner_template(report_kind='excel')
        template.action_publish()
        server = template.server_action_id
        self.assertTrue(server)
        self.assertEqual(server.binding_model_id, self.partner_model)
        self.assertFalse(template.report_action_id.binding_model_id)
        action = server.with_context(active_model='res.partner', active_ids=self.partner.ids,
                                     active_id=self.partner.id).run()
        self.assertEqual(action['type'], 'ir.actions.act_url')
        self.assertIn('res_ids=%s' % self.partner.id, action['url'])
        template.action_unpublish()
        self.assertFalse(server.binding_model_id)

    def test_many_sheets_unique_names(self):
        template = self.make_partner_template(report_kind='excel')
        twins = self.env['res.partner'].create([{'name': 'Twin'}, {'name': 'Twin'}, {'name': 'Bad/Name:*?'}])
        names, text = xlsx_text(template.render_xlsx(twins))
        self.assertIn('Twin (2)', text)
        self.assertIn('Bad-Name---', text)


@tagged('post_install', '-at_install', 'zrs')
class TestAi(ZrsCommon):

    def test_smart_layout_partner(self):
        wizard = self.env['zrs.ai.wizard'].create({
            'model_id': self.partner_model.id, 'name': 'AI Card',
            'prompt': 'Green landscape card with QR code and barcode, clean with logo',
        })
        self.assertFalse(wizard.has_api_key)
        action = wizard.action_generate()
        template = self.Template.browse(action['params']['template_id'])
        self.assertTrue(template.ai_generated)
        self.assertEqual(template.name, 'AI Card')
        self.assertEqual(template.primary_color, '#1E7B4B')
        self.assertEqual(template.orientation, 'landscape')
        self.assertEqual(template.layout, 'clean')
        types = template.element_ids.mapped('element_type')
        self.assertIn('heading', types)
        self.assertIn('barcode', types)
        self.assertIn('QR', template.element_ids.mapped('barcode_type'))
        self.render(template, self.partner)

    def test_smart_layout_documents(self):
        for model in ('sale.order', 'account.move', 'purchase.order', 'stock.picking'):
            if model not in self.env:
                continue
            layout = self.env['zrs.ai']._zrs_smart_layout(model, 'invoice with terms and signature')
            layout['model'] = model
            template = self.Template.zrs_create_from_dict(layout, name='AI %s' % model)
            types = template.element_ids.mapped('element_type')
            self.assertIn('table', types, model)
            self.assertIn('signature', types, model)
            record = self.env[model].search([], limit=1)
            if record:
                self.render(template, record)

    def test_api_engine_sanitizes(self):
        self.env['ir.config_parameter'].sudo().set_param('zivoit_report_studio.ai_api_key', 'sk-test')
        ai_layout = {
            'layout': 'clean', 'primary_color': '#123456', 'font_family': 'roboto',
            'elements': [
                {'type': 'heading', 'content': 'From AI {{name}} {{does_not_exist}}'},
                {'type': 'field', 'field_path': 'email'},
                {'type': 'field', 'field_path': '__class__'},
                {'type': 'table', 'field_path': 'child_ids', 'lines': [
                    {'field_path': 'name'}, {'field_path': 'bogus'}]},
                {'type': 'evil', 'content': 'x'},
                {'type': 'text', 'content': 'ok', 'text_color': 'javascript:alert(1)'},
            ],
        }
        reply = {'choices': [{'message': {'content': '```json\n%s\n```' % json.dumps(ai_layout)}}]}
        with patch('odoo.addons.zivoit_report_studio.models.zrs_ai.requests.post',
                   return_value=FakeResponse(reply)) as mocked:
            wizard = self.env['zrs.ai.wizard'].create({'model_id': self.partner_model.id, 'prompt': 'anything'})
            self.assertTrue(wizard.has_api_key)
            action = wizard.action_generate()
        payload = mocked.call_args.kwargs['json']
        self.assertEqual(payload['model'], 'gpt-4o-mini')
        self.assertIn('child_ids', payload['messages'][1]['content'])
        self.assertEqual(mocked.call_args.kwargs['headers']['Authorization'], 'Bearer sk-test')
        template = self.Template.browse(action['params']['template_id'])
        self.assertEqual(template.primary_color, '#123456')
        self.assertEqual(template.element_ids.mapped('element_type'), ['heading', 'field', 'table', 'text'])
        heading = template.element_ids[0]
        self.assertNotIn('does_not_exist', heading.content)
        table = template.element_ids.filtered(lambda e: e.element_type == 'table')
        self.assertEqual(table.line_ids.mapped('field_path'), ['name'])
        self.assertFalse(template.element_ids[-1].text_color)
        html = self.render(template, self.partner)
        self.assertIn('From AI Zivo Test Customer', html)

    def test_api_error_falls_back(self):
        self.env['ir.config_parameter'].sudo().set_param('zivoit_report_studio.ai_api_key', 'sk-test')
        with patch('odoo.addons.zivoit_report_studio.models.zrs_ai.requests.post',
                   return_value=FakeResponse({'error': 'quota'}, status=429)):
            layout = self.env['zrs.ai'].zrs_generate('res.partner', 'blue card')
        self.assertEqual(layout['_engine'], 'smart')
        self.env['ir.config_parameter'].sudo().set_param('zivoit_report_studio.ai_no_fallback', 'True')
        with patch('odoo.addons.zivoit_report_studio.models.zrs_ai.requests.post',
                   return_value=FakeResponse({'error': 'quota'}, status=429)):
            with self.assertRaises(UserError):
                self.env['zrs.ai'].zrs_generate('res.partner', 'blue card')

    def test_image_requires_key(self):
        png = base64.b64encode(base64.b64decode(
            'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=='))
        wizard = self.env['zrs.ai.wizard'].create({'model_id': self.partner_model.id, 'reference_file': png})
        with self.assertRaises(UserError):
            wizard.action_generate()
        self.env['ir.config_parameter'].sudo().set_param('zivoit_report_studio.ai_api_key', 'sk-test')
        reply = {'choices': [{'message': {'content': json.dumps({'elements': [
            {'type': 'heading', 'content': 'Scanned {{name}}'}]})}}]}
        with patch('odoo.addons.zivoit_report_studio.models.zrs_ai.requests.post',
                   return_value=FakeResponse(reply)) as mocked:
            wizard.action_generate()
        content = mocked.call_args.kwargs['json']['messages'][1]['content']
        self.assertEqual(content[1]['type'], 'image_url')
        self.assertTrue(content[1]['image_url']['url'].startswith('data:image/png;base64,'))

    def test_ai_on_existing_template_append_and_version(self):
        template = self.make_partner_template()
        count = len(template.element_ids)
        wizard = self.env['zrs.ai.wizard'].create({'template_id': template.id, 'mode': 'append',
                                                   'prompt': 'add a qr code'})
        wizard.action_generate()
        self.assertGreater(len(template.element_ids), count)
        self.assertEqual(template.version_ids[:1].name, 'Before AI generation')


@tagged('post_install', '-at_install', 'zrs')
class TestGalleryVersionsJson(ZrsCommon):

    def test_all_gallery_layouts(self):
        gallery = self.env['zrs.gallery'].search([])
        self.assertGreaterEqual(len(gallery), 30)
        available = self.env['zrs.gallery'].search([('is_available', '=', True)])
        self.assertTrue(available)
        for item in available:
            action = item.action_use()
            template = self.Template.browse(action['params']['template_id'])
            self.assertEqual(template.gallery_id, item)
            self.assertEqual(template.report_kind, item.report_kind, item.name)
            self.assertFalse(template.message_ids.filtered(lambda m: 'skipped' in (m.body or '')),
                             '%s dropped elements' % item.name)
            self.assertEqual(len(template.element_ids), len(item.get_layout()['elements']), item.name)
            record = self.env[item.model_name].search([], limit=2)
            if not record:
                continue
            if item.report_kind == 'excel':
                self.assertTrue(template.render_xlsx(record), item.name)
            else:
                self.assertTrue(self.render(template, record[:1]), item.name)
        self.assertEqual(available[:1].template_count, 1)

    def test_gallery_unavailable_model(self):
        item = self.env['zrs.gallery'].create({
            'name': 'Ghost', 'category': 'sales', 'model_name': 'zz.not.installed',
            'layout_json': '{"elements": []}'})
        self.assertFalse(item.is_available)
        self.assertNotIn(item, self.env['zrs.gallery'].search([('is_available', '=', True)]))
        with self.assertRaises(UserError):
            item.action_use()

    def test_versions_restore(self):
        template = self.make_partner_template()
        version = template._zrs_create_version('v1')
        template.element_ids.unlink()
        self.assertFalse(template.element_ids)
        version.action_restore()
        self.assertEqual(len(template.element_ids), 8)
        self.assertEqual(template.version_count, 2)
        self.assertEqual(version.element_count, 8)
        self.assertIn('Customer Zivo Test Customer', self.render(template, self.partner))

    def test_json_roundtrip_and_import_wizard(self):
        template = self.make_partner_template(primary_color='#0F766E', orientation='landscape')
        data = template.export_json_dict()
        self.assertEqual(data['model'], 'res.partner')
        wizard = self.env['zrs.import.wizard'].create({
            'json_file': base64.b64encode(json.dumps(data).encode()), 'name': 'Imported'})
        action = wizard.action_import()
        imported = self.Template.browse(action['res_id'])
        self.assertEqual(imported.name, 'Imported')
        self.assertEqual(imported.primary_color, '#0F766E')
        self.assertEqual(imported.orientation, 'landscape')
        self.assertEqual(len(imported.element_ids), len(template.element_ids))
        self.assertEqual(self.render(imported, self.partner).count('Child One'),
                         self.render(template, self.partner).count('Child One'))
        bad = self.env['zrs.import.wizard'].create({'json_file': base64.b64encode(b'not json')})
        with self.assertRaises(UserError):
            bad.action_import()

    def test_import_skips_unknown_fields(self):
        data = {'model': 'res.partner', 'name': 'From other DB', 'elements': [
            {'type': 'field', 'field_path': 'x_custom_field_from_other_db'},
            {'type': 'field', 'field_path': 'email'}]}
        template = self.Template.zrs_create_from_dict(data)
        self.assertEqual(template.element_ids.mapped('field_path'), ['email'])
        self.assertTrue(template.message_ids.filtered(lambda m: 'skipped' in (m.body or '')))

    def test_designer_api(self):
        template = self.make_partner_template()
        data = template.designer_load()
        self.assertEqual(len(data['elements']), 8)
        self.assertIn('selections', data)
        self.assertTrue(data['is_designer'])
        table = [e for e in data['elements'] if e['type'] == 'table'][0]
        self.assertEqual(table['table_model'], 'res.partner')
        data['elements'].append({'type': 'text', 'content': 'Added in designer {{city}}', 'col_span': 6})
        data['elements'][0]['content'] = 'Changed {{name}}'
        data['layout'] = 'clean'
        data['sample_res_id'] = self.partner.id
        result = template.designer_save(data)
        self.assertEqual(len(result['template']['elements']), 9)
        self.assertEqual(template.layout, 'clean')
        self.assertEqual(template.sample_res_id, self.partner.id)
        html = self.render(template, self.partner)
        self.assertIn('Changed Zivo Test Customer', html)
        self.assertIn('Added in designer Hyderabad', html)
        samples = template.designer_sample_records('Zivo Test')
        self.assertIn(self.partner.id, [s['id'] for s in samples])
        self.assertEqual(template.designer_field_info('res.partner', 'child_ids')['relation'], 'res.partner')
        data['elements'].append({'type': 'table', 'field_path': 'name', 'lines': [{'field_path': 'name'}]})
        with self.assertRaises(UserError):
            template.designer_save(data)


@tagged('post_install', '-at_install', 'zrs')
class TestSchedule(ZrsCommon):

    def test_cron_sends_email(self):
        template = self.make_partner_template(
            schedule_active=True, schedule_interval='weekly', schedule_next_date=fields.Date.today(),
            schedule_domain="[('id', '=', %d)]" % self.partner.id, schedule_email_to='ceo@zivo-test.example',
            schedule_partner_ids=[(4, self.partner.id)])
        mails_before = self.env['mail.mail'].search_count([])
        self.Template._cron_send_scheduled_reports()
        mail = self.env['mail.mail'].search([], order='id desc', limit=1)
        self.assertEqual(self.env['mail.mail'].search_count([]), mails_before + 1)
        self.assertIn('ceo@zivo-test.example', mail.email_to)
        self.assertIn('customer@zivo-test.example', mail.email_to)
        self.assertEqual(len(mail.attachment_ids), 1)
        self.assertTrue(mail.attachment_ids.name.endswith('.pdf'))
        self.assertEqual(template.schedule_next_date, fields.Date.today() + relativedelta(weeks=1))
        self.assertTrue(template.schedule_last_sent)
        self.Template._cron_send_scheduled_reports()
        self.assertEqual(self.env['mail.mail'].search_count([]), mails_before + 1, 'not due yet')

    def test_excel_schedule_and_broken_template_isolated(self):
        excel = self.make_partner_template(
            report_kind='excel', schedule_active=True, schedule_interval='daily',
            schedule_next_date=fields.Date.today(), schedule_email_to='ca@zivo-test.example',
            schedule_domain="[('id', '=', %d)]" % self.partner.id)
        broken = self.make_partner_template(schedule_active=True, schedule_next_date=fields.Date.today(),
                                            schedule_email_to='x@zivo-test.example')
        original = type(self.Template)._zrs_send_scheduled

        def flaky(tpl):
            if tpl.id == broken.id:
                raise ValueError('boom')
            return original(tpl)

        with patch.object(type(self.Template), '_zrs_send_scheduled', flaky):
            self.Template._cron_send_scheduled_reports()
        self.assertEqual(excel.schedule_next_date, fields.Date.today() + relativedelta(days=1))
        self.assertEqual(broken.schedule_next_date, fields.Date.today())
        mail = self.env['mail.mail'].search([('email_to', 'ilike', 'ca@zivo-test.example')])
        self.assertTrue(mail.attachment_ids.name.endswith('.xlsx'))

