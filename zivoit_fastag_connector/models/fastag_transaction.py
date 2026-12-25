from datetime import timedelta

import pytz

from odoo import _, api, fields, models
from odoo.exceptions import UserError
from odoo.tools import float_compare

from ..services import normalise

EXPENSE_TYPES = ('toll', 'parking', 'fee')


class FastagTransaction(models.Model):
    _name = 'zivoit.fastag.transaction'
    _description = 'FASTag Transaction'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _order = 'date desc, id desc'
    _rec_name = 'reference'
    _rec_names_search = ['reference', 'vehicle_number', 'plaza_id.name']
    _check_company_auto = True

    reference = fields.Char(string='Transaction Reference', required=True, copy=False, index=True)
    account_id = fields.Many2one(
        'zivoit.fastag.account', string='FASTag Account', required=True, ondelete='restrict', index=True)
    company_id = fields.Many2one(related='account_id.company_id', store=True, index=True)
    currency_id = fields.Many2one(related='account_id.currency_id', store=True)
    log_id = fields.Many2one('zivoit.fastag.sync.log', string='Import', ondelete='set null', index=True, copy=False)
    date = fields.Datetime(string='Date and Time', required=True, default=fields.Datetime.now, index=True)
    date_day = fields.Date(string='Day', compute='_compute_date_day', store=True, index=True)
    type = fields.Selection([
        ('toll', 'Toll'),
        ('parking', 'Parking'),
        ('fee', 'Issuer Fee'),
        ('refund', 'Refund'),
        ('recharge', 'Recharge'),
    ], default='toll', required=True, index=True)
    amount = fields.Monetary(required=True)
    expense_amount = fields.Monetary(
        string='Net Cost', compute='_compute_amounts', store=True,
        help='Tolls, parking and fees are positive. Refunds are negative. Recharges are zero.')
    wallet_amount = fields.Monetary(
        string='Wallet Movement', compute='_compute_amounts', store=True)
    closing_balance = fields.Monetary()
    has_closing_balance = fields.Boolean()
    provider_status = fields.Char(string='Provider Status')

    tag_id = fields.Many2one('zivoit.fastag.tag', string='FASTag', index=True, check_company=True)
    tag_number = fields.Char(help='Tag number sent by the provider.')
    vehicle_id = fields.Many2one('fleet.vehicle', string='Vehicle', index=True, check_company=True)
    vehicle_number = fields.Char(help='Registration number sent by the provider.')
    driver_id = fields.Many2one('res.partner', string='Driver', index=True)
    plaza_id = fields.Many2one('zivoit.fastag.plaza', string='Toll Plaza', index=True, ondelete='restrict')
    lane = fields.Char()
    charged_class = fields.Selection(normalise.VEHICLE_CLASSES, string='Class Charged')
    trip_id = fields.Many2one('zivoit.fastag.trip', string='Trip', index=True, ondelete='set null', check_company=True)

    alert_ids = fields.Many2many('zivoit.fastag.alert.type', string='Alerts', copy=False, readonly=True)
    alert_note = fields.Text(string='Alert Details', copy=False, readonly=True)
    review_state = fields.Selection([
        ('none', 'Nothing to Review'),
        ('to_review', 'To Review'),
        ('disputed', 'Disputed'),
        ('cleared', 'Cleared'),
    ], default='none', required=True, copy=False, index=True, tracking=True)
    amount_at_risk = fields.Monetary(
        string='Amount in Question', copy=False, readonly=True,
        help='Part of the toll that looks wrong and can be claimed back.')
    duplicate_of_id = fields.Many2one(
        'zivoit.fastag.transaction', string='Same Crossing As', copy=False, readonly=True, ondelete='set null',
        index='btree_not_null')
    reversal_of_id = fields.Many2one(
        'zivoit.fastag.transaction', string='Refund Of', copy=False, ondelete='set null', index='btree_not_null')
    reversal_ids = fields.One2many('zivoit.fastag.transaction', 'reversal_of_id', string='Refunds')
    dispute_ids = fields.One2many('zivoit.fastag.dispute', 'transaction_id', string='Disputes')

    service_log_id = fields.Many2one(
        'fleet.vehicle.log.services', string='Fleet Cost', copy=False, readonly=True, ondelete='set null',
        index='btree_not_null')
    move_id = fields.Many2one(
        'account.move', string='Journal Entry', copy=False, readonly=True, ondelete='set null', index='btree_not_null')
    is_posted = fields.Boolean(string='In Accounting', compute='_compute_is_posted', store=True)

    _unique_reference = models.Constraint(
        'UNIQUE(account_id, reference)', 'This transaction reference already exists on the FASTag account.')
    _positive_amount = models.Constraint('CHECK(amount >= 0)', 'The amount cannot be negative.')

    # ------------------------------------------------------------------
    # Computed fields
    # ------------------------------------------------------------------
    @api.depends('date', 'account_id.tz')
    def _compute_date_day(self):
        for line in self:
            if not line.date:
                line.date_day = False
                continue
            zone = pytz.timezone(line.account_id.tz or 'Asia/Kolkata')
            line.date_day = pytz.utc.localize(line.date).astimezone(zone).date()

    @api.depends('amount', 'type')
    def _compute_amounts(self):
        for line in self:
            cost = line.type in EXPENSE_TYPES
            line.expense_amount = line.amount if cost else -line.amount if line.type == 'refund' else 0.0
            line.wallet_amount = -line.amount if cost else line.amount

    @api.depends('move_id', 'move_id.state')
    def _compute_is_posted(self):
        for line in self:
            line.is_posted = bool(line.move_id) and line.move_id.state != 'cancel'

    # ------------------------------------------------------------------
    # Create, write, delete
    # ------------------------------------------------------------------
    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get('tag_id') and not vals.get('vehicle_id'):
                vals['vehicle_id'] = self.env['zivoit.fastag.tag'].browse(vals['tag_id']).vehicle_id.id
        lines = super().create(vals_list)
        lines._match_records()
        lines._apply_balances()
        lines._link_refunds()
        return lines

    def write(self, vals):
        guarded = {'amount', 'type', 'date', 'account_id', 'vehicle_id'} & set(vals)
        if guarded and any(line.is_posted for line in self):
            raise UserError(_(
                'This transaction is already in accounting. Cancel the journal entry before you change it.'))
        cost_fields = {'amount', 'type', 'date', 'account_id', 'vehicle_id'} & set(vals)
        wallets = (self.account_id, self.tag_id) if cost_fields or 'tag_id' in vals else None
        previous = self._service_groups() if cost_fields else set()
        if 'tag_id' in vals and 'vehicle_id' not in vals and vals['tag_id']:
            vehicle = self.env['zivoit.fastag.tag'].browse(vals['tag_id']).vehicle_id
            if vehicle:
                vals = {**vals, 'vehicle_id': vehicle.id}
                previous = self._service_groups()
        result = super().write(vals)
        if cost_fields or 'tag_id' in vals:
            self._update_service_logs(previous)
        if wallets:
            self._apply_balances(wallets[0] | self.account_id, wallets[1] | self.tag_id)
        if {'amount', 'type', 'date', 'vehicle_id', 'tag_id', 'plaza_id', 'charged_class'} & set(vals):
            self._run_checks()
        return result

    @api.ondelete(at_uninstall=False)
    def _unlink_except_posted(self):
        if any(line.is_posted for line in self):
            raise UserError(_('A transaction that is in accounting cannot be deleted.'))

    def unlink(self):
        groups = self._service_groups()
        logs = self.service_log_id
        accounts, tags = self.account_id, self.tag_id
        twins = self.search([('duplicate_of_id', 'in', self.ids), ('id', 'not in', self.ids)])
        result = super().unlink()
        twins._run_checks()
        self.browse()._update_service_logs(groups, logs)
        self.browse()._apply_balances(accounts, tags)
        return result

    # ------------------------------------------------------------------
    # Matching with fleet, driver and trip
    # ------------------------------------------------------------------
    def _match_records(self):
        """Find tag, vehicle, driver and trip, then refresh costs and alerts."""
        if not self:
            return
        Vehicle = self.env['fleet.vehicle'].with_context(active_test=False)
        Tag = self.env['zivoit.fastag.tag'].with_context(active_test=False)
        for company, lines in self.grouped('company_id').items():
            numbers = {(line.tag_number or '').strip().upper() for line in lines} - {''}
            tags = {tag.name: tag for tag in Tag.search(
                [('company_id', '=', company.id), ('name', 'in', list(numbers))])}
            vehicles = {}
            if any(line.vehicle_number and not line.vehicle_id for line in lines):
                for vehicle in Vehicle.search([
                        ('license_plate', '!=', False), ('company_id', 'in', (False, company.id))],
                        order='active desc, id'):
                    vehicles.setdefault(normalise.plate(vehicle.license_plate), vehicle)
            for line in lines:
                values = {}
                tag = line.tag_id or tags.get((line.tag_number or '').strip().upper(), Tag)
                vehicle = line.vehicle_id or tag.vehicle_id or vehicles.get(
                    normalise.plate(line.vehicle_number), Vehicle)
                if not tag and vehicle:
                    tag = vehicle.fastag_tag_ids.filtered(
                        lambda item, line=line: item.account_id == line.account_id and item.status != 'closed')[:1]
                if tag and tag != line.tag_id:
                    values['tag_id'] = tag.id
                if vehicle and vehicle != line.vehicle_id:
                    values['vehicle_id'] = vehicle.id
                if vehicle and not line.driver_id:
                    values['driver_id'] = line._driver_on_day(vehicle).id
                if values:
                    super(FastagTransaction, line).write(values)
        self._match_trips()
        self._update_service_logs()
        (self | self._later_crossings())._run_checks()

    def _later_crossings(self):
        """Known tolls that follow these ones: a late row can explain why they look wrong."""
        tolls = self.filtered(lambda line: line.type == 'toll' and line.vehicle_id)
        if not tolls:
            return self.browse()
        dates = tolls.mapped('date')
        return self.search([
            ('id', 'not in', self.ids), ('company_id', 'in', tolls.company_id.ids), ('type', '=', 'toll'),
            ('vehicle_id', 'in', tolls.vehicle_id.ids), ('date', '>=', min(dates)),
            ('date', '<=', max(dates) + timedelta(hours=12))])

    def _driver_on_day(self, vehicle):
        """Driver assigned to the vehicle on the day of the crossing."""
        self.ensure_one()
        day = self.date_day
        history = vehicle.log_drivers.filtered(
            lambda log: log.date_start and log.date_start <= day and (not log.date_end or log.date_end >= day))
        return history.sorted('date_start')[-1:].driver_id or vehicle.driver_id

    def _match_trips(self):
        lines = self.filtered(lambda line: line.vehicle_id and not line.trip_id and line.type in ('toll', 'parking'))
        if not lines:
            return
        trips = self.env['zivoit.fastag.trip'].search([
            ('vehicle_id', 'in', lines.vehicle_id.ids), ('state', 'in', ('running', 'done')),
            ('date_start', '<=', max(lines.mapped('date'))),
            '|', ('date_end', '=', False), ('date_end', '>=', min(lines.mapped('date')))])
        trips = trips.filtered(lambda trip: not trip.invoice_id or trip.invoice_id.state == 'cancel')
        by_vehicle = trips.grouped('vehicle_id')
        for line in lines:
            for trip in by_vehicle.get(line.vehicle_id, ()):
                if trip.company_id == line.company_id and trip.date_start <= line.date and (
                        not trip.date_end or line.date <= trip.date_end):
                    line.trip_id = trip
                    break

    def action_rematch(self):
        """Search vehicle, tag and trip again for transactions that were not recognised."""
        lines = self.filtered(lambda line: not line.is_posted)
        lines._match_records()
        lines._link_refunds()
        found = len(lines.filtered('vehicle_id'))
        return {'type': 'ir.actions.client', 'tag': 'display_notification', 'params': {
            'type': 'success' if found == len(lines) else 'warning',
            'message': _('%(found)s of %(total)s transactions have a vehicle.', found=found, total=len(lines)),
            'next': {'type': 'ir.actions.client', 'tag': 'soft_reload'}}}

    # ------------------------------------------------------------------
    # Wallet balance
    # ------------------------------------------------------------------
    def _apply_balances(self, accounts=None, tags=None):
        accounts = (accounts or self.account_id).filtered(lambda account: account.balance_mode == 'account')
        tags = (tags or self.tag_id).filtered(lambda tag: tag.account_id.balance_mode == 'tag')
        accounts._follow_transactions()
        tags._follow_transactions()

    # ------------------------------------------------------------------
    # Refunds
    # ------------------------------------------------------------------
    def _link_refunds(self):
        """Link a refund to the open dispute or flagged crossing that it pays back."""
        for refund in self.filtered(lambda line: line.type == 'refund' and not line.reversal_of_id):
            if not refund.vehicle_id:
                continue
            disputes = self.env['zivoit.fastag.dispute'].search([
                ('state', '=', 'raised'), ('company_id', '=', refund.company_id.id),
                ('transaction_id.account_id', '=', refund.account_id.id),
                ('transaction_id.vehicle_id', '=', refund.vehicle_id.id),
                ('transaction_id.date', '<=', refund.date)], order='date_raised, id')
            dispute = disputes.filtered(lambda item, refund=refund: not refund.currency_id.compare_amounts(
                item.amount_claimed, refund.amount))[:1]
            if dispute:
                refund.reversal_of_id = dispute.transaction_id
                dispute._mark_refunded(refund)
                continue
            flagged = self.search([
                ('account_id', '=', refund.account_id.id), ('vehicle_id', '=', refund.vehicle_id.id),
                ('type', '=', 'toll'), ('review_state', '=', 'to_review'), ('date', '<=', refund.date),
                ('reversal_ids', '=', False), ('amount_at_risk', '>', 0)], order='date desc, id desc')
            refund.reversal_of_id = flagged.filtered(
                lambda item, refund=refund: not refund.currency_id.compare_amounts(
                    item.amount_at_risk, refund.amount))[:1]
        originals = self.reversal_of_id
        for refund in self.filtered('reversal_of_id'):
            trip = refund.reversal_of_id.trip_id
            if trip and not (trip.invoice_id and trip.invoice_id.state != 'cancel'):
                refund.trip_id = trip
        originals._run_checks()

    # ------------------------------------------------------------------
    # Alerts
    # ------------------------------------------------------------------
    def _run_checks(self):
        """Compute the alerts of each transaction. Decisions taken by a person are kept."""
        types = {item.code: item for item in self.env['zivoit.fastag.alert.type'].search([])}
        nothing = self.env['zivoit.fastag.alert.type']
        for company, lines in self.grouped('company_id').items():
            window = timedelta(minutes=company.fastag_duplicate_minutes)
            neighbours = lines._neighbours(max(window, timedelta(hours=12)))
            # Oldest first: a crossing is not compared with one that already looks impossible.
            for line in lines.sorted(lambda item: (item.date, item.id)):
                found = line._find_alerts(company, neighbours.get(line._vehicle_key(), []), window)
                alerts = nothing.union(*[types[code] for code, *_rest in found if code in types])
                values = {}
                note = '\n'.join(item[1] for item in found) or False
                risk = min(line.amount, max([item[2] for item in found], default=0.0))
                duplicate = next((item[3] for item in found if item[0] == 'duplicate'), self.browse())
                if line.alert_ids != alerts:
                    values['alert_ids'] = [(6, 0, alerts.ids)]
                if (line.alert_note or False) != note:
                    values['alert_note'] = note
                if line.currency_id.compare_amounts(line.amount_at_risk, risk):
                    values['amount_at_risk'] = risk
                if line.duplicate_of_id != duplicate:
                    values['duplicate_of_id'] = duplicate.id
                if line.review_state in ('none', 'to_review'):
                    state = 'to_review' if found else 'none'
                    if line.review_state != state:
                        values['review_state'] = state
                if values:
                    super(FastagTransaction, line).write(values)

    def _vehicle_key(self):
        self.ensure_one()
        return self.vehicle_id.id or normalise.plate(self.vehicle_number) or self.tag_number or False

    def _neighbours(self, span):
        """Tolls around these ones, by vehicle, sorted by date."""
        tolls = self.filtered(lambda line: line.type == 'toll' and line._vehicle_key())
        if not tolls:
            return {}
        numbers = [number for number in tolls.mapped('vehicle_number') if number]
        tags = [number for number in tolls.mapped('tag_number') if number]
        around = self.search([
            ('company_id', 'in', tolls.company_id.ids), ('type', '=', 'toll'),
            ('date', '>=', min(tolls.mapped('date')) - span), ('date', '<=', max(tolls.mapped('date')) + span),
            '|', '|', ('vehicle_id', 'in', tolls.vehicle_id.ids),
            ('vehicle_number', 'in', numbers), ('tag_number', 'in', tags)], order='date, id')
        result = {}
        for line in around:
            result.setdefault(line._vehicle_key(), []).append(line)
        return result

    def _find_alerts(self, company, neighbours, window):
        """Return a list of (code, explanation, amount in question, related transaction)."""
        self.ensure_one()
        found = []
        if self.type not in ('toll', 'parking'):
            return found
        # A crossing that was paid back completely needs no attention.
        if self.currency_id.compare_amounts(sum(self.reversal_ids.mapped('amount')), self.amount) >= 0 and self.amount:
            return found
        money = self.currency_id.format
        nobody = self.browse()
        if not self.vehicle_id:
            found.append(('unmatched', _('No vehicle in the fleet matches %s.',
                                         self.vehicle_number or self.tag_number or _('this row')), 0.0, nobody))
        if self.type == 'toll' and self.plaza_id:
            before = [line for line in neighbours if (line.date, line.id) < (self.date, self.id)]
            twin = next((line for line in reversed(before)
                         if line.plaza_id == self.plaza_id and self.date - line.date <= window
                         and not self.currency_id.compare_amounts(line.amount, self.amount)
                         and not line.reversal_ids), None)
            if twin:
                minutes = round((self.date - twin.date).total_seconds() / 60)
                found.append(('duplicate', _(
                    'Charged twice at %(plaza)s: the same amount was deducted %(minutes)s min earlier '
                    '(%(reference)s).', plaza=self.plaza_id.name, minutes=minutes, reference=twin.reference),
                    self.amount, twin))
            else:
                found += self._find_rate_alerts(company, money)
                speed = self._find_speed_alert(company, before)
                if speed:
                    found.append(speed)
        if company.fastag_flag_off_trip and self.type == 'toll' and self.vehicle_id and not self.trip_id:
            found.append(('off_trip', _('The vehicle was not on a trip at this time.'), 0.0, nobody))
        return found

    def _find_rate_alerts(self, company, money):
        found = []
        nobody = self.browse()
        tag_class = self.tag_id.vehicle_class
        expected = self.plaza_id._expected_toll(tag_class, self.date_day) if tag_class else 0.0
        excess = self.amount - expected if expected else 0.0
        over = expected and float_compare(
            self.amount, expected * (1 + company.fastag_tolerance / 100), precision_digits=2) > 0
        labels = dict(normalise.VEHICLE_CLASSES)
        if tag_class and self.charged_class and tag_class != self.charged_class:
            found.append(('class', _(
                'Charged as %(charged)s but the tag is %(expected)s.',
                charged=labels[self.charged_class], expected=labels[tag_class]),
                max(excess, 0.0), nobody))
        if over:
            found.append(('overcharge', _(
                'The toll is %(amount)s, the known rate is %(expected)s.',
                amount=money(self.amount), expected=money(expected)), excess, nobody))
        return found

    def _find_speed_alert(self, company, before):
        """Two crossings too far apart for the time between them: cloned tag or wrong vehicle."""
        last = next((line for line in reversed(before)
                     if line.plaza_id != self.plaza_id and line.plaza_id.latitude and line.plaza_id.longitude
                     and 'speed' not in line.alert_ids.mapped('code')), None)
        if not last or not self.plaza_id.latitude or not self.plaza_id.longitude or not company.fastag_max_speed:
            return None
        distance = normalise.distance_km(
            last.plaza_id.latitude, last.plaza_id.longitude, self.plaza_id.latitude, self.plaza_id.longitude)
        hours = (self.date - last.date).total_seconds() / 3600
        if distance < 20 or hours > 12 or distance <= company.fastag_max_speed * hours:
            return None
        return ('speed', _(
            '%(distance)s km from %(plaza)s in %(minutes)s min. The tag may be cloned or fitted on '
            'another vehicle.', distance=round(distance), plaza=last.plaza_id.name, minutes=round(hours * 60)),
            self.amount, self.browse())

    def action_clear(self):
        self.filtered(lambda line: line.review_state == 'to_review').review_state = 'cleared'

    def action_reopen(self):
        lines = self.filtered(lambda line: line.review_state == 'cleared')
        lines.review_state = 'none'
        lines._run_checks()

    def action_dispute(self):
        """Open a dispute for each selected toll, prefilled from its alert."""
        Dispute = self.env['zivoit.fastag.dispute']
        disputes = Dispute.browse()
        for line in self:
            if line.type not in ('toll', 'parking'):
                raise UserError(_('Only a toll or a parking charge can be disputed.'))
            current = line.dispute_ids.filtered(lambda item: item.state in ('draft', 'raised'))[:1]
            disputes |= current or Dispute.create({'transaction_id': line.id})
        action = {'type': 'ir.actions.act_window', 'name': _('Disputes'), 'res_model': 'zivoit.fastag.dispute'}
        if len(disputes) == 1:
            return {**action, 'view_mode': 'form', 'res_id': disputes.id}
        return {**action, 'view_mode': 'list,form', 'domain': [('id', 'in', disputes.ids)]}

    # ------------------------------------------------------------------
    # Fleet costs
    # ------------------------------------------------------------------
    def _service_groups(self):
        return {(line.account_id, line.vehicle_id, line.date_day) for line in self if line.vehicle_id}

    def _update_service_logs(self, extra_groups=(), old_logs=None):
        """Keep one Fleet service per vehicle and day, or one per transaction."""
        Service = self.env['fleet.vehicle.log.services'].sudo().with_context(tracking_disable=True)
        toll_type = self.env.ref('zivoit_fastag_connector.service_type_toll', raise_if_not_found=False)
        old_logs = (old_logs or Service.browse()).sudo().exists()
        if not toll_type:
            return
        for account, vehicle, day in self._service_groups() | set(extra_groups):
            lines = self.sudo().search([
                ('account_id', '=', account.id), ('vehicle_id', '=', vehicle.id), ('date_day', '=', day),
                ('type', '!=', 'recharge')])
            old_logs |= lines.service_log_id
            if account.service_log_mode == 'none':
                lines.service_log_id = False
                continue
            batches = [lines] if account.service_log_mode == 'day' else list(lines)
            free = lines.service_log_id.filtered(lambda log: log.vehicle_id == vehicle and log.date == day)
            for batch in batches:
                if not batch:
                    continue
                total = sum(batch.mapped('expense_amount'))
                plazas = ', '.join(dict.fromkeys(name for name in batch.mapped('plaza_id.name') if name))
                values = {
                    'vehicle_id': vehicle.id, 'date': day, 'amount': total, 'state': 'done',
                    'service_type_id': toll_type.id, 'company_id': account.company_id.id,
                    'vendor_id': account.issuer_id.id,
                    'purchaser_id': batch.driver_id[:1].id or vehicle.driver_id.id,
                    'description': (_('FASTag: %s', plazas) if plazas else _('FASTag'))[:250],
                }
                log = batch.service_log_id.filtered(lambda item: item in free)[:1]
                if log:
                    free -= log
                    changed = {key: value for key, value in values.items()
                               if (log[key].id if key.endswith('_id') else log[key]) != value}
                    if changed:
                        log.write(changed)
                else:
                    log = Service.create(values)
                batch.filtered(lambda line, log=log: line.service_log_id != log).service_log_id = log
        if old_logs:
            used = self.sudo().search([('service_log_id', 'in', old_logs.ids)]).service_log_id
            (old_logs - used).unlink()

    # ------------------------------------------------------------------
    # Accounting
    # ------------------------------------------------------------------
    @api.model
    def _to_post_domain(self):
        return [('is_posted', '=', False), ('amount', '>', 0)]

    def action_post_entries(self):
        moves = self._post_entries()
        if not moves:
            raise UserError(_('Every selected transaction is already in accounting.'))
        return {
            'type': 'ir.actions.act_window', 'name': _('Journal Entries'), 'res_model': 'account.move',
            'view_mode': 'list,form' if len(moves) > 1 else 'form',
            'res_id': moves.id if len(moves) == 1 else False, 'domain': [('id', 'in', moves.ids)]}

    def _post_entries(self):
        """Create one journal entry per FASTag account and period."""
        moves = self.env['account.move']
        lines = self.filtered(lambda line: not line.is_posted and line.amount)
        for account, batch in lines.sorted('date').grouped('account_id').items():
            account._check_accounting_setup()
            if account.entry_period == 'month':
                periods = batch.grouped(lambda line: line.date_day.replace(day=1))
            else:
                periods = batch.grouped('date_day')
            for records in periods.values():
                moves |= records._create_entry(account)
        return moves

    def _create_entry(self, account):
        items = []

        def add(record, label, amount, **extra):
            amount = account.currency_id.round(amount)
            if amount:
                items.append((0, 0, {
                    'account_id': record.id, 'name': label, 'debit': max(amount, 0.0),
                    'credit': max(-amount, 0.0), 'partner_id': account.issuer_id.id, **extra}))

        costs = self.filtered(lambda line: line.type != 'recharge')
        for vehicle, lines in costs.grouped('vehicle_id').items():
            extra = {'vehicle_id': vehicle.id}
            if vehicle.fastag_analytic_id:
                extra['analytic_distribution'] = {str(vehicle.fastag_analytic_id.id): 100}
            add(account.expense_account_id,
                _('Toll %(vehicle)s, %(count)s transactions',
                  vehicle=vehicle.license_plate or _('unknown vehicle'), count=len(lines)),
                sum(lines.mapped('expense_amount')), **extra)
        recharges = self - costs
        add(account.recharge_account_id, _('FASTag recharge'), -sum(recharges.mapped('amount')))
        add(account.wallet_account_id, _('FASTag wallet %s', account.name), sum(self.mapped('wallet_amount')))
        if not items:
            # Tolls and refunds of the period cancel out: keep a trace without amounts.
            items = [(0, 0, {'account_id': account.wallet_account_id.id, 'name': _('No net movement')})]
        days = self.mapped('date_day')
        reference = _('FASTag %(account)s %(start)s', account=account.name, start=min(days))
        if max(days) != min(days):
            reference = _('FASTag %(account)s %(start)s to %(end)s', account=account.name,
                          start=min(days), end=max(days))
        move = self.env['account.move'].with_company(account.company_id).create({
            'move_type': 'entry', 'journal_id': account.journal_id.id, 'date': max(days),
            'ref': reference, 'line_ids': items})
        self.move_id = move
        move.action_post()
        return move
