# -*- coding: utf-8 -*-
from datetime import timedelta

from odoo import api, fields, models
from odoo.exceptions import UserError


class KekaSyncWizard(models.TransientModel):
    _name = 'keka.sync.wizard'
    _description = 'Keka Import / Export'

    connection_id = fields.Many2one('keka.connection', required=True)
    do_departments = fields.Boolean(string='Departments', default=True)
    do_jobs = fields.Boolean(string='Job Titles', default=True)
    do_locations = fields.Boolean(string='Work Locations', default=True)
    do_employees = fields.Boolean(string='Employees', default=True)
    do_leave_types = fields.Boolean(string='Leave Types', default=True)
    do_leaves = fields.Boolean(string='Leave Requests', default=True)
    do_balances = fields.Boolean(string='Leave Balances', default=True)
    do_attendance = fields.Boolean(string='Attendance', default=True)
    date_from = fields.Date(string='From', default=lambda self: fields.Date.context_today(self) - timedelta(days=30))
    date_to = fields.Date(string='To', default=fields.Date.context_today)
    full_resync = fields.Boolean(
        string='Full Re-sync', help='Ignore the last modified markers and read every record again.')

    @api.constrains('date_from', 'date_to')
    def _check_dates(self):
        for wizard in self:
            if wizard.date_from and wizard.date_to and wizard.date_from > wizard.date_to:
                raise UserError(self.env._('The start date must be before the end date.'))

    def action_run(self):
        self.ensure_one()
        conn = self.connection_id
        if conn.state != 'connected':
            raise UserError(self.env._('Test the Keka connection first.'))
        mapping = {
            'department': self.do_departments, 'job': self.do_jobs, 'location': self.do_locations,
            'employee': self.do_employees, 'leave_type': self.do_leave_types, 'leave': self.do_leaves,
            'leave_balance': self.do_balances, 'attendance': self.do_attendance,
        }
        entities = {key for key, enabled in mapping.items() if enabled}
        if not entities:
            raise UserError(self.env._('Select at least one item to synchronise.'))
        logs = conn._run_sync(entities=entities, date_from=self.date_from, date_to=self.date_to,
                              full=self.full_resync)
        action = conn.action_view_logs()
        action['domain'] = [('id', 'in', logs.ids)]
        action['name'] = self.env._('Sync Results')
        return action
