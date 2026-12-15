# -*- coding: utf-8 -*-
from odoo import api, fields, models


class DeelSyncLog(models.Model):
    _name = 'deel.sync.log'
    _description = 'Deel Synchronisation Log'
    _order = 'id desc'

    name = fields.Char(readonly=True, default='/', copy=False)
    backend_id = fields.Many2one('deel.backend', required=True, ondelete='cascade')
    company_id = fields.Many2one(related='backend_id.company_id', store=True)
    operation = fields.Selection([
        ('connection', 'Connection'),
        ('departments', 'Departments'),
        ('legal_entities', 'Legal Entities'),
        ('people', 'People'),
        ('contracts', 'Contracts'),
        ('invoices', 'Worker Invoices'),
        ('deel_fee_invoices', 'Deel Fee Invoices'),
        ('timesheets', 'Pull Timesheets'),
        ('push_timesheets', 'Push Timesheets'),
        ('time_off', 'Time Off'),
        ('webhook', 'Webhook'),
    ], required=True)
    trigger = fields.Selection([('manual', 'Manual'), ('cron', 'Scheduled'), ('webhook', 'Webhook')],
                               default='manual')
    state = fields.Selection([('success', 'Success'), ('warning', 'Warning'), ('failed', 'Failed')],
                             default='success', required=True)
    created_count = fields.Integer(string='Created')
    updated_count = fields.Integer(string='Updated')
    failed_count = fields.Integer(string='Failed')
    duration = fields.Float(string='Duration (s)', digits=(16, 2))
    message = fields.Text()

    @api.model_create_multi
    def create(self, vals_list):
        seq = self.env['ir.sequence'].sudo()
        for vals in vals_list:
            if vals.get('name', '/') == '/':
                vals['name'] = seq.next_by_code('deel.sync.log') or '/'
        return super().create(vals_list)

    @api.model
    def _gc_old_logs(self, days=90):
        limit = fields.Datetime.subtract(fields.Datetime.now(), days=days)
        self.search([('create_date', '<', limit)]).unlink()
