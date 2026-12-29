import logging
from datetime import timedelta

import odoo
from odoo import _, api, fields, models
from odoo.exceptions import UserError

from ..api import ShipStationError, ShipStationRateLimit, ShipStationTimeout

_logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 5


class ShipStationJob(models.Model):
    _name = 'zivoit.shipstation.job'
    _description = 'ShipStation Background Job'
    _order = 'priority, id'

    name = fields.Char(compute='_compute_name')
    account_id = fields.Many2one('zivoit.shipstation.account', required=True, ondelete='cascade', index=True)
    company_id = fields.Many2one(related='account_id.company_id', store=True)
    kind = fields.Selection([
        ('label', 'Buy Label'),
        ('export', 'Export Delivery'),
        ('document', 'Download Document'),
        ('sync_shipments', 'Import Shipments'),
        ('import_orders', 'Import Orders'),
        ('track', 'Refresh Tracking'),
    ], required=True, readonly=True)
    res_model = fields.Char(readonly=True)
    res_id = fields.Many2oneReference(model_field='res_model', readonly=True, string='Record')
    record_name = fields.Char(readonly=True)
    state = fields.Selection([
        ('pending', 'Waiting'), ('done', 'Done'), ('failed', 'Failed')], default='pending', index=True, readonly=True)
    priority = fields.Integer(default=5, readonly=True)
    attempts = fields.Integer(readonly=True)
    next_try = fields.Datetime(default=fields.Datetime.now, readonly=True)
    done_at = fields.Datetime(readonly=True)
    error = fields.Text(readonly=True)

    _PRIORITY = {'label': 1, 'document': 2, 'export': 3, 'sync_shipments': 4, 'import_orders': 4, 'track': 5}

    @api.depends('kind', 'record_name')
    def _compute_name(self):
        kinds = dict(self._fields['kind']._description_selection(self.env))
        for job in self:
            job.name = ' - '.join(filter(None, [kinds.get(job.kind), job.record_name]))

    @api.model
    def _enqueue(self, account, kind, record=None):
        """Add a job unless the same one is already waiting, and wake up the worker."""
        domain = [('account_id', '=', account.id), ('kind', '=', kind), ('state', '=', 'pending')]
        domain += [('res_model', '=', record._name), ('res_id', '=', record.id)] if record else [('res_id', 'in', (0, False))]
        job = self.sudo().search(domain, limit=1)
        if not job:
            job = self.sudo().create({
                'account_id': account.id, 'kind': kind, 'priority': self._PRIORITY[kind],
                'res_model': record._name if record else False, 'res_id': record.id if record else False,
                'record_name': record.display_name if record else account.name,
            })
        self.env.ref('zivoit_shipstation_connector.cron_worker').sudo()._trigger()
        return job

    def action_retry(self):
        self.write({'state': 'pending', 'attempts': 0, 'error': False, 'next_try': fields.Datetime.now()})
        self.env.ref('zivoit_shipstation_connector.cron_worker').sudo()._trigger()

    def action_open_record(self):
        self.ensure_one()
        if not self.res_model or not self.res_id:
            return False
        return {'type': 'ir.actions.act_window', 'res_model': self.res_model, 'res_id': self.res_id, 'view_mode': 'form'}

    # -- Worker --------------------------------------------------------------

    @api.model
    def _cron_work(self, limit=60):
        """Process waiting jobs one by one; each one is committed separately."""
        paused = set()
        testing = odoo.modules.module.current_test
        for _index in range(limit):
            job = self.sudo().search([
                ('state', '=', 'pending'), ('next_try', '<=', fields.Datetime.now()),
                ('account_id', 'not in', list(paused)), ('account_id.state', '=', 'connected'),
            ], limit=1)
            if not job:
                return
            # Another worker may have it: skip instead of waiting.
            self.env.cr.execute(
                'SELECT id FROM zivoit_shipstation_job WHERE id = %s AND state = %s FOR UPDATE SKIP LOCKED',
                [job.id, 'pending'])
            if not self.env.cr.fetchone():
                return
            wait = job._run()
            if wait:
                paused.add(job.account_id.id)
            if not testing:
                self.env.cr.commit()
        self.env.ref('zivoit_shipstation_connector.cron_worker').sudo()._trigger()

    def _run(self):
        """Run one job. Returns True when the account must pause (rate limit)."""
        self.ensure_one()
        now = fields.Datetime.now()
        attempts = self.attempts + 1
        job = self.with_context(ss_background=True).with_company(self.company_id)
        try:
            with self.env.cr.savepoint():
                job._execute()
                self.env.flush_all()
        except ShipStationRateLimit as err:
            # Not the fault of the job: wait without consuming an attempt.
            self.write({'next_try': now + timedelta(seconds=err.retry_after), 'error': err.message})
            return True
        except (ShipStationError, UserError) as err:
            message = err.message if isinstance(err, ShipStationError) else str(err.args[0] if err.args else err)
            retry = isinstance(err, ShipStationError) and err.retryable and attempts < MAX_ATTEMPTS
            self._mark_error(message, attempts, now, retry)
            return isinstance(err, ShipStationTimeout)
        except Exception as err:  # noqa: BLE001 - one broken job must not stop the queue
            _logger.exception("ShipStation job %s failed", self.id)
            self._mark_error(repr(err), attempts, now, attempts < MAX_ATTEMPTS)
            return False
        self.write({'state': 'done', 'attempts': attempts, 'done_at': now, 'error': False})
        return False

    def _mark_error(self, message, attempts, now, retry):
        self.write({
            'attempts': attempts, 'error': message, 'state': 'pending' if retry else 'failed',
            'next_try': now + timedelta(minutes=2 ** attempts),
        })
        if not retry and self.res_model == 'stock.picking':
            picking = self.env['stock.picking'].sudo().browse(self.res_id).exists()
            if picking:
                picking.ss_error = message
                self.account_id._schedule_alert(picking, _("ShipStation could not process %s", picking.name), message)

    def _execute(self):
        self.ensure_one()
        record = self.env[self.res_model].browse(self.res_id).exists() if self.res_model else None
        if self.res_model and not record:
            return  # deleted meanwhile: nothing left to do
        account = self.account_id
        if self.kind == 'export':
            record._ss_export()
        elif self.kind == 'label':
            record.send_to_shipper()
        elif self.kind == 'document':
            record._finish_document()
            if not record.attachment_id:
                raise ShipStationError(_("The label document is not available yet."), retryable=True)
        elif self.kind == 'track':
            record._apply_tracking(account._client().track(record.external_id))
        elif self.kind == 'sync_shipments':
            account._sync_shipments()
        elif self.kind == 'import_orders':
            account.store_ids.filtered('import_orders')._import_orders()

    @api.autovacuum
    def _gc_jobs(self):
        limit = fields.Datetime.now() - timedelta(days=15)
        self.sudo().search([('state', '=', 'done'), ('done_at', '<', limit)], limit=20000).unlink()
