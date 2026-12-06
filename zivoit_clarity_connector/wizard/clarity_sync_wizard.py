# -*- coding: utf-8 -*-
# Part of Zivo IT Technologies. See LICENSE file for full copyright and licensing details.
from odoo import _, fields, models
from odoo.exceptions import UserError


class ClaritySyncWizard(models.TransientModel):
    _name = 'clarity.sync.wizard'
    _description = 'Run a Clarity synchronisation'

    instance_id = fields.Many2one('clarity.instance', required=True)
    do_resources = fields.Boolean('Resources ➜ Employees', default=True)
    do_projects = fields.Boolean('Projects', default=True)
    do_tasks = fields.Boolean('Tasks / WBS', default=True)
    do_export_projects = fields.Boolean('Push Odoo projects')
    do_export_tasks = fields.Boolean('Push Odoo tasks')
    do_export_timesheets = fields.Boolean('Export timesheets to Clarity', default=True)
    do_import_timesheets = fields.Boolean('Import Clarity timesheets')
    full_resync = fields.Boolean('Full re-synchronisation',
                                 help='Ignore the "last updated" watermark and re-read every record.')

    def action_run(self):
        self.ensure_one()
        steps = [s for s in ('resources', 'projects', 'tasks', 'export_projects', 'export_tasks',
                             'export_timesheets', 'import_timesheets') if self['do_%s' % s]]
        if not steps:
            raise UserError(_('Select at least one object to synchronise.'))
        logs = self.instance_id.with_context(clarity_uid=self.env.uid)._run_sync(steps=steps, full=self.full_resync)
        action = self.instance_id.action_view_logs()
        action['domain'] = [('id', 'in', logs.ids)]
        action['name'] = _('Synchronisation Result')
        return action
