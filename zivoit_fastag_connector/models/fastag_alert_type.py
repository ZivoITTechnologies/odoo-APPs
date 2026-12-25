from odoo import fields, models


class FastagAlertType(models.Model):
    _name = 'zivoit.fastag.alert.type'
    _description = 'Toll Alert Type'
    _order = 'sequence, id'

    name = fields.Char(required=True)
    code = fields.Char(required=True, readonly=True)
    color = fields.Integer()
    sequence = fields.Integer(default=10)
    description = fields.Char()

    _unique_code = models.Constraint('UNIQUE(code)', 'The alert code must be unique.')
