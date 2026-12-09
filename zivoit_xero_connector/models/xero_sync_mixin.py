# -*- coding: utf-8 -*-
from odoo import _, fields, models
from odoo.exceptions import UserError


class XeroSyncMixin(models.AbstractModel):
    """Adds Xero status fields and "Push to Xero" to synced business models."""
    _name = 'xero.sync.mixin'
    _description = 'Xero Sync Mixin'

    xero_synced = fields.Boolean('In Xero', compute='_compute_xero_info', search='_search_xero_synced')
    xero_ref = fields.Char('Xero Reference', compute='_compute_xero_info')
    xero_last_sync = fields.Datetime('Last Xero Sync', compute='_compute_xero_info')

    def _xero_map_model(self):
        return self._name

    def _xero_map_ids(self):
        return self.ids

    def _compute_xero_info(self):
        links = self.env['xero.record.map'].sudo().search([
            ('res_model', '=', self._xero_map_model()), ('res_id', 'in', self._xero_map_ids()),
            ('instance_id.company_id', 'in', self.env.companies.ids)])
        by_id = {}
        for link in links:
            by_id.setdefault(link.res_id, link)
        for rec in self:
            link = by_id.get(rec._xero_res_id())
            rec.xero_synced = bool(link)
            rec.xero_ref = (link.xero_number or link.xero_id) if link else False
            rec.xero_last_sync = link.last_sync if link else False

    def _xero_res_id(self):
        return self.id

    def _search_xero_synced(self, operator, value):
        if operator not in ('=', '!=', 'in', 'not in'):
            raise UserError(_('Unsupported search on "In Xero".'))
        positive = bool(value) if operator in ('=', 'in') else not bool(value)
        ids = self.env['xero.record.map'].sudo().search(
            [('res_model', '=', self._xero_map_model())]).mapped('res_id')
        if self._xero_map_model() != self._name:  # product.template -> variants
            ids = self.env[self._xero_map_model()].browse(ids).exists().mapped('product_tmpl_id').ids
        return [('id', 'in' if positive else 'not in', ids)]

    def _xero_instances(self):
        instances = self.env['xero.instance'].search([
            ('state', '=', 'connected'), ('company_id', 'in', self.env.companies.ids)])
        if not instances:
            raise UserError(_('No connected Xero organisation. Configure one in Xero > Connections.'))
        return instances

    def action_xero_export(self):
        total = {'created': 0, 'updated': 0, 'errors': 0, 'skipped': 0}
        for inst in self._xero_instances():
            records = self
            if 'company_id' in self._fields:
                records = self.filtered(lambda r: not r.company_id or r.company_id == inst.company_id)
            if not records:
                continue
            res = inst.with_company(inst.company_id)._export_records(records)
            for k in total:
                total[k] += res.get(k, 0)
        if total['errors']:
            message = _('%(ok)s record(s) sent to Xero, %(err)s failed. See Xero > Sync Logs for details.',
                        ok=total['created'] + total['updated'], err=total['errors'])
            kind = 'warning'
        else:
            message = _('%s record(s) sent to Xero.', total['created'] + total['updated'])
            kind = 'success'
        return {'type': 'ir.actions.client', 'tag': 'display_notification',
                'params': {'title': _('Xero'), 'message': message, 'type': kind,
                           'sticky': bool(total['errors']),
                           'next': {'type': 'ir.actions.client', 'tag': 'soft_reload'}}}

    def action_xero_view_links(self):
        return {
            'type': 'ir.actions.act_window', 'name': _('Xero Links'), 'res_model': 'xero.record.map',
            'view_mode': 'list,form',
            'domain': [('res_model', '=', self._xero_map_model()), ('res_id', 'in', self._xero_map_ids())],
        }


class ResPartner(models.Model):
    _name = 'res.partner'
    _inherit = ['res.partner', 'xero.sync.mixin']


class ProductProduct(models.Model):
    _name = 'product.product'
    _inherit = ['product.product', 'xero.sync.mixin']


class ProductTemplate(models.Model):
    _name = 'product.template'
    _inherit = ['product.template', 'xero.sync.mixin']

    def _xero_map_model(self):
        return 'product.product'

    def _xero_map_ids(self):
        return self.product_variant_ids.ids

    def _compute_xero_info(self):
        links = self.env['xero.record.map'].sudo().search([
            ('res_model', '=', 'product.product'), ('res_id', 'in', self.product_variant_ids.ids)])
        by_variant = {l.res_id: l for l in links}
        for tmpl in self:
            link = next((by_variant[v] for v in tmpl.product_variant_ids.ids if v in by_variant), None)
            tmpl.xero_synced = bool(link)
            tmpl.xero_ref = (link.xero_number or link.xero_id) if link else False
            tmpl.xero_last_sync = link.last_sync if link else False


class AccountMove(models.Model):
    _name = 'account.move'
    _inherit = ['account.move', 'xero.sync.mixin']

    def _post(self, soft=True):
        posted = super()._post(soft=soft)
        to_push = posted.filtered(lambda m: m.move_type in ('out_invoice', 'in_invoice', 'out_refund', 'in_refund'))
        if to_push and not self.env.context.get('xero_importing'):
            instances = self.env['xero.instance'].sudo().search([
                ('sync_on_post', '=', True), ('state', '=', 'connected'),
                ('company_id', 'in', to_push.company_id.ids)])
            for inst in instances:
                moves = to_push.filtered(lambda m: m.company_id == inst.company_id
                                         and not self.env['xero.record.map'].sudo()._get_link(inst, m))
                if not moves:
                    continue
                # Errors are logged, they never block posting in Odoo
                try:
                    with self.env.cr.savepoint():
                        inst.with_company(inst.company_id)._export_moves(moves)
                except Exception as exc:  # noqa: BLE001
                    inst._log(_('Auto-export on post'), 'export', 'error', message=str(exc))
        return posted


class AccountPayment(models.Model):
    _name = 'account.payment'
    _inherit = ['account.payment', 'xero.sync.mixin']
