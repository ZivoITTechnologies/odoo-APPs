# -*- coding: utf-8 -*-
from dateutil.relativedelta import relativedelta

from odoo import api, fields, models


class ZivoDsScorecard(models.Model):
    _name = 'zivo.ds.scorecard'
    _description = 'Dropship Supplier Scorecard'
    _order = 'period_start desc, score desc'

    partner_id = fields.Many2one('res.partner', 'Supplier', required=True, index=True, ondelete='cascade')
    period_start = fields.Date(required=True)
    period_end = fields.Date(required=True)
    company_id = fields.Many2one('res.company', default=lambda self: self.env.company)
    po_count = fields.Integer('Dropship POs')
    ack_on_time_pct = fields.Float('On-time Acknowledgement (%)')
    dispatch_on_time_pct = fields.Float('On-time Dispatch (%)')
    tracking_valid_pct = fields.Float('Valid Tracking (%)')
    avg_dispatch_hours = fields.Float('Avg. Hours to Dispatch')
    return_rate_pct = fields.Float('Return Rate (%)')
    bill_match_pct = fields.Float('Bills Matched (%)')
    score = fields.Float('Score (0-100)', aggregator='avg')
    grade = fields.Selection([('a', 'A'), ('b', 'B'), ('c', 'C'), ('d', 'D')], compute='_compute_grade', store=True)

    @api.depends('score')
    def _compute_grade(self):
        for rec in self:
            rec.grade = 'a' if rec.score >= 85 else 'b' if rec.score >= 70 else 'c' if rec.score >= 50 else 'd'

    @api.model
    def _zivo_compute_for(self, partner, start, end):
        pos = self.env['purchase.order'].search([
            ('zivo_ds_is_dropship', '=', True), ('partner_id', '=', partner.id), ('state', 'in', ('purchase', 'done')),
            ('date_approve', '>=', fields.Datetime.to_datetime(start)),
            ('date_approve', '<', fields.Datetime.to_datetime(end) + relativedelta(days=1))])
        if not pos:
            return False
        n = len(pos)
        ack_ok = len(pos.filtered(lambda p: p.zivo_ds_ack_date and p.zivo_ds_ack_deadline
                                  and p.zivo_ds_ack_date <= p.zivo_ds_ack_deadline))
        disp = pos.filtered('zivo_ds_dispatch_date')
        disp_ok = len(disp.filtered(lambda p: p.zivo_ds_dispatch_deadline and p.zivo_ds_dispatch_date <= p.zivo_ds_dispatch_deadline))
        hours = [(p.zivo_ds_dispatch_date - p.date_approve).total_seconds() / 3600.0 for p in disp if p.date_approve]
        shipments = pos.zivo_ds_shipment_ids
        valid = len(shipments.filtered('is_valid'))
        sale_lines = pos.order_line.sale_line_id
        rmas = self.env['zivo.ds.rma'].search_count([('sale_line_id', 'in', sale_lines.ids), ('fault', '=', 'supplier')])
        bills = pos.invoice_ids.filtered(lambda m: m.move_type == 'in_invoice' and m.state != 'cancel')
        matched = len(bills.filtered(lambda m: m.zivo_ds_match_state == 'matched'))
        vals = {
            'partner_id': partner.id, 'period_start': start, 'period_end': end, 'po_count': n,
            'ack_on_time_pct': 100.0 * ack_ok / n,
            'dispatch_on_time_pct': 100.0 * disp_ok / n,
            'tracking_valid_pct': 100.0 * valid / len(shipments) if shipments else 0.0,
            'avg_dispatch_hours': sum(hours) / len(hours) if hours else 0.0,
            'return_rate_pct': 100.0 * rmas / len(sale_lines) if sale_lines else 0.0,
            'bill_match_pct': 100.0 * matched / len(bills) if bills else 100.0,
        }
        vals['score'] = round(
            0.20 * vals['ack_on_time_pct'] + 0.35 * vals['dispatch_on_time_pct']
            + 0.20 * vals['tracking_valid_pct'] + 0.15 * vals['bill_match_pct']
            + 0.10 * max(0.0, 100.0 - 5 * vals['return_rate_pct']), 1)
        existing = self.search([('partner_id', '=', partner.id), ('period_start', '=', start)], limit=1)
        card = existing.write(vals) and existing if existing else self.create(vals)
        partner.zivo_ds_score = vals['score']
        return card

    @api.model
    def _cron_zivo_ds_scorecards(self, months_back=0):
        today = fields.Date.today()
        start = (today - relativedelta(months=months_back)).replace(day=1)
        end = start + relativedelta(months=1, days=-1)
        suppliers = self.env['purchase.order'].search([('zivo_ds_is_dropship', '=', True)]).partner_id
        for partner in suppliers:
            self._zivo_compute_for(partner, start, end)
        return True
