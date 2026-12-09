# -*- coding: utf-8 -*-
from odoo import _, fields, models
from odoo.exceptions import UserError


def _positive(operator, value):
    """Normalise a boolean search (Odoo 19 passes ``in``/``not in`` lists)."""
    if operator in ('in', 'not in'):
        values = value if isinstance(value, (list, tuple, set)) else [value]
        hit = True in [bool(v) for v in values]
        return hit if operator == 'in' else not hit
    return (operator in ('=', '==')) == bool(value)


class MyobExportableMixin(models.AbstractModel):
    """Adds MYOB status fields and the "Send to MYOB" button to a model."""
    _name = 'myob.exportable.mixin'
    _description = 'MYOB Exportable Mixin'

    myob_synced = fields.Boolean('In MYOB', compute='_compute_myob_status', search='_search_myob_synced')
    myob_uid = fields.Char('MYOB UID', compute='_compute_myob_status')
    myob_number = fields.Char('MYOB Number', compute='_compute_myob_status')
    myob_last_sync = fields.Datetime('MYOB Last Sync', compute='_compute_myob_status')

    def _myob_mapping_model(self):
        return self._name

    def _myob_mapping_ids(self):
        return self.ids

    def _compute_myob_status(self):
        mappings = self.env['myob.mapping'].sudo().search([
            ('res_model', '=', self._myob_mapping_model()), ('res_id', 'in', self._myob_mapping_ids())],
            order='last_sync desc')
        by_id = {}
        for mapping in mappings:
            by_id.setdefault(mapping.res_id, mapping)
        for rec in self:
            mapping = by_id.get(rec._myob_record_id())
            rec.myob_synced = bool(mapping)
            rec.myob_uid = mapping.myob_uid if mapping else False
            rec.myob_number = mapping.myob_number if mapping else False
            rec.myob_last_sync = mapping.last_sync if mapping else False

    def _myob_record_id(self):
        return self.id

    def _search_myob_synced(self, operator, value):
        ids = self.env['myob.mapping'].sudo().search(
            [('res_model', '=', self._myob_mapping_model())]).mapped('res_id')
        return [('id', 'in' if _positive(operator, value) else 'not in', ids)]

    def _myob_records_to_send(self):
        return self

    def action_myob_send(self):
        Backend = self.env['myob.backend']
        logs = self.env['myob.sync.log']
        for rec in self._myob_records_to_send():
            company = rec.company_id if 'company_id' in rec._fields and rec.company_id else self.env.company
            backend = Backend._get_default_backend(company)
            if not backend:
                raise UserError(_('No connected MYOB connection for company %s.', company.name))
            logs |= backend._export_record(rec)
        errors = logs.line_ids.filtered(lambda l: l.level == 'error')
        if errors:
            raise UserError(_('MYOB export failed:\n%s', '\n'.join(errors.mapped('message'))))
        return {
            'type': 'ir.actions.client', 'tag': 'display_notification',
            'params': {'title': _('MYOB'), 'type': 'success',
                       'message': _('%s record(s) sent to MYOB.', len(self)),
                       'next': {'type': 'ir.actions.client', 'tag': 'soft_reload'}},
        }


class ResPartner(models.Model):
    _name = 'res.partner'
    _inherit = ['res.partner', 'myob.exportable.mixin']

    def _myob_records_to_send(self):
        return self.mapped('commercial_partner_id')
