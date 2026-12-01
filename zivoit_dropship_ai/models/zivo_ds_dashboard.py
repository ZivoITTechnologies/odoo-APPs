# -*- coding: utf-8 -*-
from datetime import timedelta

from odoo import api, fields, models

from .zivo_ds_exception import EXCEPTION_TYPES


class ZivoDsDashboard(models.AbstractModel):
    _name = 'zivo.ds.dashboard'
    _description = 'DropShip Control Tower Dashboard'

    @api.model
    def get_dashboard_data(self):
        now = fields.Datetime.now()
        since = now - timedelta(days=30)
        company = self.env.company
        Decision = self.env['zivo.ds.routing.decision']
        decisions = Decision.search([('create_date', '>=', since)])
        routed = len(decisions)
        dropship = len(decisions.filtered(lambda d: d.source == 'dropship'))
        own = len(decisions.filtered(lambda d: d.source == 'own_stock'))
        rev = sum(decisions.mapped('revenue'))
        cost = sum(decisions.mapped('landed_cost'))
        Exc = self.env['zivo.ds.exception']
        open_exc = Exc.search([('state', 'in', ('new', 'in_progress'))])
        by_type = dict(Exc._read_group([('state', 'in', ('new', 'in_progress'))], ['exception_type'], ['__count']))
        PO = self.env['purchase.order']
        active_pos = PO.search([('zivo_ds_is_dropship', '=', True), ('state', '=', 'purchase'),
                                ('zivo_ds_dispatch_date', '=', False)])
        at_risk = active_pos.filtered(lambda p: p.zivo_ds_sla_status in ('breached', 'at_risk'))
        Ship = self.env['zivo.ds.shipment']
        in_transit = Ship.search_count([('state', 'in', ('in_transit', 'out_for_delivery'))])
        delivered = Ship.search_count([('state', '=', 'delivered'), ('delivered_date', '>=', since)])
        rmas = self.env['zivo.ds.rma'].search([('state', 'not in', ('closed', 'rejected'))])
        suppliers = self.env['res.partner'].search([('zivo_ds_is_supplier', '=', True)], order='zivo_ds_score desc', limit=6)
        return {
            'currency_symbol': company.currency_id.symbol,
            'kpis': {
                'routed': routed,
                'dropship_share': round(100.0 * dropship / routed, 1) if routed else 0.0,
                'own_share': round(100.0 * own / routed, 1) if routed else 0.0,
                'landed_margin': round(100.0 * (rev - cost) / rev, 1) if rev else 0.0,
                'open_exceptions': len(open_exc),
                'high_exceptions': len(open_exc.filtered(lambda e: e.severity == 'high')),
                'active_pos': len(active_pos),
                'at_risk': len(at_risk),
                'in_transit': in_transit,
                'delivered': delivered,
                'open_rmas': len(rmas),
                'rma_net_loss': round(sum(rmas.mapped('net_loss')), 2),
            },
            'exceptions_by_type': [
                {'type': key, 'label': label, 'count': by_type.get(key, 0)}
                for key, label in EXCEPTION_TYPES if by_type.get(key)
            ],
            'at_risk_pos': [{
                'id': p.id, 'name': p.name, 'supplier': p.partner_id.name,
                'deadline': fields.Datetime.context_timestamp(self, p.zivo_ds_dispatch_deadline).strftime('%d %b, %H:%M')
                if p.zivo_ds_dispatch_deadline else '',
                'risk': p.zivo_ds_delay_risk, 'status': p.zivo_ds_sla_status,
            } for p in at_risk.sorted(lambda p: -p.zivo_ds_delay_risk)[:6]],
            'suppliers': [{
                'id': s.id, 'name': s.name, 'score': round(s.zivo_ds_score, 1),
                'open_exceptions': s.zivo_ds_exception_count,
            } for s in suppliers],
        }
