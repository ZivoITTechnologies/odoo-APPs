# -*- coding: utf-8 -*-
from odoo import _, api, fields, models
from odoo.exceptions import UserError


class VertexBulkCompute(models.TransientModel):
    _name = 'vertex.bulk.compute'
    _description = 'Recompute Vertex Tax on Several Documents'

    res_model = fields.Selection([
        ('sale.order', 'Sales Orders'),
        ('account.move', 'Customer Invoices / Credit Notes'),
    ], required=True, readonly=True)
    res_ids = fields.Char(readonly=True)
    document_count = fields.Integer(readonly=True)
    eligible_count = fields.Integer(readonly=True)
    stop_on_error = fields.Boolean(
        'Stop on First Error', default=False,
        help="If disabled, documents in error are skipped and reported in their chatter.")
    result_message = fields.Text(readonly=True)

    @api.model
    def default_get(self, fields_list):
        res = super().default_get(fields_list)
        model = self.env.context.get('active_model')
        ids = self.env.context.get('active_ids') or []
        if model not in ('sale.order', 'account.move'):
            return res
        docs = self.env[model].browse(ids)
        eligible = docs.filtered(lambda d: d._vertex_editable() and d._vertex_get_applicable_config())
        res.update({
            'res_model': model,
            'res_ids': ','.join(str(i) for i in ids),
            'document_count': len(docs),
            'eligible_count': len(eligible),
        })
        return res

    def action_compute(self):
        self.ensure_one()
        ids = [int(i) for i in (self.res_ids or '').split(',') if i]
        docs = self.env[self.res_model].browse(ids).exists()
        eligible = docs.filtered(lambda d: d._vertex_editable() and d._vertex_get_applicable_config())
        if not eligible:
            raise UserError(_("None of the selected documents can be recomputed. Only draft "
                              "documents that use Vertex are processed."))
        done = failed = 0
        for doc in eligible:
            ok = doc._vertex_compute_taxes('QUOTATION', raise_on_error=self.stop_on_error)
            if ok:
                done += 1
            else:
                failed += 1
        self.result_message = _("%(done)s document(s) recomputed, %(failed)s failed, "
                                "%(skipped)s skipped.", done=done, failed=failed,
                                skipped=len(docs) - len(eligible))
        return {
            'type': 'ir.actions.act_window',
            'res_model': self._name,
            'res_id': self.id,
            'view_mode': 'form',
            'target': 'new',
        }
