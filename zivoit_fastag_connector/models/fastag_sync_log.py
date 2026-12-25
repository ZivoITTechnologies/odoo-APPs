from odoo import api, fields, models


class FastagSyncLog(models.Model):
    _name = 'zivoit.fastag.sync.log'
    _description = 'FASTag Sync Log'
    _order = 'id desc'

    account_id = fields.Many2one(
        'zivoit.fastag.account', string='FASTag Account', required=True, ondelete='cascade', index=True)
    company_id = fields.Many2one(related='account_id.company_id', store=True, index=True)
    source = fields.Selection([
        ('api', 'API sync'),
        ('webhook', 'Webhook'),
        ('file', 'Statement file'),
    ], required=True)
    date = fields.Datetime(default=fields.Datetime.now, required=True)
    state = fields.Selection([
        ('success', 'Success'),
        ('partial', 'Partly imported'),
        ('failed', 'Failed'),
    ], required=True, default='success')
    received = fields.Integer(string='Rows Received')
    created = fields.Integer(string='New')
    known = fields.Integer(string='Already Imported')
    skipped = fields.Integer(string='Not Settled', help='Failed, declined or pending rows of the provider.')
    errors = fields.Integer(string='Rows With Errors')
    message = fields.Char()
    details = fields.Text()
    transaction_ids = fields.One2many('zivoit.fastag.transaction', 'log_id', string='Transactions')

    @api.depends('account_id', 'date')
    def _compute_display_name(self):
        for log in self:
            day = fields.Datetime.context_timestamp(log, log.date)
            log.display_name = f'{log.account_id.name} - {day:%d %b %Y %H:%M}'

    def action_view_transactions(self):
        self.ensure_one()
        action = self.env['ir.actions.act_window']._for_xml_id('zivoit_fastag_connector.action_fastag_transaction')
        return {**action, 'domain': [('log_id', '=', self.id)], 'context': {}}

    @api.autovacuum
    def _gc_logs(self):
        limit = fields.Datetime.subtract(fields.Datetime.now(), days=180)
        self.search([('date', '<', limit)], limit=5000).unlink()
