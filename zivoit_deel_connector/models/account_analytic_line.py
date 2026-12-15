# -*- coding: utf-8 -*-
from odoo import _, fields, models
from odoo.exceptions import UserError


class AccountAnalyticLine(models.Model):
    _inherit = 'account.analytic.line'

    deel_timesheet_id = fields.Char(string='Deel Timesheet ID', copy=False, readonly=True)
    deel_sync_state = fields.Selection([
        ('not_synced', 'Not Sent'), ('synced', 'Sent to Deel'), ('error', 'Error')],
        string='Deel Status', copy=False, default='not_synced')
    deel_sync_error = fields.Char(copy=False, readonly=True)

    def write(self, vals):
        # an already pushed line that changes hours must not be silently ignored
        if 'unit_amount' in vals and not self.env.context.get('deel_no_reset'):
            pushed = self.filtered(lambda l: l.deel_sync_state == 'synced')
            if pushed and any(l.unit_amount != vals['unit_amount'] for l in pushed):
                vals = dict(vals, deel_sync_error=_('Hours changed after the line was sent to Deel.'))
        return super().write(vals)

    def action_push_to_deel(self):
        backends = self.env['deel.backend'].sudo().search([('company_id', 'in', self.mapped('company_id').ids)])
        if not backends:
            raise UserError(_('No Deel connection configured for this company.'))
        total = {'created': 0, 'updated': 0, 'failed': 0, 'errors': []}
        for backend in backends:
            lines, _contracts = backend._get_lines_to_push()
            lines &= self.sudo()
            if not lines:
                continue
            backend.with_context(deel_lines=lines.ids)._push_timesheets(backend._get_client(), total)
        return {
            'type': 'ir.actions.client', 'tag': 'display_notification',
            'params': {'title': _('Deel'), 'type': 'warning' if total['failed'] else 'success',
                       'message': _('%(ok)s line(s) sent to Deel, %(ko)s failed.',
                                    ok=total['created'], ko=total['failed']),
                       'next': {'type': 'ir.actions.client', 'tag': 'soft_reload'}},
        }
