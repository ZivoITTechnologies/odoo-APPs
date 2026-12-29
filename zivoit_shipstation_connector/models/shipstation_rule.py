from odoo import _, api, fields, models
from odoo.exceptions import ValidationError

STRATEGIES = [
    ('cheapest', 'Cheapest'),
    ('fastest', 'Fastest'),
    ('best_value', 'Cheapest within a delivery time'),
    ('service', 'Fixed service'),
]
CONFIRMATIONS = [
    ('none', 'None'),
    ('delivery', 'Delivery confirmation'),
    ('signature', 'Signature'),
    ('adult_signature', 'Adult signature'),
    ('direct_signature', 'Direct signature'),
]
INSURANCES = [
    ('none', 'No insurance'),
    ('carrier', 'Carrier insurance'),
    ('shipsurance', 'Shipsurance'),
    ('parcelguard', 'ParcelGuard'),
    ('x_cover', 'XCover'),
]


class ShipStationRule(models.Model):
    _name = 'zivoit.shipstation.rule'
    _description = 'ShipStation Shipping Rule'
    _order = 'sequence, id'

    name = fields.Char(required=True)
    sequence = fields.Integer(default=10)
    active = fields.Boolean(default=True)
    account_id = fields.Many2one('zivoit.shipstation.account', required=True, ondelete='cascade', index=True)
    company_id = fields.Many2one(related='account_id.company_id', store=True)

    # Conditions
    min_weight = fields.Float(digits='Stock Weight')
    max_weight = fields.Float(digits='Stock Weight', help="0 means no limit.")
    weight_uom_name = fields.Char(compute='_compute_weight_uom_name')
    min_value = fields.Float('Min Order Value')
    max_value = fields.Float('Max Order Value', help="0 means no limit.")
    destination = fields.Selection(
        [('any', 'Anywhere'), ('domestic', 'Domestic'), ('international', 'International')], default='any', required=True)
    country_ids = fields.Many2many('res.country', string='Countries')
    state_ids = fields.Many2many('res.country.state', string='States')
    zip_prefixes = fields.Char('ZIP Prefixes', help="Comma separated, e.g. 90, 91, 100")
    categ_ids = fields.Many2many('product.category', string='Product Categories', help="At least one product belongs to these categories.")
    tag_ids = fields.Many2many('product.tag', string='Product Tags', help="At least one product has one of these tags.")
    warehouse_ids = fields.Many2many('stock.warehouse', string='Warehouses')
    team_ids = fields.Many2many('crm.team', string='Sales Teams')

    # Actions
    strategy = fields.Selection(STRATEGIES, required=True, default='cheapest')
    service_id = fields.Many2one('zivoit.shipstation.service', domain="[('account_id', '=', account_id)]")
    max_days = fields.Integer('Within (days)', default=3)
    carrier_ids = fields.Many2many(
        'zivoit.shipstation.carrier', string='Only These Carriers', domain="[('account_id', '=', account_id)]")
    confirmation = fields.Selection(CONFIRMATIONS)
    insurance = fields.Selection(INSURANCES)
    package_id = fields.Many2one('zivoit.shipstation.package', 'Package', domain="[('account_id', '=', account_id)]")
    use_count = fields.Integer('Times Applied', readonly=True, copy=False)

    @api.constrains('strategy', 'service_id', 'account_id')
    def _check_strategy(self):
        for rule in self:
            if rule.strategy == 'service' and not rule.service_id:
                raise ValidationError(_("Choose the service applied by the rule %s.", rule.name))
            if rule.strategy in ('fastest', 'best_value') and rule.account_id.api_version == 'v1':
                raise ValidationError(_("API V1 does not return delivery times. Use another strategy for the rule %s.", rule.name))

    def _compute_weight_uom_name(self):
        self.weight_uom_name = self.env['product.template']._get_weight_uom_name_from_ir_config_parameter()

    def _matches(self, facts):
        self.ensure_one()
        partner, products = facts['partner'], facts['products']
        if facts['weight'] < self.min_weight or (self.max_weight and facts['weight'] > self.max_weight):
            return False
        if facts['value'] < self.min_value or (self.max_value and facts['value'] > self.max_value):
            return False
        if self.destination != 'any':
            domestic = partner.country_id == facts['origin'].country_id
            if domestic != (self.destination == 'domestic'):
                return False
        if self.country_ids and partner.country_id not in self.country_ids:
            return False
        if self.state_ids and partner.state_id not in self.state_ids:
            return False
        prefixes = tuple(p.strip().upper() for p in (self.zip_prefixes or '').split(',') if p.strip())
        if prefixes and not (partner.zip or '').upper().startswith(prefixes):
            return False
        if self.categ_ids and not self.env['product.category'].search_count(
                [('id', 'child_of', self.categ_ids.ids), ('id', 'in', products.categ_id.ids)], limit=1):
            return False
        if self.tag_ids and not (products.all_product_tag_ids & self.tag_ids):
            return False
        if self.warehouse_ids and facts['warehouse'] not in self.warehouse_ids:
            return False
        if self.team_ids and facts['team'] not in self.team_ids:
            return False
        return True

    @api.model
    def _find(self, account, facts):
        """First matching rule, in sequence order."""
        for rule in self.sudo().search([('account_id', '=', account.id)]):
            if rule._matches(facts):
                return rule
        return self.browse()
