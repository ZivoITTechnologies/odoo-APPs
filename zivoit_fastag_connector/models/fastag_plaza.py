from collections import Counter

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError

from ..services import normalise


class FastagPlaza(models.Model):
    _name = 'zivoit.fastag.plaza'
    _description = 'Toll Plaza'
    _order = 'name'
    _rec_names_search = ['name', 'code', 'highway']

    name = fields.Char(string='Toll Plaza', required=True)
    code = fields.Char(string='Plaza Code', index=True)
    match_key = fields.Char(compute='_compute_match_key', store=True, index=True)
    aliases = fields.Text(
        string='Other Names',
        help='One name per line. Use it when a bank statement spells the plaza differently.')
    highway = fields.Char()
    state_id = fields.Many2one('res.country.state', string='State', domain="[('country_id.code', '=', 'IN')]")
    latitude = fields.Float(digits=(10, 6))
    longitude = fields.Float(digits=(10, 6))
    active = fields.Boolean(default=True)
    rate_ids = fields.One2many('zivoit.fastag.plaza.rate', 'plaza_id', string='Toll Rates')
    transaction_count = fields.Integer(compute='_compute_totals')
    toll_total = fields.Float(string='Toll Paid', compute='_compute_totals')

    @api.depends('name')
    def _compute_match_key(self):
        for plaza in self:
            plaza.match_key = normalise.plaza_key(plaza.name)

    def _compute_totals(self):
        groups = self.env['zivoit.fastag.transaction']._read_group(
            [('plaza_id', 'in', self.ids), ('type', '=', 'toll')],
            ['plaza_id'], ['__count', 'expense_amount:sum'])
        totals = {plaza.id: (count, total) for plaza, count, total in groups}
        for plaza in self:
            plaza.transaction_count, plaza.toll_total = totals.get(plaza.id, (0, 0.0))

    @api.constrains('latitude', 'longitude')
    def _check_coordinates(self):
        for plaza in self:
            if not (-90 <= plaza.latitude <= 90 and -180 <= plaza.longitude <= 180):
                raise ValidationError(_('The coordinates of %s are not valid.', plaza.name))

    @api.model
    def _index_for_matching(self):
        """Return two dictionaries: plaza id by code and plaza id by comparable name."""
        by_code, by_name = {}, {}
        for plaza in self.with_context(active_test=False).search([]):
            if plaza.code:
                by_code.setdefault(plaza.code.strip().upper(), plaza.id)
            for name in [plaza.name, *(plaza.aliases or '').splitlines()]:
                key = normalise.plaza_key(name)
                if key:
                    by_name.setdefault(key, plaza.id)
        return by_code, by_name

    def _expected_toll(self, vehicle_class, day):
        """Single-journey rate valid on a day, or 0 when no rate is known."""
        self.ensure_one()
        rates = self.rate_ids.filtered(
            lambda rate: rate.vehicle_class == vehicle_class and rate.valid_from <= day)
        return rates.sorted('valid_from')[-1:].amount

    def action_learn_rates(self):
        """Take the most frequent toll of each vehicle class as the reference rate."""
        Transaction = self.env['zivoit.fastag.transaction']
        created = 0
        today = fields.Date.context_today(self)
        for plaza in self:
            tolls = Transaction.search([
                ('plaza_id', '=', plaza.id), ('type', '=', 'toll'),
                ('date_day', '>=', fields.Date.subtract(today, days=180)),
                ('tag_id.vehicle_class', '!=', False)])
            for vehicle_class, records in tolls.grouped(lambda toll: toll.tag_id.vehicle_class).items():
                amount, seen = Counter(records.mapped('amount')).most_common(1)[0]
                known = plaza.rate_ids.filtered(lambda rate: rate.vehicle_class == vehicle_class)
                if seen < 3 or known:
                    continue
                self.env['zivoit.fastag.plaza.rate'].create({
                    'plaza_id': plaza.id, 'vehicle_class': vehicle_class, 'amount': amount,
                    'valid_from': min(records.mapped('date_day'))})
                created += 1
        message = _('%s toll rates were added from past crossings.', created) if created else _(
            'No new rate was found. A rate needs at least 3 crossings with the same amount.')
        return {'type': 'ir.actions.client', 'tag': 'display_notification', 'params': {
            'type': 'success' if created else 'warning', 'message': message,
            'next': {'type': 'ir.actions.client', 'tag': 'soft_reload'}}}

    def action_view_transactions(self):
        self.ensure_one()
        action = self.env['ir.actions.act_window']._for_xml_id('zivoit_fastag_connector.action_fastag_transaction')
        return {**action, 'domain': [('plaza_id', '=', self.id)], 'context': {}}


class FastagPlazaRate(models.Model):
    _name = 'zivoit.fastag.plaza.rate'
    _description = 'Toll Rate'
    _order = 'plaza_id, vehicle_class, valid_from desc'

    plaza_id = fields.Many2one('zivoit.fastag.plaza', required=True, ondelete='cascade', index=True)
    vehicle_class = fields.Selection(normalise.VEHICLE_CLASSES, required=True)
    amount = fields.Float(string='Single Journey', required=True, digits='Product Price')
    valid_from = fields.Date(required=True, default=fields.Date.context_today)

    _unique_rate = models.Constraint(
        'UNIQUE(plaza_id, vehicle_class, valid_from)',
        'This plaza already has a rate for the same vehicle class and date.')
    _positive_rate = models.Constraint('CHECK(amount > 0)', 'The toll rate must be greater than zero.')
