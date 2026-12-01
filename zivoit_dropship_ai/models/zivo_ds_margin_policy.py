# -*- coding: utf-8 -*-
from odoo import fields, models


class ZivoDsMarginPolicy(models.Model):
    _name = 'zivo.ds.margin.policy'
    _description = 'Dropship Margin Policy'
    _order = 'sequence, id'

    name = fields.Char(required=True)
    sequence = fields.Integer(default=10)
    active = fields.Boolean(default=True)
    company_id = fields.Many2one('res.company', default=lambda self: self.env.company)
    categ_ids = fields.Many2many('product.category', string='Product Categories',
                                 help='Empty = all categories (sub-categories included).')
    team_ids = fields.Many2many('crm.team', string='Sales Channels', help='Empty = all channels.')
    min_margin_pct = fields.Float('Minimum Margin (%)', default=10.0)
    channel_fee_pct = fields.Float('Channel / Marketplace Fee (%)')
    payment_fee_pct = fields.Float('Payment Gateway Fee (%)')
    action = fields.Selection([('block', 'Block (manager approval)'), ('flag', 'Allow and raise exception')],
                              default='block', required=True)

    def _matches(self, line):
        self.ensure_one()
        if self.company_id and self.company_id != line.order_id.company_id:
            return False
        if self.categ_ids and not line.product_id.categ_id.filtered_domain(
                [('id', 'child_of', self.categ_ids.ids)]):
            return False
        if self.team_ids and line.order_id.team_id not in self.team_ids:
            return False
        return True

    def _find_for_line(self, line):
        for policy in self.search([]):
            if policy._matches(line):
                return policy
        return self.browse()
