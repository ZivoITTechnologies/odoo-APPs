# -*- coding: utf-8 -*-
from odoo import _, api, fields, models


class VertexLog(models.Model):
    _name = 'vertex.log'
    _description = 'Vertex API Log'
    _order = 'id desc'
    _rec_name = 'display_ref'

    config_id = fields.Many2one('vertex.config', 'Connection', ondelete='cascade', index=True)
    company_id = fields.Many2one('res.company', index=True)
    operation = fields.Selection([
        ('auth', 'Authentication'),
        ('calculate', 'Tax Calculation'),
        ('address', 'Address Cleansing'),
        ('delete', 'Delete Transaction'),
    ], required=True)
    method = fields.Char()
    url = fields.Char('Endpoint')
    status_code = fields.Integer('HTTP Status')
    state = fields.Selection([('success', 'Success'), ('error', 'Error')], required=True)
    error_message = fields.Text()
    request_body = fields.Text('Request')
    response_body = fields.Text('Response')
    duration_ms = fields.Integer('Duration (ms)')
    res_model = fields.Char('Document Model')
    res_id = fields.Many2oneReference('Document ID', model_field='res_model')
    document_name = fields.Char(compute='_compute_document_name')
    simulated = fields.Boolean()
    display_ref = fields.Char(compute='_compute_display_ref')

    @api.depends('operation', 'create_date')
    def _compute_display_ref(self):
        labels = dict(self._fields['operation']._description_selection(self.env))
        for log in self:
            log.display_ref = '%s #%s' % (labels.get(log.operation, ''), log.id or '')

    @api.depends('res_model', 'res_id')
    def _compute_document_name(self):
        for log in self:
            name = False
            if log.res_model and log.res_id and log.res_model in self.env:
                record = self.env[log.res_model].sudo().browse(log.res_id).exists()
                name = record.display_name if record else False
            log.document_name = name

    def action_open_document(self):
        self.ensure_one()
        if not (self.res_model and self.res_id):
            return False
        return {
            'type': 'ir.actions.act_window',
            'name': _('Document'),
            'res_model': self.res_model,
            'res_id': self.res_id,
            'view_mode': 'form',
        }
