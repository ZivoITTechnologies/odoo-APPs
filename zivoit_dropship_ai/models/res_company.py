# -*- coding: utf-8 -*-
from odoo import fields, models

STRATEGIES = [
    ('balanced', 'Balanced (cost, speed, score, region)'),
    ('cheapest', 'Cheapest landed cost'),
    ('fastest', 'Fastest lead time'),
    ('best_score', 'Best supplier score'),
]


class ResCompany(models.Model):
    _inherit = 'res.company'

    zivo_ds_enabled = fields.Boolean('Smart Sourcing Engine', default=True)
    zivo_ds_default_strategy = fields.Selection(STRATEGIES, 'Default Sourcing Strategy', default='balanced')
    zivo_ds_min_margin_pct = fields.Float('Default Minimum Margin (%)', default=10.0)
    zivo_ds_margin_action = fields.Selection(
        [('block', 'Block confirmation (manager approval)'), ('flag', 'Allow and raise an exception')],
        'Below-Margin Action', default='block')
    zivo_ds_auto_confirm_po = fields.Boolean('Auto-confirm Dropship POs', default=False)
    zivo_ds_notify_customer = fields.Boolean('Notify Customers on Shipment', default=True)
    zivo_ds_block_bill_mismatch = fields.Boolean('Block Mismatched Vendor Bills', default=True)
    zivo_ds_bill_tolerance_pct = fields.Float('Bill Price Tolerance (%)', default=2.0)
    zivo_ds_cost_spike_pct = fields.Float('Supplier Cost Spike Alert (%)', default=10.0)
    zivo_ds_ewaybill_threshold = fields.Float('E-way Bill Threshold', default=50000.0)
