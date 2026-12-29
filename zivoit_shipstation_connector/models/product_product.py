from odoo import fields, models


class ProductProduct(models.Model):
    _inherit = 'product.product'

    ss_product_ref = fields.Char('ShipStation Product ID', copy=False, readonly=True)
