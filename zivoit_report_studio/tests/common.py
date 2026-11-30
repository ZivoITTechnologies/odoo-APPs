# -*- coding: utf-8 -*-
import re
from html import unescape

from odoo.tests.common import TransactionCase, new_test_user


class ZrsCommon(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env = cls.env(context=dict(cls.env.context, tracking_disable=True))
        cls.Template = cls.env['zrs.template']
        cls.partner_model = cls.env['ir.model']._get('res.partner')
        cls.company = cls.env.company
        cls.partner = cls.env['res.partner'].create({
            'name': 'Zivo Test Customer',
            'street': '12 Cherlapally Road',
            'city': 'Hyderabad',
            'zip': '500051',
            'email': 'customer@zivo-test.example',
            'phone': '+91 98665 00000',
            'ref': 'CUST-001',
            'vat': 'IN123456789',
            'comment': '<p>Important customer</p>',
            'child_ids': [
                (0, 0, {'name': 'Child One', 'email': 'one@zivo-test.example', 'type': 'contact'}),
                (0, 0, {'name': 'Child Two', 'email': 'two@zivo-test.example', 'type': 'contact'}),
            ],
        })
        cls.designer = new_test_user(cls.env, login='zrs_designer', groups='base.group_user,zivoit_report_studio.group_zrs_designer')
        cls.plain_user = new_test_user(cls.env, login='zrs_plain', groups='base.group_user,base.group_partner_manager')

    @classmethod
    def make_partner_template(cls, **extra):
        vals = {
            'name': 'Partner Card',
            'model_id': cls.partner_model.id,
            'element_ids': [
                (0, 0, {'sequence': 1, 'element_type': 'heading', 'content': 'Customer {{name}}'}),
                (0, 0, {'sequence': 2, 'element_type': 'field', 'field_path': 'email', 'label': 'Mail'}),
                (0, 0, {'sequence': 3, 'element_type': 'fields_block', 'block_style': 'grid',
                        'line_ids': [(0, 0, {'field_path': 'phone'}), (0, 0, {'field_path': 'city', 'label': 'Town'})]}),
                (0, 0, {'sequence': 4, 'element_type': 'table', 'field_path': 'child_ids', 'show_row_number': True,
                        'line_ids': [(0, 0, {'field_path': 'name', 'label': 'Contact'}),
                                     (0, 0, {'field_path': 'email', 'label': 'Contact Email'})]}),
                (0, 0, {'sequence': 5, 'element_type': 'text', 'content': 'VIP ONLY {{ref}}',
                        'condition_domain': "[('ref', '=', 'CUST-001')]"}),
                (0, 0, {'sequence': 6, 'element_type': 'text', 'content': 'NEVER SHOWN',
                        'condition_domain': "[('ref', '=', 'NOPE')]"}),
                (0, 0, {'sequence': 7, 'element_type': 'barcode', 'field_path': 'ref', 'barcode_type': 'Code128',
                        'col_span': '6'}),
                (0, 0, {'sequence': 8, 'element_type': 'signature', 'content': 'Signed for {{name}}',
                        'col_span': '6'}),
            ],
        }
        vals.update(extra)
        return cls.Template.create(vals)

    def render(self, template, records):
        """Render to HTML and return the visible text (tags removed, spaces normalised)."""
        html = template.render_html(records.ids)
        html = html.decode() if isinstance(html, bytes) else str(html)
        self.last_html = html
        body = re.sub(r'<style.*?</style>|<script.*?</script>', ' ', html, flags=re.S)
        text = re.sub(r'<[^>]+>', ' ', body)
        return re.sub(r'\s+', ' ', unescape(text))
