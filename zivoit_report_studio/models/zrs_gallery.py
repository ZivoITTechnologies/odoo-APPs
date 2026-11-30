# -*- coding: utf-8 -*-
import json

from odoo import _, api, fields, models
from odoo.exceptions import UserError


class ZrsGallery(models.Model):
    _name = 'zrs.gallery'
    _description = 'Report Studio Gallery Layout'
    _order = 'sequence, category, name'

    name = fields.Char(required=True, translate=True)
    sequence = fields.Integer(default=10)
    category = fields.Selection([
        ('sales', 'Sales'), ('invoicing', 'Invoicing'), ('purchase', 'Purchase'),
        ('inventory', 'Inventory'), ('contacts', 'Contacts'), ('products', 'Products & Labels'),
        ('excel', 'Excel Exports'),
    ], required=True)
    style = fields.Char(help='Visual style of the layout (Classic, Modern, Minimal...)')
    description = fields.Text(translate=True)
    model_name = fields.Char(required=True)
    report_kind = fields.Selection([('pdf', 'PDF Document'), ('excel', 'Excel Export'),
                                    ('label', 'Barcode / QR Labels')], required=True, default='pdf')
    layout_json = fields.Text(required=True)
    is_available = fields.Boolean(compute='_compute_is_available', search='_search_is_available')
    model_label = fields.Char(compute='_compute_is_available')
    template_count = fields.Integer(compute='_compute_template_count')
    color = fields.Char(compute='_compute_color')

    def _zrs_layout_usable(self):
        """True when the model is installed and every field used by the layout exists here
        (e.g. the customer statement needs Invoicing for the invoices of a contact)."""
        self.ensure_one()
        if self.model_name not in self.env:
            return False
        try:
            data = json.loads(self.layout_json or '{}')
        except ValueError:
            return False
        Element = self.env['zrs.element']
        for el_data in data.get('elements') or []:
            vals, warnings = Element._zrs_vals_from_dict(self.model_name, el_data)
            if vals is None or warnings:
                return False
        return True

    def _compute_is_available(self):
        for item in self:
            item.is_available = item._zrs_layout_usable()
            item.model_label = self.env['ir.model']._get(item.model_name).name \
                if item.model_name in self.env else item.model_name

    def _search_is_available(self, operator, value):
        if operator in ('in', 'not in'):
            positive = True in [bool(v) for v in value]
            if operator == 'not in':
                positive = not positive
        elif operator in ('=', '=='):
            positive = bool(value)
        elif operator in ('!=', '<>'):
            positive = not value
        else:
            return NotImplemented
        usable = self.sudo().search([]).filtered(lambda g: g._zrs_layout_usable()).ids
        return [('id', 'in' if positive else 'not in', usable)]

    def _compute_template_count(self):
        data = self.env['zrs.template']._read_group([('gallery_id', 'in', self.ids)], ['gallery_id'], ['__count'])
        counts = {gallery.id: count for gallery, count in data}
        for item in self:
            item.template_count = counts.get(item.id, 0)

    def _compute_color(self):
        for item in self:
            try:
                item.color = json.loads(item.layout_json or '{}').get('primary_color') or '#1F3B73'
            except ValueError:
                item.color = '#1F3B73'

    def get_layout(self):
        self.ensure_one()
        try:
            return json.loads(self.layout_json)
        except ValueError:
            raise UserError(_('Gallery layout "%s" is invalid.', self.name))

    def action_use(self):
        self.ensure_one()
        if not self.is_available:
            raise UserError(_('This layout needs an app that is not installed (model %s or one of its '
                              'fields is missing).', self.model_name))
        self.env['zrs.template']._zrs_check_designer()
        data = self.get_layout()
        data['model'] = self.model_name
        data['report_kind'] = self.report_kind
        template = self.env['zrs.template'].zrs_create_from_dict(
            data, name=self.name, extra_vals={'gallery_id': self.id, 'report_kind': self.report_kind})
        return template.action_open_designer()

    @api.model
    def action_open_gallery(self):
        return self.env['ir.actions.act_window']._for_xml_id('zivoit_report_studio.action_zrs_gallery')
