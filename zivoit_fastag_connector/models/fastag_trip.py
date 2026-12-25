from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError


class FastagTrip(models.Model):
    _name = 'zivoit.fastag.trip'
    _description = 'Trip'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _order = 'date_start desc, id desc'
    _check_company_auto = True

    name = fields.Char(string='Trip', default=lambda self: _('New'), readonly=True, copy=False)
    reference = fields.Char(string='LR / Consignment No.', copy=False, tracking=True)
    company_id = fields.Many2one('res.company', required=True, default=lambda self: self.env.company, index=True)
    currency_id = fields.Many2one(related='company_id.currency_id')
    vehicle_id = fields.Many2one(
        'fleet.vehicle', required=True, index=True, tracking=True, check_company=True)
    vehicle_number = fields.Char(related='vehicle_id.license_plate', string='Vehicle No.')
    driver_id = fields.Many2one(
        'res.partner', string='Driver', compute='_compute_driver_id', store=True, readonly=False, tracking=True)
    partner_id = fields.Many2one('res.partner', string='Customer', tracking=True)
    origin = fields.Char(required=True)
    destination = fields.Char(required=True)
    date_start = fields.Datetime(string='Departure', required=True, default=fields.Datetime.now, tracking=True)
    date_end = fields.Datetime(string='Arrival', tracking=True, copy=False)
    state = fields.Selection([
        ('planned', 'Planned'),
        ('running', 'On the Road'),
        ('done', 'Completed'),
        ('cancelled', 'Cancelled'),
    ], default='planned', required=True, tracking=True, copy=False)
    transaction_ids = fields.One2many('zivoit.fastag.transaction', 'trip_id', string='Toll Transactions')
    toll_count = fields.Integer(compute='_compute_toll', store=True)
    toll_total = fields.Monetary(string='Toll Cost', compute='_compute_toll', store=True)
    toll_budget = fields.Monetary(string='Toll Budget', tracking=True)
    toll_variance = fields.Monetary(
        string='Over Budget', compute='_compute_toll', store=True,
        help='Toll cost above the budget. A negative amount means the trip is below budget.')
    toll_billable = fields.Monetary(
        string='Billable Toll', compute='_compute_toll', store=True,
        help='Toll cost without the amounts that are still under review or in dispute.')
    rebill = fields.Boolean(string='Bill Toll to Customer', default=False)
    markup = fields.Float(string='Markup (%)')
    invoice_id = fields.Many2one('account.move', string='Customer Invoice', readonly=True, copy=False)
    invoice_state = fields.Selection(related='invoice_id.state', string='Invoice Status')
    note = fields.Text()

    _positive_markup = models.Constraint('CHECK(markup >= 0)', 'The markup cannot be negative.')

    @api.depends('vehicle_id')
    def _compute_driver_id(self):
        for trip in self:
            trip.driver_id = trip.vehicle_id.driver_id

    @api.depends('transaction_ids.expense_amount', 'transaction_ids.type', 'transaction_ids.amount_at_risk',
                 'transaction_ids.review_state', 'toll_budget')
    def _compute_toll(self):
        for trip in self:
            trip.toll_total = sum(trip.transaction_ids.mapped('expense_amount'))
            questioned = trip.transaction_ids.filtered(lambda line: line.review_state in ('to_review', 'disputed'))
            trip.toll_billable = max(trip.toll_total - sum(questioned.mapped('amount_at_risk')), 0.0)
            trip.toll_count = len(trip.transaction_ids.filtered(lambda line: line.type == 'toll'))
            trip.toll_variance = trip.toll_total - trip.toll_budget if trip.toll_budget else 0.0

    @api.constrains('date_start', 'date_end', 'vehicle_id', 'state')
    def _check_dates(self):
        for trip in self:
            if trip.date_end and trip.date_end < trip.date_start:
                raise ValidationError(_('The arrival must be after the departure.'))
            if trip.state not in ('running', 'done'):
                continue
            domain = [
                ('id', '!=', trip.id), ('vehicle_id', '=', trip.vehicle_id.id),
                ('state', 'in', ('running', 'done')),
                '|', ('date_end', '=', False), ('date_end', '>', trip.date_start)]
            if trip.date_end:
                domain.append(('date_start', '<', trip.date_end))
            other = self.search(domain, limit=1)
            if other:
                raise ValidationError(_(
                    '%(vehicle)s is already on trip %(trip)s in this period. Complete that trip first.',
                    vehicle=trip.vehicle_id.license_plate or trip.vehicle_id.name, trip=other.name))

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get('name', _('New')) == _('New'):
                company = vals.get('company_id') or self.env.company.id
                vals['name'] = self.env['ir.sequence'].with_company(company).next_by_code(
                    'zivoit.fastag.trip') or _('New')
        trips = super().create(vals_list)
        trips._collect_tolls()
        return trips

    def write(self, vals):
        result = super().write(vals)
        if {'vehicle_id', 'date_start', 'date_end', 'state'} & set(vals):
            self._collect_tolls()
        return result

    def _collect_tolls(self):
        """Attach the crossings made by the vehicle between departure and arrival."""
        Transaction = self.env['zivoit.fastag.transaction']
        for trip in self:
            if trip.invoice_id and trip.invoice_id.state != 'cancel':
                continue
            in_trip = Transaction.browse()
            if trip.state in ('running', 'done'):
                domain = [
                    ('company_id', '=', trip.company_id.id), ('vehicle_id', '=', trip.vehicle_id.id),
                    ('type', 'in', ('toll', 'parking')), ('date', '>=', trip.date_start),
                    ('trip_id', 'in', (False, trip.id))]
                if trip.date_end:
                    domain.append(('date', '<=', trip.date_end))
                in_trip = Transaction.search(domain)
                # A refund follows the crossing it reverses, whatever its own date is.
                in_trip |= in_trip.reversal_ids
            dropped = trip.transaction_ids - in_trip
            dropped.trip_id = False
            in_trip.filtered(lambda line, trip=trip: line.trip_id != trip).trip_id = trip
            (in_trip | dropped)._run_checks()

    def action_start(self):
        for trip in self:
            trip.write({'state': 'running'})

    def action_done(self):
        now = fields.Datetime.now()
        for trip in self:
            trip.write({'state': 'done', 'date_end': trip.date_end or max(now, trip.date_start)})

    def action_cancel(self):
        if any(trip.invoice_id and trip.invoice_id.state != 'cancel' for trip in self):
            raise UserError(_('Cancel the customer invoice before you cancel the trip.'))
        self.write({'state': 'cancelled'})

    def action_reset(self):
        if any(trip.invoice_id and trip.invoice_id.state != 'cancel' for trip in self):
            raise UserError(_('Cancel the customer invoice before you reopen the trip.'))
        self.write({'state': 'planned'})

    def action_create_invoice(self):
        self.ensure_one()
        if self.state != 'done':
            raise UserError(_('Complete the trip before you bill its toll.'))
        if not self.partner_id:
            raise UserError(_('Set the customer of the trip first.'))
        if self.invoice_id and self.invoice_id.state != 'cancel':
            raise UserError(_('This trip is already invoiced.'))
        amount = self.currency_id.round(self.toll_billable * (1 + self.markup / 100))
        if amount <= 0:
            raise UserError(_('There is no toll to bill on this trip.'))
        product = self.env.ref('zivoit_fastag_connector.product_toll')
        description = _(
            'Toll charges %(origin)s to %(destination)s, vehicle %(vehicle)s, %(count)s crossings',
            origin=self.origin, destination=self.destination,
            vehicle=self.vehicle_id.license_plate or '', count=self.toll_count)
        self.invoice_id = self.env['account.move'].with_company(self.company_id).create({
            'move_type': 'out_invoice',
            'partner_id': self.partner_id.id,
            'company_id': self.company_id.id,
            'currency_id': self.currency_id.id,
            'ref': self.reference or self.name,
            'invoice_origin': self.name,
            'invoice_line_ids': [(0, 0, {
                'product_id': product.id, 'name': description, 'quantity': 1, 'price_unit': amount})],
        })
        return self.action_view_invoice()

    def action_view_invoice(self):
        self.ensure_one()
        return {'type': 'ir.actions.act_window', 'res_model': 'account.move', 'view_mode': 'form',
                'res_id': self.invoice_id.id}

    def action_view_tolls(self):
        self.ensure_one()
        action = self.env['ir.actions.act_window']._for_xml_id('zivoit_fastag_connector.action_fastag_transaction')
        return {**action, 'domain': [('trip_id', '=', self.id)], 'context': {}}

    @api.ondelete(at_uninstall=False)
    def _unlink_except_invoiced(self):
        if any(trip.invoice_id and trip.invoice_id.state != 'cancel' for trip in self):
            raise UserError(_('An invoiced trip cannot be deleted.'))
