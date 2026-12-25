from odoo import _, api, fields, models

from ..services import normalise


class FastagTag(models.Model):
    _name = 'zivoit.fastag.tag'
    _description = 'FASTag'
    _inherit = ['mail.thread', 'zivoit.fastag.wallet']
    _order = 'vehicle_id, id'
    _rec_names_search = ['name', 'vehicle_id.license_plate']

    name = fields.Char(string='Tag Number', required=True, copy=False, tracking=True)
    account_id = fields.Many2one(
        'zivoit.fastag.account', string='FASTag Account', required=True, ondelete='restrict',
        index=True, tracking=True)
    company_id = fields.Many2one(related='account_id.company_id', store=True, index=True)
    currency_id = fields.Many2one(related='account_id.currency_id')
    vehicle_id = fields.Many2one(
        'fleet.vehicle', string='Vehicle', index=True, tracking=True, check_company=True)
    _check_company_auto = True
    vehicle_number = fields.Char(related='vehicle_id.license_plate', string='Vehicle No.')
    driver_id = fields.Many2one(related='vehicle_id.driver_id')
    vehicle_class = fields.Selection(
        normalise.VEHICLE_CLASSES, tracking=True,
        help='Class printed on the tag. It is compared with the class charged at the plaza.')
    status = fields.Selection([
        ('active', 'Active'),
        ('hotlist', 'Hotlisted'),
        ('closed', 'Closed'),
    ], default='active', required=True, tracking=True)
    issue_date = fields.Date()
    active = fields.Boolean(default=True)
    balance_mode = fields.Selection(related='account_id.balance_mode')
    balance = fields.Monetary(copy=False, help='Balance of this vehicle wallet.')
    balance_date = fields.Datetime(string='Balance As Of', copy=False, readonly=True)
    min_balance = fields.Monetary(
        string='Low Balance Limit', default=500.0,
        help='A warning is raised when the vehicle wallet goes below this amount.')
    is_low = fields.Boolean(string='Low Balance', compute='_compute_is_low', store=True)
    low_alert_sent = fields.Boolean(copy=False)
    transaction_count = fields.Integer(compute='_compute_month_toll')
    month_toll = fields.Monetary(string='Toll This Month', compute='_compute_month_toll')

    _unique_tag = models.Constraint(
        'UNIQUE(name, company_id)', 'This tag number already exists in the company.')

    @api.depends('vehicle_id.license_plate', 'name')
    def _compute_display_name(self):
        for tag in self:
            vehicle = tag.vehicle_id.license_plate
            tag.display_name = f'{vehicle} ({(tag.name or "")[-6:]})' if vehicle else tag.name

    @api.depends('balance', 'min_balance', 'status', 'balance_date', 'account_id.balance_mode')
    def _compute_is_low(self):
        for tag in self:
            tag.is_low = bool(
                tag.account_id.balance_mode == 'tag' and tag.status == 'active'
                and tag.balance_date and tag.balance < tag.min_balance)

    def _compute_month_toll(self):
        start = fields.Date.context_today(self).replace(day=1)
        Transaction = self.env['zivoit.fastag.transaction']
        counts = dict(Transaction._read_group([('tag_id', 'in', self.ids)], ['tag_id'], ['__count']))
        tolls = dict(Transaction._read_group(
            [('tag_id', 'in', self.ids), ('date_day', '>=', start)], ['tag_id'], ['expense_amount:sum']))
        for tag in self:
            tag.transaction_count = counts.get(tag, 0)
            tag.month_toll = tolls.get(tag, 0.0)

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get('name'):
                vals['name'] = vals['name'].strip().upper()
        tags = super().create(vals_list)
        tags._adopt_transactions()
        return tags

    def write(self, vals):
        if vals.get('name'):
            vals = {**vals, 'name': vals['name'].strip().upper()}
        result = super().write(vals)
        if {'name', 'vehicle_id'} & set(vals):
            self._adopt_transactions()
        return result

    def _adopt_transactions(self):
        """Attach earlier crossings that arrived before the tag or its vehicle was registered."""
        numbers = [name for name in self.mapped('name') if name]
        waiting = self.env['zivoit.fastag.transaction'].search([
            ('company_id', 'in', self.company_id.ids), ('vehicle_id', '=', False),
            ('move_id', '=', False), ('tag_number', 'in', numbers)])
        waiting._match_records()

    def action_view_transactions(self):
        self.ensure_one()
        action = self.env['ir.actions.act_window']._for_xml_id('zivoit_fastag_connector.action_fastag_transaction')
        return {**action, 'domain': [('tag_id', '=', self.id)], 'context': {'default_tag_id': self.id}}

    def _raise_low_balance(self):
        """Create one activity per low-balance episode."""
        for tag in self:
            if tag.is_low and not tag.low_alert_sent:
                tag.low_alert_sent = True
                tag.account_id._schedule_alert(_(
                    'Low FASTag balance: %(vehicle)s has %(balance)s left',
                    vehicle=tag.vehicle_id.license_plate or tag.name,
                    balance=tag.currency_id.format(tag.balance)))
            elif not tag.is_low and tag.low_alert_sent:
                tag.low_alert_sent = False
