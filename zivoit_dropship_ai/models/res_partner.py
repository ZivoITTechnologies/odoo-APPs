# -*- coding: utf-8 -*-
import secrets

from odoo import api, fields, models


class ResPartner(models.Model):
    _inherit = 'res.partner'

    zivo_ds_is_supplier = fields.Boolean('Dropship Supplier')
    zivo_ds_ack_sla_hours = fields.Integer('Acknowledge SLA (hours)', default=24)
    zivo_ds_dispatch_sla_hours = fields.Integer('Dispatch SLA (hours)', default=48)
    zivo_ds_transit_days = fields.Integer('Typical Transit (days)', default=4)
    zivo_ds_freight_per_order = fields.Float('Freight per Order', help='Flat freight added to every dropship order, in company currency.')
    zivo_ds_freight_per_unit = fields.Float('Freight per Unit', help='Freight added per unit shipped, in company currency.')
    zivo_ds_region_state_ids = fields.Many2many(
        'res.country.state', 'zivo_ds_partner_state_rel', 'partner_id', 'state_id',
        string='Regions Served', help='Leave empty if the supplier ships everywhere.')
    zivo_ds_return_window_days = fields.Integer('Return Window (days)', default=7)
    zivo_ds_return_mode = fields.Selection([
        ('supplier_return', 'Return to supplier'),
        ('returnless', 'Returnless refund (supplier credits us)'),
        ('no_returns', 'No supplier returns'),
    ], string='Supplier Return Policy', default='supplier_return')
    zivo_ds_restocking_fee_pct = fields.Float('Restocking Fee (%)')
    zivo_ds_score = fields.Float('Supplier Score', default=70.0, help='0 to 100, updated by the monthly scorecard.')
    zivo_ds_api_key = fields.Char('Supplier API Key', copy=False, groups='zivoit_dropship_ai.group_zivo_ds_manager')
    zivo_ds_exception_count = fields.Integer(compute='_compute_zivo_ds_exception_count')
    zivo_ds_feed_line_count = fields.Integer(compute='_compute_zivo_ds_feed_line_count')

    def _compute_zivo_ds_exception_count(self):
        data = dict(self.env['zivo.ds.exception']._read_group(
            [('supplier_id', 'in', self.ids), ('state', 'in', ('new', 'in_progress'))],
            ['supplier_id'], ['__count']))
        for partner in self:
            partner.zivo_ds_exception_count = data.get(partner, 0)

    def _compute_zivo_ds_feed_line_count(self):
        data = dict(self.env['zivo.ds.feed.line']._read_group(
            [('partner_id', 'in', self.ids)], ['partner_id'], ['__count']))
        for partner in self:
            partner.zivo_ds_feed_line_count = data.get(partner, 0)

    def action_zivo_ds_generate_api_key(self):
        for partner in self:
            partner.sudo().zivo_ds_api_key = secrets.token_urlsafe(32)
        return True

    def action_zivo_ds_view_exceptions(self):
        self.ensure_one()
        action = self.env['ir.actions.act_window']._for_xml_id('zivoit_dropship_ai.action_zivo_ds_exception')
        action['domain'] = [('supplier_id', '=', self.id)]
        action['context'] = {'search_default_open': 1}
        return action

    def action_zivo_ds_view_feed(self):
        self.ensure_one()
        action = self.env['ir.actions.act_window']._for_xml_id('zivoit_dropship_ai.action_zivo_ds_feed_line')
        action['domain'] = [('partner_id', '=', self.id)]
        action['context'] = {'default_partner_id': self.id}
        return action

    @api.model
    def _zivo_ds_find_by_api_key(self, key):
        if not key or len(key) < 20:
            return self.browse()
        return self.sudo().search([('zivo_ds_api_key', '=', key), ('zivo_ds_is_supplier', '=', True)], limit=1)
