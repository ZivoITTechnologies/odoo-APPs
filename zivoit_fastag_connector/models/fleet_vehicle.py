from odoo import api, fields, models


class FleetVehicle(models.Model):
    _inherit = 'fleet.vehicle'

    fastag_tag_ids = fields.One2many('zivoit.fastag.tag', 'vehicle_id', string='FASTags')
    fastag_analytic_id = fields.Many2one(
        'account.analytic.account', string='Toll Cost Center',
        help='Analytic account that receives the toll of this vehicle.')
    fastag_count = fields.Integer(string='Toll Transactions', compute='_compute_fastag')
    fastag_month_toll = fields.Monetary(string='Toll This Month', compute='_compute_fastag')

    def _compute_fastag(self):
        Transaction = self.env['zivoit.fastag.transaction']
        if not Transaction.has_access('read'):
            self.fastag_count = 0
            self.fastag_month_toll = 0.0
            return
        start = fields.Date.context_today(self).replace(day=1)
        mine = [('vehicle_id', 'in', self.ids)]
        counts = dict(Transaction._read_group(mine, ['vehicle_id'], ['__count']))
        tolls = dict(Transaction._read_group(
            [*mine, ('date_day', '>=', start)], ['vehicle_id'], ['expense_amount:sum']))
        for vehicle in self:
            vehicle.fastag_count = counts.get(vehicle, 0)
            vehicle.fastag_month_toll = tolls.get(vehicle, 0.0)

    @api.model_create_multi
    def create(self, vals_list):
        vehicles = super().create(vals_list)
        if any(vals.get('license_plate') for vals in vals_list):
            vehicles._adopt_fastag_transactions()
        return vehicles

    def write(self, vals):
        result = super().write(vals)
        if vals.get('license_plate'):
            self._adopt_fastag_transactions()
        return result

    def _adopt_fastag_transactions(self):
        """Attach crossings that were imported before the vehicle was registered."""
        from ..services.normalise import plate
        numbers = [plate(vehicle.license_plate) for vehicle in self if vehicle.license_plate]
        waiting = self.env['zivoit.fastag.transaction'].sudo().search([
            ('vehicle_id', '=', False), ('is_posted', '=', False), ('vehicle_number', 'in', numbers)])
        waiting._match_records()

    def action_view_fastag(self):
        self.ensure_one()
        action = self.env['ir.actions.act_window']._for_xml_id('zivoit_fastag_connector.action_fastag_transaction')
        return {**action, 'domain': [('vehicle_id', '=', self.id)], 'context': {'default_vehicle_id': self.id}}
