# -*- coding: utf-8 -*-
from odoo import fields, models


class ProductCategory(models.Model):
    _inherit = 'product.category'

    vertex_product_class = fields.Char(
        'Vertex Product Class',
        help="Default Vertex product class for products of this category.")


class ProductTemplate(models.Model):
    _inherit = 'product.template'

    vertex_product_class = fields.Char(
        'Vertex Product Class',
        help="Product class (taxability driver) as configured in Vertex O Series. "
             "Falls back to the product category, then to the connection default.")
    vertex_commodity_code = fields.Char(
        'Commodity Code',
        help="Optional commodity code (e.g. UNSPSC) sent to Vertex.")

    def _vertex_product_class(self, config=None):
        self.ensure_one()
        categ = self.categ_id
        while categ and not categ.vertex_product_class:
            categ = categ.parent_id
        return (self.vertex_product_class or (categ and categ.vertex_product_class)
                or (config and config.default_product_class) or False)
