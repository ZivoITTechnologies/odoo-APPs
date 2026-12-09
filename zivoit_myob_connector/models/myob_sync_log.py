# -*- coding: utf-8 -*-
from datetime import timedelta

from odoo import api, fields, models

OPERATIONS = [
    ('auth', 'Authentication'),
    ('master', 'Accounts & Tax Codes'),
    ('import_customer', 'Import Customers'),
    ('import_supplier', 'Import Suppliers'),
    ('import_item', 'Import Items'),
    ('import_invoice', 'Import Invoices'),
    ('import_bill', 'Import Bills'),
    ('import_payment', 'Import Payments'),
    ('export_customer', 'Export Customers'),
    ('export_supplier', 'Export Suppliers'),
    ('export_item', 'Export Items'),
    ('export_invoice', 'Export Invoices'),
    ('export_bill', 'Export Bills'),
    ('export_payment', 'Export Payments'),
]


class MyobSyncLog(models.Model):
    _name = 'myob.sync.log'
    _description = 'MYOB Synchronisation Log'
    _order = 'id desc'

    name = fields.Char(required=True, default='MYOB Sync')
    backend_id = fields.Many2one('myob.backend', 'Connection', required=True, ondelete='cascade', index=True)
    company_id = fields.Many2one(related='backend_id.company_id', store=True)
    trigger = fields.Selection(
        [('manual', 'Manual'), ('cron', 'Scheduled'), ('record', 'Record Button')], default='manual')
    user_id = fields.Many2one('res.users', default=lambda self: self.env.user)
    date_start = fields.Datetime(default=fields.Datetime.now)
    date_end = fields.Datetime()
    duration = fields.Float('Duration (s)', compute='_compute_duration', store=True)
    state = fields.Selection(
        [('running', 'Running'), ('done', 'Success'), ('warning', 'Completed with Errors'),
         ('failed', 'Failed')], default='running', index=True)
    created_count = fields.Integer('Created')
    updated_count = fields.Integer('Updated')
    skipped_count = fields.Integer('Skipped')
    error_count = fields.Integer('Errors')
    api_calls = fields.Integer('API Calls')
    line_ids = fields.One2many('myob.sync.log.line', 'log_id')
    summary = fields.Text()

    @api.depends('date_start', 'date_end')
    def _compute_duration(self):
        for log in self:
            if log.date_start and log.date_end:
                log.duration = (log.date_end - log.date_start).total_seconds()
            else:
                log.duration = 0.0

    @api.model
    def _cron_cleanup(self):
        for backend in self.env['myob.backend'].search([]):
            limit = fields.Datetime.now() - timedelta(days=backend.log_retention_days or 30)
            self.search([('backend_id', '=', backend.id), ('date_start', '<', limit)]).unlink()


class MyobSyncLogLine(models.Model):
    _name = 'myob.sync.log.line'
    _description = 'MYOB Synchronisation Log Line'
    _order = 'id'

    log_id = fields.Many2one('myob.sync.log', required=True, ondelete='cascade', index=True)
    level = fields.Selection(
        [('info', 'Info'), ('warning', 'Warning'), ('error', 'Error')], default='info', index=True)
    operation = fields.Selection(OPERATIONS)
    action = fields.Selection(
        [('created', 'Created'), ('updated', 'Updated'), ('skipped', 'Skipped'), ('failed', 'Failed'),
         ('info', 'Info')], default='info')
    res_model = fields.Char('Odoo Model')
    res_id = fields.Integer('Odoo ID')
    record_name = fields.Char('Record')
    myob_uid = fields.Char('MYOB UID')
    message = fields.Text()
    payload = fields.Text('Request Payload')
    create_date = fields.Datetime('Time', readonly=True)
