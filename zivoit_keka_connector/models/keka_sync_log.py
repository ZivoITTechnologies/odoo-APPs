# -*- coding: utf-8 -*-
from datetime import timedelta

from odoo import api, fields, models
from odoo.tools import format_datetime

from .keka_connection import ENTITY_SELECTION


class KekaSyncLog(models.Model):
    _name = 'keka.sync.log'
    _description = 'Keka Sync Log'
    _order = 'started_at desc, id desc'
    _rec_name = 'display_label'

    connection_id = fields.Many2one('keka.connection', required=True, ondelete='cascade', index=True)
    company_id = fields.Many2one(related='connection_id.company_id', store=True)
    entity = fields.Selection(ENTITY_SELECTION, required=True)
    direction = fields.Selection([('import', 'Keka to Odoo'), ('export', 'Odoo to Keka')], required=True)
    state = fields.Selection([
        ('running', 'Running'),
        ('success', 'Success'),
        ('partial', 'Partial'),
        ('failed', 'Failed'),
        ('skipped', 'Skipped'),
    ], default='running', required=True, index=True)
    started_at = fields.Datetime(default=fields.Datetime.now, required=True)
    ended_at = fields.Datetime()
    duration = fields.Float(string='Duration (s)')
    total_count = fields.Integer(string='Processed')
    created_count = fields.Integer(string='Created')
    updated_count = fields.Integer(string='Updated')
    skipped_count = fields.Integer(string='Unchanged / Skipped')
    failed_count = fields.Integer(string='Failed')
    message = fields.Text()
    line_ids = fields.One2many('keka.sync.log.line', 'log_id', string='Details')
    display_label = fields.Char(compute='_compute_display_label')

    @api.depends('entity', 'direction', 'started_at')
    def _compute_display_label(self):
        entities = dict(ENTITY_SELECTION)
        for log in self:
            started = log.started_at and format_datetime(
                self.env, log.started_at, dt_format='yyyy-MM-dd HH:mm:ss') or ''
            log.display_label = '%s %s - %s' % (
                entities.get(log.entity, ''), 'import' if log.direction == 'import' else 'export',
                started)

    @api.autovacuum
    def _gc_old_logs(self):
        """Keep three months of sync history."""
        self.search([('started_at', '<', fields.Datetime.now() - timedelta(days=90))]).unlink()


class KekaSyncLogLine(models.Model):
    _name = 'keka.sync.log.line'
    _description = 'Keka Sync Log Detail'
    _order = 'id'

    log_id = fields.Many2one('keka.sync.log', required=True, ondelete='cascade', index=True)
    level = fields.Selection([('info', 'Info'), ('warning', 'Warning'), ('error', 'Error')],
                             default='info', required=True)
    keka_ref = fields.Char(string='Record')
    message = fields.Text()


class KekaLeaveBalance(models.Model):
    _name = 'keka.leave.balance'
    _description = 'Keka Leave Balance'
    _order = 'employee_id, keka_leave_type_name'

    keka_connection_id = fields.Many2one('keka.connection', required=True, ondelete='cascade', index=True)
    company_id = fields.Many2one(related='keka_connection_id.company_id', store=True)
    employee_id = fields.Many2one('hr.employee', required=True, ondelete='cascade', index=True)
    department_id = fields.Many2one(related='employee_id.department_id', store=True)
    leave_type_id = fields.Many2one('hr.leave.type', string='Odoo Leave Type', ondelete='set null')
    keka_leave_type_name = fields.Char(string='Leave Type')
    available = fields.Float(string='Available', digits=(16, 2), aggregator='sum')
    accrued = fields.Float(string='Accrued', digits=(16, 2), aggregator='sum')
    consumed = fields.Float(string='Consumed', digits=(16, 2), aggregator='sum')
    annual_quota = fields.Float(string='Annual Quota', digits=(16, 2), aggregator='sum')
    last_sync = fields.Datetime(string='Synced On')
