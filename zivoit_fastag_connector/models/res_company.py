from odoo import fields, models


class ResCompany(models.Model):
    _inherit = 'res.company'

    fastag_duplicate_minutes = fields.Integer(default=15)
    fastag_tolerance = fields.Float(default=2.0)
    fastag_max_speed = fields.Integer(default=120)
    fastag_flag_off_trip = fields.Boolean()
    fastag_dispute_days = fields.Integer(default=30)
    fastag_reminder_days = fields.Integer(default=7)

    _fastag_positive = models.Constraint(
        'CHECK(fastag_duplicate_minutes >= 0 AND fastag_tolerance >= 0 AND fastag_max_speed >= 0 '
        'AND fastag_dispute_days >= 0 AND fastag_reminder_days >= 0)',
        'The FASTag settings cannot be negative.')


class ResConfigSettings(models.TransientModel):
    _inherit = 'res.config.settings'

    fastag_duplicate_minutes = fields.Integer(related='company_id.fastag_duplicate_minutes', readonly=False)
    fastag_tolerance = fields.Float(related='company_id.fastag_tolerance', readonly=False)
    fastag_max_speed = fields.Integer(related='company_id.fastag_max_speed', readonly=False)
    fastag_flag_off_trip = fields.Boolean(related='company_id.fastag_flag_off_trip', readonly=False)
    fastag_dispute_days = fields.Integer(related='company_id.fastag_dispute_days', readonly=False)
    fastag_reminder_days = fields.Integer(related='company_id.fastag_reminder_days', readonly=False)
