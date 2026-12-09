# -*- coding: utf-8 -*-
from odoo import _, fields, models

from ..models.xero_sync import SyncResult


class XeroSyncWizard(models.TransientModel):
    _name = 'xero.sync.wizard'
    _description = 'Manual Xero Synchronisation'

    instance_id = fields.Many2one('xero.instance', required=True,
                                  domain="[('state', '=', 'connected')]",
                                  default=lambda s: s.env['xero.instance'].search(
                                      [('state', '=', 'connected')], limit=1))
    mode = fields.Selection([('import', 'Import from Xero'), ('export', 'Export to Xero')],
                            default='import', required=True)
    full_sync = fields.Boolean('Full re-sync',
                               help='Ignore the last sync date and read every record again from Xero.')
    do_accounts = fields.Boolean('Chart of Accounts', default=True)
    do_taxes = fields.Boolean('Tax Rates', default=True)
    do_contacts = fields.Boolean('Contacts', default=True)
    do_items = fields.Boolean('Products / Items', default=True)
    do_invoices = fields.Boolean('Invoices & Bills', default=True)
    do_credit_notes = fields.Boolean('Credit Notes', default=True)
    do_payments = fields.Boolean('Payments', default=True)
    result = fields.Text(readonly=True)

    def action_run(self):
        self.ensure_one()
        inst = self.instance_id.with_company(self.instance_id.company_id)
        inst._check_connected()
        res = SyncResult()
        full = self.full_sync
        if self.mode == 'import':
            if self.do_accounts:
                res.add(inst._import_accounts())
            if self.do_taxes:
                res.add(inst._import_tax_rates())
            if self.do_contacts:
                res.add(inst._import_contacts(full=full))
            if self.do_items:
                res.add(inst._import_items(full=full))
            if self.do_invoices:
                res.add(inst._import_invoices(full=full))
            if self.do_credit_notes:
                res.add(inst._import_credit_notes(full=full))
            if self.do_payments:
                res.add(inst._import_payments(full=full))
        else:
            if self.do_contacts:
                res.add(inst._export_contacts())
            if self.do_items:
                res.add(inst._export_items())
            if self.do_invoices or self.do_credit_notes:
                moves = inst._moves_to_export()
                if not self.do_invoices:
                    moves = moves.filtered(lambda m: m.move_type in ('out_refund', 'in_refund'))
                if not self.do_credit_notes:
                    moves = moves.filtered(lambda m: m.move_type in ('out_invoice', 'in_invoice'))
                res.add(inst._export_moves(moves))
            if self.do_payments:
                res.add(inst._export_payments())
        inst.last_sync_at = fields.Datetime.now()
        self.result = _('Created: %(c)s\nUpdated: %(u)s\nSkipped: %(s)s\nErrors: %(e)s',
                        c=res['created'], u=res['updated'], s=res['skipped'], e=res['errors'])
        return {
            'type': 'ir.actions.act_window', 'res_model': self._name, 'res_id': self.id,
            'view_mode': 'form', 'target': 'new', 'name': _('Synchronisation result'),
        }

    def action_view_logs(self):
        return self.instance_id.action_view_logs()
