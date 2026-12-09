# -*- coding: utf-8 -*-
from odoo import models

from .res_partner import _positive


class ProductProduct(models.Model):
    _name = 'product.product'
    _inherit = ['product.product', 'myob.exportable.mixin']


class ProductTemplate(models.Model):
    _name = 'product.template'
    _inherit = ['product.template', 'myob.exportable.mixin']

    def _myob_mapping_model(self):
        return 'product.product'

    def _myob_mapping_ids(self):
        return self.with_context(active_test=False).product_variant_ids.ids

    def _myob_record_id(self):
        return self.with_context(active_test=False).product_variant_ids[:1].id

    def _search_myob_synced(self, operator, value):
        ids = self.env['myob.mapping'].sudo().search([('res_model', '=', 'product.product')]).mapped('res_id')
        return [('product_variant_ids', 'in' if _positive(operator, value) else 'not in', ids)]

    def _myob_records_to_send(self):
        return self.product_variant_ids
