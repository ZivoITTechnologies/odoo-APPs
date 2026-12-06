# -*- coding: utf-8 -*-
# Part of Zivo IT Technologies. See LICENSE file for full copyright and licensing details.
from datetime import timedelta

from odoo import _, api, fields, models
from odoo.exceptions import UserError

EXPORT_TRIGGERS = {'unit_amount', 'date', 'task_id', 'employee_id', 'project_id'}


class AccountAnalyticLine(models.Model):
    _inherit = 'account.analytic.line'

    clarity_origin = fields.Selection([('odoo', 'Odoo'), ('clarity', 'Clarity')], default='odoo',
                                      copy=False, readonly=True, string='Entered In')
    clarity_export_state = fields.Selection([('pending', 'To Export'), ('exported', 'Exported'),
                                             ('imported', 'Imported from Clarity'), ('error', 'Error'),
                                             ('na', 'Not Applicable')], string='Clarity',
                                            default='pending', copy=False, index=True)
    clarity_timesheet_id = fields.Char('Clarity Timesheet', copy=False, readonly=True)
    clarity_entry_id = fields.Char('Clarity Time Entry', copy=False, readonly=True)
    clarity_entry_key = fields.Char(copy=False, readonly=True, index=True)
    clarity_exported_on = fields.Datetime(copy=False, readonly=True)
    clarity_error = fields.Char(copy=False, readonly=True)

    def write(self, vals):
        if not self.env.context.get('clarity_sync') and EXPORT_TRIGGERS & set(vals):
            me = self.sudo()
            if me.filtered(lambda l: l.clarity_origin == 'clarity'):
                raise UserError(_('Timesheets imported from Clarity must be changed in Clarity.'))
            exported = me.filtered(lambda l: l.clarity_export_state in ('exported', 'error'))
            siblings = exported._clarity_siblings()  # old task/week must be recomputed too
            res = super().write(vals)
            (exported | siblings).with_context(clarity_sync=True).write({'clarity_export_state': 'pending'})
            return res
        return super().write(vals)

    def unlink(self):
        if not self.env.context.get('clarity_sync'):
            siblings = self.sudo().filtered(lambda l: l.clarity_export_state == 'exported')._clarity_siblings() - self
            siblings.with_context(clarity_sync=True).write({'clarity_export_state': 'pending'})
        return super().unlink()

    def _clarity_siblings(self):
        """Odoo lines that share a Clarity time entry with ``self`` (same employee, task, ±1 week)."""
        result = self.browse()
        for line in self.filtered(lambda l: l.task_id and l.employee_id and l.clarity_origin == 'odoo'):
            result |= self.search([('employee_id', '=', line.employee_id.id), ('task_id', '=', line.task_id.id),
                                   ('clarity_origin', '=', 'odoo'),
                                   ('date', '>=', line.date - timedelta(days=7)),
                                   ('date', '<=', line.date + timedelta(days=7))])
        return result

    def action_clarity_export(self):
        lines = self.filtered(lambda l: l.clarity_origin == 'odoo' and l.project_id.clarity_instance_id)
        lines.with_context(clarity_sync=True).write({'clarity_export_state': 'pending'})
        for inst in lines.mapped('project_id.clarity_instance_id'):
            inst.with_context(clarity_uid=self.env.uid)._run_sync(steps=['export_timesheets'])
        return {'type': 'ir.actions.client', 'tag': 'display_notification',
                'params': {'title': _('Clarity'), 'type': 'success',
                           'message': _('%s timesheet line(s) sent to Clarity. See the sync log for details.',
                                        len(lines)),
                           'next': {'type': 'ir.actions.client', 'tag': 'soft_reload'}}}
