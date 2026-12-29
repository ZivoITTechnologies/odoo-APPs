from contextlib import contextmanager
from datetime import timedelta

import odoo
from odoo import api, fields, models

from ..api.client import redact


@contextmanager
def independent_env(env):
    """Environment on its own transaction: what is written here survives a rollback of the caller.

    Automated tests keep using the test transaction, so that they stay isolated.
    """
    if odoo.modules.module.current_test:
        yield env
        return
    with env.registry.cursor() as cr:
        yield env(cr=cr)


class ShipStationLog(models.Model):
    _name = 'zivoit.shipstation.log'
    _description = 'ShipStation API Log'
    _order = 'id desc'
    _rec_name = 'endpoint'

    account_id = fields.Many2one('zivoit.shipstation.account', ondelete='cascade', index=True, readonly=True)
    company_id = fields.Many2one(related='account_id.company_id', store=True)
    method = fields.Char(readonly=True)
    endpoint = fields.Char(readonly=True)
    status = fields.Integer('HTTP Status', readonly=True, aggregator=None)
    success = fields.Boolean(readonly=True)
    duration = fields.Float('Duration (s)', readonly=True, aggregator='avg')
    request = fields.Text(readonly=True)
    response = fields.Text(readonly=True)
    user_id = fields.Many2one('res.users', readonly=True)

    @api.model
    def _logger_for(self, account):
        """Callable given to the API client; it writes in its own transaction."""
        account_id, user_id, env = account.id, self.env.uid, self.env

        def log(values):
            record = {
                'account_id': account_id,
                'user_id': user_id,
                'method': values['method'],
                'endpoint': values['url'].split('://', 1)[-1].split('/', 1)[-1],
                'status': values['status'],
                'success': 200 <= values['status'] < 300,
                'duration': values.get('duration', 0.0),
                'request': redact(values.get('request')),
                'response': redact(values.get('response')),
            }
            with independent_env(env) as log_env:
                committed = log_env['zivoit.shipstation.account'].sudo().browse(account_id).exists()
                if committed:
                    log_env[self._name].sudo().create(record)
            if not committed:  # account created by the running transaction
                env[self._name].sudo().create(record)
        return log

    @api.autovacuum
    def _gc_logs(self):
        self.sudo().search([
            ('create_date', '<', fields.Datetime.now() - timedelta(days=30))], limit=20000).unlink()
