from datetime import datetime, time

import pytz

from odoo import _, fields, models
from odoo.exceptions import UserError


class FastagSync(models.TransientModel):
    _name = 'zivoit.fastag.sync'
    _description = 'Sync FASTag Period'

    account_id = fields.Many2one(
        'zivoit.fastag.account', string='FASTag Account', required=True, domain="[('provider', '!=', 'file')]")
    date_from = fields.Date(
        required=True, default=lambda self: fields.Date.subtract(fields.Date.context_today(self), days=30))
    date_to = fields.Date(required=True, default=fields.Date.context_today)

    def action_sync(self):
        self.ensure_one()
        if self.date_from > self.date_to:
            raise UserError(_('The start date must be before the end date.'))
        self.account_id._check_api_setup()
        zone = pytz.timezone(self.account_id.tz)

        def utc(day, clock):
            return zone.localize(datetime.combine(day, clock)).astimezone(pytz.utc).replace(tzinfo=None)

        last_sync = self.account_id.last_sync
        log = self.account_id._sync(utc(self.date_from, time.min), utc(self.date_to, time(23, 59, 59)))
        # Reading an old period must not move the regular schedule backwards or skip days.
        if self.date_to < fields.Date.context_today(self) or last_sync and self.date_from > last_sync.date():
            self.account_id.sudo().last_sync = last_sync
        return {'type': 'ir.actions.act_window', 'name': _('Sync Log'), 'res_model': 'zivoit.fastag.sync.log',
                'view_mode': 'form', 'res_id': log.id}
