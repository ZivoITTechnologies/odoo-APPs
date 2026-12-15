# -*- coding: utf-8 -*-
from odoo import _, fields, models


class DeelSyncWizard(models.TransientModel):
    _name = 'deel.sync.wizard'
    _description = 'Deel Manual Synchronisation'

    backend_id = fields.Many2one('deel.backend', required=True,
                                 default=lambda s: s.env['deel.backend'].search([], limit=1))
    departments = fields.Boolean(default=True)
    legal_entities = fields.Boolean(default=True)
    people = fields.Boolean(default=True)
    contracts = fields.Boolean(default=True)
    invoices = fields.Boolean(string='Worker Invoices', default=True)
    deel_fee_invoices = fields.Boolean(default=True)
    timesheets = fields.Boolean(string='Pull Timesheets', default=True)
    push_timesheets = fields.Boolean(string='Push Odoo Timesheets', default=False)
    time_off = fields.Boolean(default=True)
    invoices_since = fields.Date(string='Invoices Issued From')

    def action_run(self):
        self.ensure_one()
        steps = [step for step in ('departments', 'legal_entities', 'people', 'contracts', 'invoices',
                                   'deel_fee_invoices', 'timesheets', 'push_timesheets', 'time_off')
                 if self[step]]
        backend = self.backend_id.sudo().with_company(self.backend_id.company_id)
        if self.invoices_since:
            backend.invoices_since = self.invoices_since
        logs = backend._run_full_sync(trigger='manual', steps=steps)
        return {
            'type': 'ir.actions.act_window', 'name': _('Sync Results'), 'res_model': 'deel.sync.log',
            'view_mode': 'list,form', 'domain': [('id', 'in', logs.ids)],
        }
