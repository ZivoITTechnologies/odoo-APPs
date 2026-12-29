from odoo import api, fields, models


class StockPackageType(models.Model):
    _inherit = 'stock.package.type'

    package_carrier_type = fields.Selection(
        selection_add=[('zivoit_shipstation', 'ShipStation')], ondelete={'zivoit_shipstation': 'set default'})

    @api.depends('package_carrier_type')
    def _compute_length_uom_name(self):
        """ShipStation packages keep the length unit of the database: it is converted when sent."""
        ours = self.filtered(lambda t: t.package_carrier_type == 'zivoit_shipstation')
        super(StockPackageType, self - ours)._compute_length_uom_name()
        for package_type in ours:
            package_type.length_uom_name = self.env['product.template']._get_length_uom_name_from_ir_config_parameter()

    def _ss_dimensions(self):
        """(length, width, height) in inches, or None when incomplete."""
        if not self or not (self.packaging_length and self.width and self.height):
            return None
        inch = self.env.ref('uom.product_uom_inch')
        unit = self.env['product.template']._get_length_uom_id_from_ir_config_parameter()
        return tuple(
            max(0.1, round(unit._compute_quantity(value, inch, round=False), 2))
            for value in (self.packaging_length, self.width, self.height))
