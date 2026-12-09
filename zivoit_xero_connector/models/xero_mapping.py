# -*- coding: utf-8 -*-
from odoo import _, api, fields, models


class XeroRecordMap(models.Model):
    """Link between an Odoo record and a Xero object, per connection."""
    _name = 'xero.record.map'
    _description = 'Xero Record Link'
    _order = 'write_date desc, id desc'
    _rec_name = 'xero_id'

    instance_id = fields.Many2one('xero.instance', required=True, ondelete='cascade', index=True)
    company_id = fields.Many2one(related='instance_id.company_id', store=True)
    res_model = fields.Char('Odoo Model', required=True, index=True)
    res_id = fields.Many2oneReference('Odoo Record ID', model_field='res_model', required=True, index=True)
    xero_id = fields.Char('Xero ID', required=True, index=True)
    xero_type = fields.Selection([
        ('contact', 'Contact'), ('item', 'Item'), ('invoice', 'Invoice'), ('bill', 'Bill'),
        ('credit_note', 'Credit Note'), ('payment', 'Payment'),
    ], required=True)
    xero_number = fields.Char('Xero Number')
    xero_updated = fields.Char('Xero Updated (UTC)')
    last_sync = fields.Datetime(default=fields.Datetime.now)
    last_direction = fields.Selection([('import', 'Imported'), ('export', 'Exported')])
    record_name = fields.Char(compute='_compute_record_name')

    _record_uniq = models.Constraint(
        'unique(instance_id, res_model, res_id)',
        'An Odoo record can only be linked once per Xero connection.',
    )
    _xero_uniq = models.Constraint(
        'unique(instance_id, res_model, xero_id)',
        'A Xero object can only be linked once per Xero connection.',
    )

    @api.depends('res_model', 'res_id')
    def _compute_record_name(self):
        for rec in self:
            record = self.env[rec.res_model].browse(rec.res_id).exists() if rec.res_model in self.env else False
            rec.record_name = record.display_name if record else _('(deleted)')

    def action_open_record(self):
        self.ensure_one()
        return {'type': 'ir.actions.act_window', 'res_model': self.res_model,
                'res_id': self.res_id, 'view_mode': 'form'}

    # ------------------------------------------------------------ API used by the sync engine
    @api.model
    def _find_record(self, instance, res_model, xero_id):
        link = self.search([('instance_id', '=', instance.id), ('res_model', '=', res_model),
                            ('xero_id', '=', xero_id)], limit=1)
        if not link:
            return self.env[res_model]
        record = self.env[res_model].browse(link.res_id).exists()
        if not record:
            link.unlink()
        return record

    @api.model
    def _get_link(self, instance, record):
        return self.search([('instance_id', '=', instance.id), ('res_model', '=', record._name),
                            ('res_id', '=', record.id)], limit=1)

    @api.model
    def _link(self, instance, record, xero_id, xero_type, number=None, updated=None, direction='export'):
        vals = {'xero_id': xero_id, 'xero_number': number, 'xero_updated': updated,
                'last_sync': fields.Datetime.now(), 'last_direction': direction, 'xero_type': xero_type}
        link = self._get_link(instance, record)
        if link:
            link.write(vals)
            return link
        # A Xero object linked to another (deleted/merged) record: re-point it.
        stale = self.search([('instance_id', '=', instance.id), ('res_model', '=', record._name),
                             ('xero_id', '=', xero_id)], limit=1)
        if stale:
            stale.write(dict(vals, res_id=record.id))
            return stale
        return self.create(dict(vals, instance_id=instance.id, res_model=record._name, res_id=record.id))


class XeroAccountMap(models.Model):
    _name = 'xero.account.map'
    _description = 'Xero Account Mapping'
    _order = 'code'

    instance_id = fields.Many2one('xero.instance', required=True, ondelete='cascade')
    company_id = fields.Many2one(related='instance_id.company_id')
    xero_account_id = fields.Char('Xero Account ID')
    code = fields.Char('Xero Code', required=True)
    name = fields.Char('Xero Name')
    xero_type = fields.Char('Xero Type')
    xero_class = fields.Char('Class')
    xero_status = fields.Char('Status')
    account_id = fields.Many2one('account.account', 'Odoo Account',
                                 domain="[('company_ids', 'in', company_id)]")

    _code_uniq = models.Constraint('unique(instance_id, code)', 'Xero account codes must be unique.')


class XeroTaxMap(models.Model):
    _name = 'xero.tax.map'
    _description = 'Xero Tax Rate Mapping'
    _order = 'tax_type'

    instance_id = fields.Many2one('xero.instance', required=True, ondelete='cascade')
    company_id = fields.Many2one(related='instance_id.company_id')
    tax_type = fields.Char('Xero Tax Type', required=True, help='e.g. OUTPUT, INPUT, OUTPUT2, TAX001')
    name = fields.Char('Xero Name')
    rate = fields.Float('Effective Rate (%)', digits=(16, 4))
    xero_status = fields.Char('Status')
    can_apply_to_revenue = fields.Boolean()
    can_apply_to_expenses = fields.Boolean()
    sale_tax_id = fields.Many2one('account.tax', 'Odoo Sales Tax',
                                  domain="[('type_tax_use', '=', 'sale'), ('company_id', '=', company_id)]")
    purchase_tax_id = fields.Many2one('account.tax', 'Odoo Purchase Tax',
                                      domain="[('type_tax_use', '=', 'purchase'), ('company_id', '=', company_id)]")

    _type_uniq = models.Constraint('unique(instance_id, tax_type)', 'Xero tax types must be unique.')


class XeroJournalMap(models.Model):
    _name = 'xero.journal.map'
    _description = 'Xero Bank Account Mapping'

    instance_id = fields.Many2one('xero.instance', required=True, ondelete='cascade')
    company_id = fields.Many2one(related='instance_id.company_id')
    journal_id = fields.Many2one('account.journal', 'Odoo Journal', required=True,
                                 domain="[('type', 'in', ('bank', 'cash')), ('company_id', '=', company_id)]")
    xero_account_code = fields.Char('Xero Bank Account Code', required=True)

    _journal_uniq = models.Constraint('unique(instance_id, journal_id)', 'Each journal can only be mapped once.')


class XeroSyncLog(models.Model):
    _name = 'xero.sync.log'
    _description = 'Xero Sync Log'
    _order = 'id desc'
    _rec_name = 'operation'

    instance_id = fields.Many2one('xero.instance', required=True, ondelete='cascade', index=True)
    company_id = fields.Many2one(related='instance_id.company_id', store=True)
    operation = fields.Char(required=True)
    direction = fields.Selection([('import', 'Xero to Odoo'), ('export', 'Odoo to Xero')], required=True)
    status = fields.Selection([('success', 'Success'), ('error', 'Error'), ('skipped', 'Skipped')],
                              required=True, default='success', index=True)
    res_model = fields.Char('Odoo Model')
    res_id = fields.Many2oneReference('Record ID', model_field='res_model')
    record_name = fields.Char('Record')
    xero_id = fields.Char('Xero ID')
    message = fields.Text()
    retried = fields.Boolean()

    def action_open_record(self):
        self.ensure_one()
        if not (self.res_model and self.res_id):
            return False
        return {'type': 'ir.actions.act_window', 'res_model': self.res_model,
                'res_id': self.res_id, 'view_mode': 'form'}

    def action_retry(self):
        """Re-export failed Odoo to Xero records."""
        for log in self.filtered(lambda l: l.status == 'error' and l.direction == 'export'
                                 and l.res_model and l.res_id):
            record = self.env[log.res_model].browse(log.res_id).exists()
            if record:
                log.instance_id._export_records(record)
            log.retried = True
        return True

    @api.autovacuum
    def _gc_old_logs(self):
        limit = fields.Datetime.subtract(fields.Datetime.now(), days=90)
        self.search([('create_date', '<', limit), ('status', '!=', 'error')]).unlink()
