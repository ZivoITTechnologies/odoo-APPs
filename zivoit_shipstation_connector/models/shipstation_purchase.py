from datetime import timedelta

from odoo import api, fields, models


class ShipStationPurchase(models.Model):
    """Journal of paid operations.

    Written outside of the business transaction, before and after the call: if Odoo rolls
    back after ShipStation charged the label, the next attempt reuses it instead of paying twice.
    """
    _name = 'zivoit.shipstation.purchase'
    _description = 'ShipStation Purchase Journal'
    _order = 'id desc'

    # Integers on purpose: a foreign key would wait for the row locked by the business transaction.
    account_ref = fields.Integer(index=True)
    picking_ref = fields.Integer(index=True)
    package_index = fields.Integer()
    reference = fields.Char(help="Shipment, order or reference sent to ShipStation: used to find the label back.")
    state = fields.Selection([
        ('pending', 'Pending'), ('bought', 'Bought'), ('failed', 'Failed')], default='pending')
    result = fields.Json()
    error = fields.Char()

    @api.autovacuum
    def _gc_purchases(self):
        limit = fields.Datetime.now() - timedelta(days=90)
        self.sudo().search([('create_date', '<', limit)], limit=20000).unlink()
