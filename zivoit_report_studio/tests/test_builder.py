# -*- coding: utf-8 -*-
import base64

from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import tagged

from .common import ZrsCommon
from ..models import zrs_tools as T

PNG_1PX = base64.b64encode(base64.b64decode(
    'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=='))


@tagged('post_install', '-at_install', 'zrs')
class TestSafety(ZrsCommon):

    def test_path_resolution(self):
        field, owner, chain = T.resolve_path(self.env, 'res.partner', 'country_id.name')
        self.assertEqual(field.name, 'name')
        self.assertEqual(owner, 'res.country')
        self.assertEqual(len(chain), 2)

    def test_path_injection_rejected(self):
        for bad in ['name.__class__', "name)+(1", 'name;import os', '__import__', 'user_ids.password',
                    'name.upper', 'child_ids.name', 'nonexistent', '', 'name..city', 'name.city']:
            with self.assertRaises(ValidationError, msg=bad):
                T.resolve_path(self.env, 'res.partner', bad)

    def test_domain_parsing(self):
        self.assertEqual(T.parse_domain(self.env, 'res.partner', '[]'), '')
        self.assertEqual(T.parse_domain(self.env, 'res.partner', "[('name','=','x')]"), "[('name', '=', 'x')]")
        for bad in ["__import__('os').system('id')", "[('name', '=', x)]", "{'a': 1}",
                    "[('no_such_field', '=', 1)]", "[(1, 2)]"]:
            with self.assertRaises(ValidationError, msg=bad):
                T.parse_domain(self.env, 'res.partner', bad)

    def test_colors(self):
        self.assertEqual(T.check_color('#1F3B73', 'x'), '#1F3B73')
        with self.assertRaises(ValidationError):
            T.check_color('red; background:url(x)', 'x')
        with self.assertRaises(ValidationError):
            self.make_partner_template(primary_color='blue')

    def test_element_constraints(self):
        template = self.make_partner_template()
        Element = self.env['zrs.element']
        with self.assertRaises(ValidationError):
            Element.create({'template_id': template.id, 'element_type': 'table', 'field_path': 'name'})
        with self.assertRaises(ValidationError):
            Element.create({'template_id': template.id, 'element_type': 'field'})
        with self.assertRaises(ValidationError):
            Element.create({'template_id': template.id, 'element_type': 'text', 'content': 'x {{no_field}}'})
        with self.assertRaises(ValidationError):
            Element.create({'template_id': template.id, 'element_type': 'text', 'content': 'x',
                            'condition_domain': "[('x', '=', __import__('os'))]"})
        with self.assertRaises(ValidationError):
            Element.create({'template_id': template.id, 'element_type': 'text', 'text_color': 'url(evil)'})

    def test_user_text_is_escaped(self):
        template = self.make_partner_template()
        self.env['zrs.element'].create({
            'template_id': template.id, 'element_type': 'text',
            'content': '<t t-out="env.user.password"/> <script>alert(1)</script> ${1+1}',
        })
        arch = template.view_id.arch_db
        self.assertNotIn('<script>', arch)
        self.assertNotIn('<t t-out="env.user', arch)
        self.render(template, self.partner)
        self.assertIn('&lt;script&gt;alert(1)&lt;/script&gt;', self.last_html)
        self.assertIn('&lt;t t-out=', self.last_html)
        self.assertNotIn('<t t-out=', self.last_html)
        self.assertNotIn('<script>alert', self.last_html)

    def test_rich_text_qweb_directives_stripped(self):
        template = self.make_partner_template()
        self.env['zrs.element'].create({
            'template_id': template.id, 'element_type': 'html', 'content': 'Terms',
            'content_html': '<p t-out="env.user.login" onclick="x()">Pay in <b>30 days</b> &amp; &lt;script&gt;x&lt;/script&gt;</p>'
                            '<t t-call="web.layout"/>',
        })
        arch = template.view_id.arch_db
        self.assertNotIn('t-out="env', arch)
        self.assertNotIn('onclick', arch)
        self.assertNotIn('t-call="web.layout"', arch)
        html = self.render(template, self.partner)
        self.assertIn('30 days', html)
        self.assertIn('&lt;script&gt;x', self.last_html)
        self.assertNotIn('<script>x', self.last_html)
        self.assertIn('<b>30 days</b>', self.last_html)


@tagged('post_install', '-at_install', 'zrs')
class TestTemplateGeneration(ZrsCommon):

    def test_generated_objects(self):
        template = self.make_partner_template()
        self.assertTrue(template.view_id)
        self.assertEqual(template.view_id.type, 'qweb')
        self.assertEqual(template.view_id.key, 'zivoit_report_studio.zrs_report_%s' % template.id)
        action = template.report_action_id
        self.assertEqual(action.report_name, template.view_id.key)
        self.assertEqual(action.model, 'res.partner')
        self.assertFalse(action.binding_model_id, 'draft templates are not in the Print menu')
        self.assertEqual(template.element_count, 8)

    def test_publish_and_unpublish(self):
        template = self.make_partner_template()
        template.action_publish()
        self.assertEqual(template.state, 'published')
        self.assertEqual(template.report_action_id.binding_model_id, self.partner_model)
        self.assertEqual(template.version_count, 1)
        template.add_to_print_menu = False
        self.assertFalse(template.report_action_id.binding_model_id)
        template.add_to_print_menu = True
        template.action_unpublish()
        self.assertEqual(template.state, 'draft')
        self.assertFalse(template.report_action_id.binding_model_id)

    def test_publish_empty_refused(self):
        template = self.Template.create({'name': 'Empty', 'model_id': self.partner_model.id})
        with self.assertRaises(UserError):
            template.action_publish()

    def test_render_content(self):
        template = self.make_partner_template()
        html = self.render(template, self.partner)
        self.assertIn('Customer Zivo Test Customer', html)
        self.assertIn('customer@zivo-test.example', html)
        self.assertIn('Mail:', html)
        self.assertIn('Town', html)
        self.assertIn('Hyderabad', html)
        self.assertIn('Child One', html)
        self.assertIn('two@zivo-test.example', html)
        self.assertIn('Contact Email', html)
        self.assertIn('VIP ONLY CUST-001', html)
        self.assertNotIn('NEVER SHOWN', html)
        self.assertIn('Signed for Zivo Test Customer', html)
        self.assertIn('zrs-t%s' % template.id, self.last_html)

    def test_condition_switches(self):
        template = self.make_partner_template()
        other = self.env['res.partner'].create({'name': 'Other Partner', 'ref': 'NOPE'})
        html = self.render(template, other)
        self.assertNotIn('VIP ONLY', html)
        self.assertIn('NEVER SHOWN', html)

    def test_heading_colour(self):
        template = self.make_partner_template()
        template.element_ids[0].write({'text_color': '#FFFFFF', 'bg_color': '#0F766E'})
        self.render(template, self.partner)
        self.assertIn('class="zrs-heading" style="color: #FFFFFF"', self.last_html)
        self.assertIn('background-color: #0F766E', self.last_html)

    def test_multi_records(self):
        template = self.make_partner_template()
        other = self.env['res.partner'].create({'name': 'Second Partner'})
        html = self.render(template, self.partner | other)
        self.assertIn('Customer Zivo Test Customer', html)
        self.assertIn('Customer Second Partner', html)

    def test_line_filter_and_row_numbers(self):
        template = self.make_partner_template()
        table = template.element_ids.filtered(lambda e: e.element_type == 'table')
        table.line_domain = "[('name', '=', 'Child Two')]"
        html = self.render(template, self.partner)
        self.assertIn('Child Two', html)
        self.assertNotIn('Child One', html)
        self.assertIn('zrs_line_%s_index' % table.id, template.view_id.arch_db)

    def test_table_sum(self):
        template = self.Template.create({
            'name': 'Users', 'model_id': self.env['ir.model']._get('res.company').id,
            'element_ids': [(0, 0, {'element_type': 'table', 'field_path': 'user_ids', 'line_ids': [
                (0, 0, {'field_path': 'name'}), (0, 0, {'field_path': 'id', 'sum_total': True})]})],
        })
        html = self.render(template, self.company)
        expected = sum(self.company.user_ids.ids)
        self.assertIn(str(expected), html.replace(',', ''))
        self.assertIn('zrs-table-total', self.last_html)

    def test_layouts(self):
        template = self.make_partner_template()
        for layout in ('external', 'clean', 'internal'):
            template.layout = layout
            html = self.render(template, self.partner)
            self.assertIn('Customer Zivo Test Customer', html)
            self.assertIn('class="article', self.last_html)

    def test_landscape_paperformat(self):
        template = self.make_partner_template()
        self.assertFalse(template.own_paperformat_id)
        template.orientation = 'landscape'
        paper = template.own_paperformat_id
        self.assertTrue(paper)
        self.assertEqual(paper.orientation, 'Landscape')
        self.assertEqual(template.report_action_id.paperformat_id, paper)
        template.orientation = 'portrait'
        self.assertFalse(template.own_paperformat_id)
        self.assertFalse(paper.exists())

    def test_labels(self):
        template = self.Template.create({
            'name': 'Labels', 'model_id': self.partner_model.id, 'report_kind': 'label', 'layout': 'clean',
            'label_cols': 2, 'label_copies': 3, 'label_show_border': True,
            'element_ids': [(0, 0, {'element_type': 'text', 'content': 'LBL {{name}}'}),
                            (0, 0, {'element_type': 'barcode', 'field_path': 'ref', 'barcode_type': 'QR'})],
        })
        html = self.render(template, self.partner)
        self.assertEqual(html.count('LBL Zivo Test Customer'), 3)
        self.assertEqual(self.last_html.count('class="zrs-label"'), 3)
        self.assertIn('zrs-label-sheet', self.last_html)
        self.assertEqual(self.last_html.count('class="article'), 1)
        self.assertEqual(template.own_paperformat_id.format, 'A4')
        template.label_layout = 'roll'
        self.assertEqual(template.own_paperformat_id.format, 'custom')
        self.assertEqual(template.own_paperformat_id.page_width, 64)
        self.render(template, self.partner)
        self.assertEqual(self.last_html.count('page-break-after: always'), 3)

    def test_label_rows_helper(self):
        template = self.make_partner_template()
        ctx = self.env['ir.actions.report']._get_rendering_context(template.report_action_id, self.partner.ids, {})
        rows = ctx['zrs_label_rows'](list(range(5)), 2, 2)
        self.assertEqual(len(rows), 5)
        self.assertEqual(rows[0], [0, 0])
        self.assertEqual(ctx['zrs_barcode']('Code128', ''), '')
        self.assertEqual(ctx['zrs_barcode']('NoSuchSymbology', '123'), '')
        self.assertTrue(ctx['zrs_barcode']('QR', 'hello').startswith('data:image/png;base64,'))

    def test_images(self):
        template = self.make_partner_template()
        self.env['zrs.element'].create({'template_id': template.id, 'element_type': 'image', 'image': PNG_1PX})
        self.env['zrs.element'].create({'template_id': template.id, 'element_type': 'image',
                                        'field_path': 'company_id.logo'})
        arch = template.view_id.arch_db
        self.assertIn('data:image/png;base64,', arch)
        self.assertIn('image_data_uri(o.company_id.logo)', arch)
        self.render(template, self.partner)

    def test_address_and_field_types(self):
        sale_like = self.Template.create({
            'name': 'Users', 'model_id': self.env['ir.model']._get('res.users').id,
            'element_ids': [
                (0, 0, {'element_type': 'address', 'field_path': 'partner_id', 'content': 'Bill To',
                        'addr_show_vat': True}),
                (0, 0, {'element_type': 'field', 'field_path': 'active'}),
                (0, 0, {'element_type': 'field', 'field_path': 'company_ids'}),
                (0, 0, {'element_type': 'field', 'field_path': 'partner_id.country_id.name'}),
            ],
        })
        self.designer.partner_id.country_id = self.env.ref('base.in')
        html = self.render(sale_like, self.designer)
        self.assertIn('Bill To', html)
        self.assertIn('Active: Yes', html)
        self.assertIn(self.env.company.name, html)
        self.assertIn('India', html)

    def test_filename_pattern(self):
        template = self.make_partner_template(filename_pattern='Card - {{name}} ({{ref}})')
        expr = template.report_action_id.print_report_name
        self.assertIn('object.name', expr)
        from odoo.tools.safe_eval import safe_eval
        self.assertEqual(safe_eval(expr, {'object': self.partner}), 'Card - Zivo Test Customer (CUST-001)')
        with self.assertRaises(ValidationError):
            template.filename_pattern = '{{password}}'

    def test_copy_and_unlink(self):
        template = self.make_partner_template(orientation='landscape')
        copy = template.copy()
        self.assertEqual(len(copy.element_ids), len(template.element_ids))
        self.assertNotEqual(copy.view_id, template.view_id)
        self.assertIn('(copy)', copy.name)
        view, action, paper = template.view_id, template.report_action_id, template.own_paperformat_id
        template.unlink()
        self.assertFalse(view.exists())
        self.assertFalse(action.exists())
        self.assertFalse(paper.exists())

    def test_pdf_action(self):
        template = self.make_partner_template()
        template.sample_res_id = self.partner.id
        action = template.action_print_sample()
        self.assertEqual(action['type'], 'ir.actions.report')
        self.assertEqual(action['report_name'], template.report_action_id.report_name)
        content, fmt = self.env['ir.actions.report']._render_qweb_pdf(template.report_action_id, self.partner.ids)
        self.assertTrue(content)
        self.assertEqual(template.sample_record_name, self.partner.display_name)
        preview = template.action_preview()
        self.assertIn('/zivoit_report_studio/preview/%s' % template.id, preview['url'])


@tagged('post_install', '-at_install', 'zrs')
class TestAccess(ZrsCommon):

    def test_plain_user_can_print_but_not_design(self):
        template = self.make_partner_template()
        template.action_publish()
        tpl_as_user = template.with_user(self.plain_user)
        html = tpl_as_user.render_html(self.partner.ids)
        self.assertIn(b'Zivo Test Customer', html)
        with self.assertRaises(AccessError):
            tpl_as_user.write({'name': 'hacked'})
        with self.assertRaises(AccessError):
            tpl_as_user.designer_save({'elements': []})
        with self.assertRaises(AccessError):
            tpl_as_user.action_publish()

    def test_designer_can_design_not_delete(self):
        template = self.make_partner_template()
        tpl = template.with_user(self.designer)
        tpl.designer_save(dict(template.export_json_dict(), name='Renamed by designer'))
        self.assertEqual(template.name, 'Renamed by designer')
        tpl.action_publish()
        self.assertEqual(template.state, 'published')
        with self.assertRaises(AccessError):
            tpl.unlink()

    def test_sample_record_not_readable_falls_back(self):
        other_company = self.env['res.company'].create({'name': 'Hidden Co'})
        hidden = self.env['res.partner'].create({'name': 'Hidden Partner', 'company_id': other_company.id})
        template = self.make_partner_template(sample_res_id=hidden.id)
        record = template.with_user(self.designer)._zrs_sample_record()
        self.assertTrue(record)
        self.assertNotEqual(record, hidden)
        data = template.with_user(self.designer).designer_load()
        self.assertNotEqual(data['sample_res_id'], hidden.id)

    def test_company_rule(self):
        other_company = self.env['res.company'].create({'name': 'Other Co'})
        template = self.make_partner_template(company_id=other_company.id)
        visible = self.Template.with_user(self.designer).search([('id', '=', template.id)])
        self.assertFalse(visible)
