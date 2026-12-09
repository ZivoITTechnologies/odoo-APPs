# -*- coding: utf-8 -*-
from odoo import api, fields, models


class MyobSyncWizard(models.TransientModel):
    _name = 'myob.sync.wizard'
    _description = 'Run MYOB Synchronisation'

    backend_id = fields.Many2one(
        'myob.backend', 'Connection', required=True,
        default=lambda self: self.env['myob.backend']._get_default_backend())
    master = fields.Boolean('Accounts & Tax Codes', default=True)
    import_customer = fields.Boolean('Import Customers')
    import_supplier = fields.Boolean('Import Suppliers')
    import_item = fields.Boolean('Import Items')
    import_invoice = fields.Boolean('Import Invoices')
    import_bill = fields.Boolean('Import Bills')
    import_payment = fields.Boolean('Import Payments')
    export_customer = fields.Boolean('Export Customers')
    export_supplier = fields.Boolean('Export Suppliers')
    export_item = fields.Boolean('Export Items')
    export_invoice = fields.Boolean('Export Invoices')
    export_bill = fields.Boolean('Export Bills')
    export_payment = fields.Boolean('Export Payments')
    full_resync = fields.Boolean(
        'Ignore Last Sync Date', help='Fetch every MYOB record again instead of only recent changes.')

    _FLAGS = {
        'import_customer': 'import_customers', 'import_supplier': 'import_suppliers',
        'import_item': 'import_items', 'import_invoice': 'import_invoices', 'import_bill': 'import_bills',
        'import_payment': 'import_payments', 'export_customer': 'export_customers',
        'export_supplier': 'export_suppliers', 'export_item': 'export_items',
        'export_invoice': 'export_invoices', 'export_bill': 'export_bills', 'export_payment': 'export_payments',
    }

    @api.onchange('backend_id')
    def _onchange_backend_id(self):
        for op, flag in self._FLAGS.items():
            self[op] = bool(self.backend_id[flag]) if self.backend_id else False

    def action_run(self):
        self.ensure_one()
        operations = [op for op in ['master'] + list(self._FLAGS) if self[op]]
        backend = self.backend_id
        if self.full_resync:
            backend.sudo().write({f: False for f in (
                'last_import_customer', 'last_import_supplier', 'last_import_item',
                'last_import_invoice', 'last_import_bill', 'last_import_payment')})
        log = backend._run_sync(operations=operations, trigger='manual')
        return {
            'type': 'ir.actions.act_window', 'res_model': 'myob.sync.log', 'res_id': log.id,
            'view_mode': 'form', 'target': 'current',
        }
