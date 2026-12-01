# -*- coding: utf-8 -*-
import json

from markupsafe import escape

from odoo import api, fields, models

from .res_company import STRATEGIES


class ZivoDsRoutingRule(models.Model):
    _name = 'zivo.ds.routing.rule'
    _description = 'Dropship Sourcing Rule'
    _order = 'sequence, id'

    name = fields.Char(required=True)
    sequence = fields.Integer(default=10)
    active = fields.Boolean(default=True)
    company_id = fields.Many2one('res.company', default=lambda self: self.env.company)
    team_ids = fields.Many2many('crm.team', string='Sales Channels', help='Empty = all channels.')
    categ_ids = fields.Many2many('product.category', string='Product Categories', help='Empty = all.')
    state_ids = fields.Many2many('res.country.state', string='Delivery States / Regions', help='Empty = all.')
    min_amount = fields.Float('Min Order Amount')
    max_amount = fields.Float('Max Order Amount', help='0 = no limit.')
    own_stock_first = fields.Boolean('Use Own Stock First', default=True)
    require_feed_stock = fields.Boolean(
        'Require Supplier Stock Feed', help='Only route to suppliers whose feed confirms enough stock.')
    strategy = fields.Selection(STRATEGIES, required=True, default='balanced')
    w_cost = fields.Integer('Weight: Cost', default=40)
    w_speed = fields.Integer('Weight: Speed', default=25)
    w_score = fields.Integer('Weight: Supplier Score', default=25)
    w_region = fields.Integer('Weight: Same Region', default=10)
    decision_count = fields.Integer(compute='_compute_decision_count')

    def _compute_decision_count(self):
        data = dict(self.env['zivo.ds.routing.decision']._read_group(
            [('rule_id', 'in', self.ids)], ['rule_id'], ['__count']))
        for rule in self:
            rule.decision_count = data.get(rule, 0)

    def _matches(self, line):
        self.ensure_one()
        order = line.order_id
        if self.company_id and self.company_id != order.company_id:
            return False
        if self.team_ids and order.team_id not in self.team_ids:
            return False
        if self.categ_ids and not line.product_id.categ_id.filtered_domain([('id', 'child_of', self.categ_ids.ids)]):
            return False
        if self.state_ids and order.partner_shipping_id.state_id not in self.state_ids:
            return False
        if self.min_amount and order.amount_untaxed < self.min_amount:
            return False
        if self.max_amount and order.amount_untaxed > self.max_amount:
            return False
        return True

    # ------------------------------------------------------------------
    # Smart Sourcing Engine
    # ------------------------------------------------------------------
    @api.model
    def _zivo_find_rule(self, line):
        for rule in self.search([]):
            if rule._matches(line):
                return rule
        return self.browse()

    @api.model
    def _zivo_candidates(self, line, rule):
        """Return the list of scored supplier candidates for a sale order line."""
        order = line.order_id
        company = order.company_id
        qty = line.product_uom_id._compute_quantity(line.product_uom_qty, line.product_id.uom_id)
        dest_state = order.partner_shipping_id.state_id
        feed_lines = self.env['zivo.ds.feed.line'].search([('product_id', '=', line.product_id.id)])
        feed_by_partner = {f.partner_id.id: f for f in feed_lines}
        sellers = line.product_id._prepare_sellers(False).filtered(
            lambda s: (not s.company_id or s.company_id == company) and s.partner_id.active
            and (not s.product_id or s.product_id == line.product_id))
        seen, candidates = set(), []
        for seller in sellers:
            partner = seller.partner_id
            if partner.id in seen:
                continue
            if seller.min_qty and qty < seller.min_qty:
                continue
            seen.add(partner.id)
            feed = feed_by_partner.get(partner.id)
            stock = feed.qty_available if feed else None
            unit_cost = seller.currency_id._convert(seller.price, company.currency_id, company, fields.Date.today())
            freight = (partner.zivo_ds_freight_per_unit or 0.0) * qty + (partner.zivo_ds_freight_per_order or 0.0)
            region_match = not partner.zivo_ds_region_state_ids or dest_state in partner.zivo_ds_region_state_ids
            cand = {
                'supplierinfo_id': seller.id,
                'partner_id': partner.id,
                'partner': partner.display_name,
                'unit_cost': round(unit_cost, 2),
                'freight': round(freight, 2),
                'landed_cost': round(unit_cost * qty + freight, 2),
                'lead_days': (seller.delay or 0) + (partner.zivo_ds_transit_days or 0),
                'score': partner.zivo_ds_score or 0.0,
                'region_match': bool(region_match),
                'stock': stock,
                'eligible': True,
                'note': '',
            }
            if stock is not None and stock < qty:
                cand.update(eligible=False, note='Feed stock %s < %s needed' % (stock, qty))
            elif stock is None and rule and rule.require_feed_stock:
                cand.update(eligible=False, note='No stock feed')
            elif partner.zivo_ds_region_state_ids and not region_match and rule and rule.w_region >= 100:
                cand.update(eligible=False, note='Region not served')
            candidates.append(cand)
        return candidates

    @api.model
    def _zivo_rank(self, candidates, strategy, rule):
        eligible = [c for c in candidates if c['eligible']]
        if not eligible:
            return []
        if strategy == 'cheapest':
            key = lambda c: (c['landed_cost'], c['lead_days'], -c['score'])
        elif strategy == 'fastest':
            key = lambda c: (c['lead_days'], c['landed_cost'], -c['score'])
        elif strategy == 'best_score':
            key = lambda c: (-c['score'], c['landed_cost'], c['lead_days'])
        else:
            w_cost = rule.w_cost if rule else 40
            w_speed = rule.w_speed if rule else 25
            w_score = rule.w_score if rule else 25
            w_region = rule.w_region if rule else 10
            costs = [c['landed_cost'] for c in eligible]
            leads = [c['lead_days'] for c in eligible]
            cmin, cmax, lmin, lmax = min(costs), max(costs), min(leads), max(leads)
            for c in eligible:
                cost_n = 1.0 if cmax == cmin else (cmax - c['landed_cost']) / (cmax - cmin)
                lead_n = 1.0 if lmax == lmin else (lmax - c['lead_days']) / (lmax - lmin)
                c['rank_score'] = round(
                    w_cost * cost_n + w_speed * lead_n + w_score * c['score'] / 100.0
                    + w_region * (1.0 if c['region_match'] else 0.0), 2)
            key = lambda c: (-c['rank_score'], c['landed_cost'])
        return sorted(eligible, key=key)

    @api.model
    def _zivo_source_line(self, line):
        """Decide own stock vs dropship supplier for one line; returns a dict (no writes)."""
        order = line.order_id
        company = order.company_id
        rule = self._zivo_find_rule(line)
        strategy = rule.strategy if rule else (company.zivo_ds_default_strategy or 'balanced')
        product = line.product_id
        qty = line.product_uom_id._compute_quantity(line.product_uom_qty, product.uom_id)
        res = {'rule': rule, 'strategy': strategy, 'source': 'none', 'seller': self.env['product.supplierinfo'],
               'candidates': [], 'reason': '', 'landed_cost': 0.0, 'qty': qty}
        own_first = rule.own_stock_first if rule else True
        if own_first and product.is_storable:
            free = product.with_context(warehouse_id=order.warehouse_id.id).free_qty
            if free >= qty:
                res.update(source='own_stock', landed_cost=product.standard_price * qty,
                           reason=self.env._('%(free)s units free in %(wh)s; own stock used first.',
                                             free=free, wh=order.warehouse_id.name))
                return res
        candidates = self._zivo_candidates(line, rule)
        res['candidates'] = candidates
        ranked = self._zivo_rank(candidates, strategy, rule)
        if ranked:
            best = ranked[0]
            res.update(source='dropship', seller=self.env['product.supplierinfo'].browse(best['supplierinfo_id']),
                       landed_cost=best['landed_cost'])
            strategy_label = dict(STRATEGIES).get(strategy)
            res['reason'] = self.env._(
                '%(supplier)s chosen by "%(strategy)s": landed cost %(cost).2f, %(days)s days, score %(score).0f%(stock)s.',
                supplier=best['partner'], strategy=strategy_label, cost=best['landed_cost'],
                days=best['lead_days'], score=best['score'],
                stock=(', feed stock %s' % best['stock']) if best['stock'] is not None else '')
        elif candidates:
            res['source'] = 'insufficient'
            res['reason'] = self.env._('Suppliers exist but none can fully supply %(qty)s units.', qty=qty)
        else:
            res['reason'] = self.env._('No vendor price line found for this product.')
        return res


class ZivoDsRoutingDecision(models.Model):
    _name = 'zivo.ds.routing.decision'
    _description = 'Dropship Sourcing Decision'
    _order = 'id desc'

    sale_line_id = fields.Many2one('sale.order.line', 'Order Line', ondelete='cascade', index=True)
    order_id = fields.Many2one('sale.order', 'Sales Order', ondelete='cascade', index=True)
    company_id = fields.Many2one('res.company', related='order_id.company_id', store=True)
    product_id = fields.Many2one('product.product', 'Product')
    quantity = fields.Float('Quantity')
    source = fields.Selection([
        ('own_stock', 'Own Stock'), ('dropship', 'Dropship'),
        ('insufficient', 'Insufficient Supplier Stock'), ('none', 'No Supplier'),
    ], required=True)
    partner_id = fields.Many2one('res.partner', 'Chosen Supplier')
    supplierinfo_id = fields.Many2one('product.supplierinfo', 'Vendor Price Line', ondelete='set null')
    rule_id = fields.Many2one('zivo.ds.routing.rule', 'Rule Applied', ondelete='set null')
    strategy = fields.Selection(STRATEGIES)
    landed_cost = fields.Float('Landed Cost')
    revenue = fields.Float('Revenue')
    margin_pct = fields.Float('Landed Margin (%)')
    margin_ok = fields.Boolean('Margin OK', default=True)
    reason = fields.Text('Reason')
    candidates_json = fields.Text('Candidates (JSON)')
    candidates_html = fields.Html('Candidates', compute='_compute_candidates_html', sanitize=True)

    @api.depends('candidates_json')
    def _compute_candidates_html(self):
        for rec in self:
            try:
                cands = json.loads(rec.candidates_json or '[]')
            except ValueError:
                cands = []
            if not cands:
                rec.candidates_html = False
                continue
            rows = ''.join(
                '<tr><td>%s</td><td class="text-end">%.2f</td><td class="text-end">%.2f</td>'
                '<td class="text-end">%s</td><td class="text-end">%.0f</td><td>%s</td><td class="text-end">%s</td>'
                '<td>%s</td></tr>' % (
                    escape(c.get('partner', '')), c.get('unit_cost', 0), c.get('landed_cost', 0), c.get('lead_days', ''),
                    c.get('score', 0), 'Yes' if c.get('region_match') else 'No',
                    '' if c.get('stock') is None else c.get('stock'),
                    escape('Chosen' if c.get('partner_id') == rec.partner_id.id else (c.get('note') or 'Eligible')))
                for c in cands)
            rec.candidates_html = (
                '<table class="table table-sm o_zivo_ds_table"><thead><tr><th>Supplier</th><th class="text-end">Unit cost</th>'
                '<th class="text-end">Landed</th><th class="text-end">Days</th><th class="text-end">Score</th>'
                '<th>Region</th><th class="text-end">Stock</th><th>Status</th></tr></thead><tbody>%s</tbody></table>' % rows)
