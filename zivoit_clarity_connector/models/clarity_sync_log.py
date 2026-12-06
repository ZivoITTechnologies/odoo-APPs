# -*- coding: utf-8 -*-
# Part of Zivo IT Technologies. See LICENSE file for full copyright and licensing details.
from datetime import timedelta

from odoo import api, fields, models

OPERATIONS = [
    ('resources', 'Import Resources'),
    ('projects', 'Import Projects'),
    ('tasks', 'Import Tasks / WBS'),
    ('export_projects', 'Push Projects'),
    ('export_tasks', 'Push Tasks'),
    ('export_timesheets', 'Export Timesheets'),
    ('import_timesheets', 'Import Timesheets'),
    ('webhook', 'Webhook'),
]


class ClaritySyncLog(models.Model):
    _name = 'clarity.sync.log'
    _description = 'Clarity Synchronisation Log'
    _order = 'id desc'
    _rec_name = 'operation'

    instance_id = fields.Many2one('clarity.instance', required=True, ondelete='cascade', index=True)
    company_id = fields.Many2one(related='instance_id.company_id', store=True)
    operation = fields.Selection(OPERATIONS, required=True)
    state = fields.Selection([('success', 'Success'), ('warning', 'Partial'), ('failed', 'Failed')],
                             required=True, default='success')
    created = fields.Integer()
    updated = fields.Integer()
    skipped = fields.Integer()
    failed = fields.Integer()
    api_calls = fields.Integer('API Calls')
    duration = fields.Float('Duration (s)', digits=(16, 2))
    message = fields.Text()
    user_id = fields.Many2one('res.users', default=lambda s: s.env.user)

    @api.autovacuum
    def _gc_old_logs(self):
        limit = fields.Datetime.now() - timedelta(days=90)
        self.sudo().search([('create_date', '<', limit)]).unlink()
