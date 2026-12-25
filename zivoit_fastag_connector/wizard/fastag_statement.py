from odoo import _, fields, models
from odoo.exceptions import UserError


class FastagStatement(models.TransientModel):
    _name = 'zivoit.fastag.statement'
    _description = 'Vehicle Toll Statement'

    date_from = fields.Date(
        required=True, default=lambda self: fields.Date.context_today(self).replace(day=1))
    date_to = fields.Date(required=True, default=fields.Date.context_today)
    company_id = fields.Many2one('res.company', required=True, default=lambda self: self.env.company)
    currency_id = fields.Many2one(related='company_id.currency_id')
    vehicle_ids = fields.Many2many('fleet.vehicle', string='Vehicles', help='Leave empty for all vehicles.')
    account_ids = fields.Many2many('zivoit.fastag.account', string='FASTag Accounts',
                                   help='Leave empty for all accounts.')
    show_lines = fields.Boolean(string='Show Every Crossing', default=True)

    def action_print(self):
        self.ensure_one()
        if self.date_from > self.date_to:
            raise UserError(_('The start date must be before the end date.'))
        if not self._lines():
            raise UserError(_('There are no toll transactions in this period.'))
        return self.env.ref('zivoit_fastag_connector.action_report_statement').report_action(self)

    def _lines(self):
        domain = [('company_id', '=', self.company_id.id), ('type', '!=', 'recharge'),
                  ('date_day', '>=', self.date_from), ('date_day', '<=', self.date_to)]
        if self.vehicle_ids:
            domain.append(('vehicle_id', 'in', self.vehicle_ids.ids))
        if self.account_ids:
            domain.append(('account_id', 'in', self.account_ids.ids))
        return self.env['zivoit.fastag.transaction'].search(domain, order='date, id')

    def _sections(self):
        """One section per vehicle for the PDF, highest cost first."""
        sections = []
        for vehicle, lines in self._lines().grouped('vehicle_id').items():
            sections.append({
                'vehicle': vehicle, 'lines': lines,
                'crossings': len(lines.filtered(lambda line: line.type == 'toll')),
                'tolls': sum(lines.filtered(lambda line: line.type != 'refund').mapped('amount')),
                'refunds': sum(lines.filtered(lambda line: line.type == 'refund').mapped('amount')),
                'total': sum(lines.mapped('expense_amount'))})
        return sorted(sections, key=lambda section: -section['total'])
