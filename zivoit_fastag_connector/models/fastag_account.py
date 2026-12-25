import hashlib
import hmac
import json
import logging
import secrets
from datetime import datetime, timedelta
from urllib.parse import urlsplit

import pytz

from odoo import _, api, fields, models
from odoo.addons.base.models.res_partner import _tz_get
from odoo.exceptions import UserError, ValidationError

from ..services import normalise
from ..services.fastag_api import FastagApiClient, FastagApiError, dig, render_template

_logger = logging.getLogger(__name__)

MAP_FIELDS = (
    'reference', 'date', 'amount', 'type', 'status', 'vehicle_number', 'tag_number',
    'plaza_name', 'plaza_code', 'vehicle_class', 'lane', 'closing_balance')

PRESETS = {
    'idspay': {
        'api_url': 'https://api.idspay.in/v3/vehicle/toll-history',
        'api_method': 'POST', 'auth_type': 'bearer', 'request_mode': 'vehicle',
        'api_body': '{\n  "vehicle_number": "{{vehicle}}",\n  "from_date": "{{date_from}}"\n}',
        'api_date_format': '%Y-%m-%d', 'page_size': 0, 'path_rows': 'transactions',
        'map_reference': 'transaction_id', 'map_date': 'timestamp', 'map_amount': 'amount',
        'map_type': False, 'map_status': 'status', 'map_vehicle_number': 'vehicle_number',
        'map_tag_number': False, 'map_plaza_name': 'plaza_name', 'map_plaza_code': False,
        'map_vehicle_class': False, 'map_lane': False, 'map_closing_balance': False,
        'balance_url': 'https://api.idspay.in/v3/vehicle/fastag-balance',
        'balance_body': '{\n  "vehicle_number": "{{vehicle}}"\n}',
        'path_balance': 'data.balance', 'path_tag_status': 'data.tag_status', 'balance_mode': 'tag',
    },
}


class FastagAccount(models.Model):
    _name = 'zivoit.fastag.account'
    _description = 'FASTag Account'
    _inherit = ['mail.thread', 'mail.activity.mixin', 'zivoit.fastag.wallet']
    _order = 'sequence, name'
    _check_company_auto = True

    name = fields.Char(required=True, tracking=True)
    sequence = fields.Integer(default=10)
    active = fields.Boolean(default=True)
    color = fields.Integer()
    company_id = fields.Many2one('res.company', required=True, default=lambda self: self.env.company, index=True)
    currency_id = fields.Many2one(related='company_id.currency_id')
    issuer_id = fields.Many2one(
        'res.partner', string='Issuer Bank', tracking=True, check_company=True,
        help='Bank that issued the tags. Disputes are sent to the email of this contact.')
    user_id = fields.Many2one(
        'res.users', string='Responsible', default=lambda self: self.env.user, tracking=True,
        help='Receives low balance, sync failure and dispute deadline activities.')
    tz = fields.Selection(_tz_get, string='Time Zone', default='Asia/Kolkata', required=True)

    # Wallet
    balance_mode = fields.Selection([
        ('account', 'One wallet for all vehicles'),
        ('tag', 'One wallet per vehicle'),
    ], default='account', required=True)
    balance = fields.Monetary(copy=False, tracking=True, help='Last known wallet balance.')
    balance_date = fields.Datetime(string='Balance As Of', copy=False, readonly=True)
    wallet_total = fields.Monetary(
        string='Wallet Balance', compute='_compute_wallet')
    min_balance = fields.Monetary(string='Low Balance Limit', default=5000.0)
    target_days = fields.Integer(
        string='Days to Cover', default=15, help='Used to suggest a recharge amount from recent toll spending.')
    daily_spend = fields.Monetary(
        string='Average Daily Toll', compute='_compute_wallet', help='Average of the last 30 days.')
    days_left = fields.Float(string='Days Left', compute='_compute_wallet', digits=(8, 1))
    suggested_recharge = fields.Monetary(compute='_compute_wallet')
    is_low = fields.Boolean(string='Low Balance', compute='_compute_wallet')
    low_tag_count = fields.Integer(string='Low Wallets', compute='_compute_wallet')
    low_alert_sent = fields.Boolean(copy=False)

    # Connection
    provider = fields.Selection([
        ('file', 'Statement files only'),
        ('idspay', 'IDSPay API'),
        ('rest', 'Other REST API'),
    ], string='Data Source', default='file', required=True, tracking=True)
    state = fields.Selection([
        ('draft', 'Not Tested'),
        ('connected', 'Connected'),
        ('error', 'Error'),
    ], string='Connection', default='draft', readonly=True, copy=False, tracking=True)
    api_url = fields.Char(string='Transactions URL', groups='zivoit_fastag_connector.group_manager')
    api_method = fields.Selection([('GET', 'GET'), ('POST', 'POST')], string='Method', default='POST', required=True)
    auth_type = fields.Selection([
        ('bearer', 'Bearer token'), ('header', 'API key in a header'),
        ('basic', 'User and password'), ('none', 'None'),
    ], string='Authentication', default='bearer', required=True)
    api_key = fields.Char(string='API Key', copy=False, groups='zivoit_fastag_connector.group_manager')
    api_key_header = fields.Char(string='Header Name', default='X-API-Key')
    api_username = fields.Char(string='API User', copy=False, groups='zivoit_fastag_connector.group_manager')
    api_password = fields.Char(string='API Password', copy=False, groups='zivoit_fastag_connector.group_manager')
    api_headers = fields.Text(
        string='Extra Headers (JSON)', copy=False, groups='zivoit_fastag_connector.group_manager')
    request_mode = fields.Selection([
        ('vehicle', 'One request per vehicle'),
        ('account', 'One request for all vehicles'),
    ], default='vehicle', required=True)
    api_body = fields.Text(
        string='Request Parameters (JSON)', default='{\n  "vehicle_number": "{{vehicle}}",\n  "from_date": "{{date_from}}"\n}',
        help='Placeholders: {{vehicle}}, {{tag}}, {{date_from}}, {{date_to}}, {{page}}, {{page_size}}.')
    api_date_format = fields.Char(string='Date Format', default='%Y-%m-%d', required=True)
    page_size = fields.Integer(help='Rows per page. Leave 0 when the provider sends all rows in one answer.')
    path_rows = fields.Char(string='Path to the Transaction List', default='transactions')
    map_reference = fields.Char(string='Reference Key', default='transaction_id')
    map_date = fields.Char(string='Date Key', default='timestamp')
    map_amount = fields.Char(string='Amount Key', default='amount')
    map_type = fields.Char(string='Type Key')
    map_status = fields.Char(string='Status Key', default='status')
    map_vehicle_number = fields.Char(string='Vehicle Key', default='vehicle_number')
    map_tag_number = fields.Char(string='Tag Key')
    map_plaza_name = fields.Char(string='Plaza Name Key', default='plaza_name')
    map_plaza_code = fields.Char(string='Plaza Code Key')
    map_vehicle_class = fields.Char(string='Vehicle Class Key')
    map_lane = fields.Char(string='Lane Key')
    map_closing_balance = fields.Char(string='Closing Balance Key')
    skip_statuses = fields.Char(
        string='Ignore These Statuses', default='FAILED, DECLINED, PENDING, REJECTED',
        help='Rows with one of these statuses were not deducted and are not imported.')
    reversed_statuses = fields.Char(
        string='Reversed Statuses', default='REVERSED, REFUNDED, REVERSAL',
        help='A row with one of these statuses is imported as a toll and a refund.')
    balance_url = fields.Char(string='Balance URL', groups='zivoit_fastag_connector.group_manager')
    balance_body = fields.Text(string='Balance Parameters (JSON)', default='{\n  "vehicle_number": "{{vehicle}}"\n}')
    path_balance = fields.Char(string='Path to the Balance')
    path_tag_status = fields.Char(string='Path to the Tag Status')

    # Schedule
    auto_sync = fields.Boolean(string='Scheduled Sync', default=True)
    sync_hours = fields.Integer(string='Every (Hours)', default=6)
    overlap_days = fields.Integer(
        string='Look Back (Days)', default=3,
        help='Every sync reads these days again, because plazas can send crossings late.')
    last_sync = fields.Datetime(
        readonly=True, copy=False, help='Crossings are complete up to this moment.')
    last_attempt = fields.Datetime(readonly=True, copy=False)
    last_error = fields.Char(readonly=True, copy=False)

    # Webhook
    webhook_enabled = fields.Boolean(string='Receive Webhooks')
    webhook_token = fields.Char(copy=False, readonly=True, groups='zivoit_fastag_connector.group_manager')
    webhook_url = fields.Char(string='Webhook Address', compute='_compute_webhook_url', groups='zivoit_fastag_connector.group_manager')
    webhook_secret = fields.Char(
        string='Signing Secret', copy=False, groups='zivoit_fastag_connector.group_manager',
        help='When set, each call must carry the HMAC-SHA256 signature of its body.')
    webhook_header = fields.Char(string='Signature Header', default='X-Signature')

    # Accounting
    journal_id = fields.Many2one(
        'account.journal', string='Journal', check_company=True, domain="[('type', '=', 'general')]")
    wallet_account_id = fields.Many2one(
        'account.account', string='Wallet Account', check_company=True,
        domain="[('account_type', 'in', ('asset_current', 'asset_prepayments', 'asset_cash'))]")
    expense_account_id = fields.Many2one(
        'account.account', string='Toll Expense Account', check_company=True,
        domain="[('account_type', 'in', ('expense', 'expense_direct_cost'))]")
    recharge_account_id = fields.Many2one(
        'account.account', string='Recharge Paid From', check_company=True,
        help='Bank or clearing account credited when the wallet is recharged.')
    entry_period = fields.Selection([
        ('day', 'One entry per day'), ('month', 'One entry per month')], default='day', required=True)
    auto_post = fields.Boolean(
        string='Post Automatically', help='Create journal entries every night for new transactions.')
    service_log_mode = fields.Selection([
        ('day', 'One cost per vehicle and day'),
        ('transaction', 'One cost per transaction'),
        ('none', 'Do not create Fleet costs'),
    ], string='Fleet Costs', default='day', required=True)

    statement_mapping = fields.Text(copy=False)
    tag_ids = fields.One2many('zivoit.fastag.tag', 'account_id', string='FASTags')
    tag_count = fields.Integer(compute='_compute_counts')
    transaction_count = fields.Integer(compute='_compute_counts')
    review_count = fields.Integer(compute='_compute_counts')
    unposted_count = fields.Integer(compute='_compute_counts')
    log_ids = fields.One2many('zivoit.fastag.sync.log', 'account_id', string='Sync Logs')

    _positive_schedule = models.Constraint(
        'CHECK(sync_hours > 0 AND overlap_days >= 0 AND page_size >= 0 AND target_days >= 0)',
        'The sync interval must be at least one hour, and days and page size cannot be negative.')

    # ------------------------------------------------------------------
    # Computed fields and constraints
    # ------------------------------------------------------------------
    @api.depends('balance', 'balance_date', 'min_balance', 'balance_mode', 'target_days',
                 'tag_ids.balance', 'tag_ids.is_low')
    def _compute_wallet(self):
        start = fields.Date.subtract(fields.Date.context_today(self), days=30)
        spending = dict(self.env['zivoit.fastag.transaction']._read_group(
            [('account_id', 'in', self.ids), ('date_day', '>', start)], ['account_id'], ['expense_amount:sum']))
        for account in self:
            per_tag = account.balance_mode == 'tag'
            tags = account.tag_ids.filtered(lambda tag: tag.status == 'active')
            account.wallet_total = sum(tags.mapped('balance')) if per_tag else account.balance
            account.daily_spend = max(spending.get(account._origin, 0.0), 0.0) / 30
            account.days_left = account.wallet_total / account.daily_spend if account.daily_spend else 0.0
            need = account.daily_spend * account.target_days
            if not per_tag:
                need = max(need, account.min_balance)
            shortage = max(need - account.wallet_total, 0.0)
            # Round up to the next hundred, because issuers accept round recharges.
            account.suggested_recharge = -(-shortage // 100) * 100
            account.low_tag_count = len(tags.filtered('is_low'))
            account.is_low = bool(account.low_tag_count) if per_tag else bool(
                account.balance_date and account.balance < account.min_balance)

    def _compute_counts(self):
        Transaction = self.env['zivoit.fastag.transaction']
        tags = dict(self.env['zivoit.fastag.tag']._read_group(
            [('account_id', 'in', self.ids)], ['account_id'], ['__count']))
        mine = [('account_id', 'in', self.ids)]
        lines = dict(Transaction._read_group(mine, ['account_id'], ['__count']))
        review = dict(Transaction._read_group(
            [*mine, ('review_state', '=', 'to_review')], ['account_id'], ['__count']))
        unposted = dict(Transaction._read_group(
            [*mine, *Transaction._to_post_domain()], ['account_id'], ['__count']))
        for account in self:
            account.tag_count = tags.get(account, 0)
            account.transaction_count = lines.get(account, 0)
            account.review_count = review.get(account, 0)
            account.unposted_count = unposted.get(account, 0)

    @api.depends('webhook_token')
    def _compute_webhook_url(self):
        for account in self:
            account.webhook_url = f'{account.get_base_url()}/zivoit_fastag/webhook/{account.webhook_token}' \
                if account.webhook_token else False

    @api.constrains('api_url', 'balance_url')
    def _check_urls(self):
        for account in self.sudo():
            for url in filter(None, (account.api_url, account.balance_url)):
                parts = urlsplit(url.strip())
                local = parts.hostname in ('localhost', '127.0.0.1')
                if not parts.hostname or parts.scheme not in ('https', 'http') or (
                        parts.scheme == 'http' and not local):
                    raise ValidationError(_('Use a secure address that starts with https:// (%s).', url))

    @api.constrains('api_body', 'balance_body', 'api_headers')
    def _check_json(self):
        for account in self.sudo():
            for name in ('api_body', 'balance_body', 'api_headers'):
                account._json(name)

    def _json(self, name):
        self.ensure_one()
        text = (self[name] or '').strip()
        if not text:
            return {}
        try:
            value = json.loads(text)
        except ValueError as error:
            raise ValidationError(_(
                '"%(field)s" is not valid JSON: %(error)s', field=self._fields[name].string, error=error)) from error
        if not isinstance(value, dict):
            raise ValidationError(_('"%s" must be a JSON object.', self._fields[name].string))
        return value

    @api.onchange('provider')
    def _onchange_provider(self):
        if self.provider in PRESETS:
            self.update(PRESETS[self.provider])

    # ------------------------------------------------------------------
    # Create and write
    # ------------------------------------------------------------------
    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            for key, value in PRESETS.get(vals.get('provider'), {}).items():
                vals.setdefault(key, value)
            if vals.get('webhook_enabled') and not vals.get('webhook_token'):
                vals['webhook_token'] = secrets.token_urlsafe(24)
        return super().create(vals_list)

    def write(self, vals):
        result = super().write(vals)
        if vals.get('webhook_enabled'):
            for account in self.sudo().filtered(lambda item: not item.webhook_token):
                account.webhook_token = secrets.token_urlsafe(24)
        if 'service_log_mode' in vals:
            lines = self.env['zivoit.fastag.transaction'].search([('account_id', 'in', self.ids)])
            lines._update_service_logs()
        return result

    def action_new_webhook_token(self):
        self.ensure_one()
        self.webhook_token = secrets.token_urlsafe(24)

    # ------------------------------------------------------------------
    # API
    # ------------------------------------------------------------------
    def _client(self):
        self.ensure_one()
        account = self.sudo()
        return FastagApiClient(
            auth_type=account.auth_type, api_key=account.api_key, key_header=account.api_key_header,
            username=account.api_username, password=account.api_password,
            extra_headers={key: str(value) for key, value in account._json('api_headers').items()})

    def _check_api_setup(self):
        for account in self:
            if account.provider == 'file':
                raise UserError(_('%s has no API. Import a statement file instead.', account.name))
            if not account.sudo().api_url:
                raise UserError(_('Set the transactions URL of %s first.', account.name))
            if not account.map_date or not account.map_amount:
                raise UserError(_('Set the date key and the amount key of %s first.', account.name))

    def _sync_targets(self):
        """Vehicles to ask for, as (registration number, tag number)."""
        self.ensure_one()
        tags = self.tag_ids.filtered(lambda tag: tag.status != 'closed')
        if self.request_mode == 'account':
            return [('', '')]
        return [(normalise.plate(tag.vehicle_id.license_plate), tag.name) for tag in tags if tag.vehicle_id]

    def _local(self, moment):
        return pytz.utc.localize(moment).astimezone(pytz.timezone(self.tz))

    def _request_values(self, vehicle, tag, date_from, date_to):
        return {
            'vehicle': vehicle, 'tag': tag,
            'date_from': self._local(date_from).strftime(self.api_date_format),
            'date_to': self._local(date_to).strftime(self.api_date_format)}

    def action_test_connection(self):
        """Read one day for one vehicle. Nothing is imported."""
        self.ensure_one()
        self._check_api_setup()
        targets = self._sync_targets()
        if not targets:
            raise UserError(_('Add at least one FASTag with a vehicle first.'))
        now = fields.Datetime.now()
        account = self.sudo()
        try:
            rows = account._client().fetch_transactions(
                account.api_method, account.api_url.strip(), account._json('api_body'),
                self._request_values(*targets[0], now - timedelta(days=1), now), account.path_rows,
                account.page_size)
        except FastagApiError as error:
            account.write({'state': 'error', 'last_error': str(error)})
            return self._notify('danger', _('Connection failed: %s', error))
        account.write({'state': 'connected', 'last_error': False})
        return self._notify('success', _('Connected. The provider answered with %s transactions.', len(rows)))

    def _notify(self, kind, message):
        return {'type': 'ir.actions.client', 'tag': 'display_notification', 'params': {
            'type': kind, 'message': message, 'sticky': kind == 'danger',
            'next': {'type': 'ir.actions.client', 'tag': 'soft_reload'}}}

    def action_sync(self):
        self._check_api_setup()
        logs = self.env['zivoit.fastag.sync.log']
        for account in self:
            logs |= account._sync()
        if len(logs) == 1:
            kind = {'success': 'success', 'partial': 'warning', 'failed': 'danger'}[logs.state]
            return self._notify(kind, logs.message)
        return self._notify('info', _('%s accounts were synchronised. See the sync logs.', len(logs)))

    def _sync(self, date_from=None, date_to=None):
        """Fetch crossings and balances. Always returns a log; provider errors are not raised."""
        self.ensure_one()
        account = self.sudo()
        if not account.try_lock_for_update(allow_referencing=True):
            raise UserError(_('%s is being synchronised by another user. Try again in a minute.', self.name))
        date_to = date_to or fields.Datetime.now()
        if not date_from:
            date_from = (account.last_sync or date_to - timedelta(days=30)) - timedelta(days=account.overlap_days)
            # A vehicle that fails for months must not make every request longer and longer.
            date_from = max(date_from, date_to - timedelta(days=90))
        rows, problems = [], []
        targets = self._sync_targets()
        client = account._client()
        body = account._json('api_body')
        for vehicle, tag in targets:
            try:
                batch = client.fetch_transactions(
                    account.api_method, account.api_url.strip(), body,
                    self._request_values(vehicle, tag, date_from, date_to), account.path_rows, account.page_size)
                rows += [self._map_row(row, vehicle, tag) for row in batch]
            except FastagApiError as error:
                problems.append(f'{vehicle or self.name}: {error}')
                if len(problems) >= 5 and len(problems) == len(targets[:len(problems)]) and not rows:
                    problems.append(_('The sync was stopped after five failed requests.'))
                    break
        if not targets:
            problems.append(_('No FASTag with a vehicle is registered on this account.'))
        log = self._ingest(rows, 'api', problems=problems)
        complete = not problems
        if log.state != 'failed':
            problems = self._refresh_balances(client)
            if problems:
                log.details = '\n'.join(filter(None, [log.details, *problems]))
        failed = log.state == 'failed'
        # When a request failed, the next sync starts again from the same date.
        account.write({
            'state': 'error' if failed else 'connected', 'last_error': log.message if failed else False,
            'last_attempt': fields.Datetime.now(), 'last_sync': date_to if complete else account.last_sync})
        self._check_low_balance()
        return log

    def _map_row(self, row, vehicle='', tag=''):
        """Read one provider row through the configured keys."""
        if not isinstance(row, dict):
            return {'error': _('The row is not a JSON object.')}
        values = {name: dig(row, self[f'map_{name}']) if self[f'map_{name}'] else None for name in MAP_FIELDS}
        values['vehicle_number'] = values['vehicle_number'] or vehicle
        values['tag_number'] = values['tag_number'] or tag
        return values

    def _refresh_balances(self, client):
        """Read wallet balances when the provider offers a balance service."""
        account = self.sudo()
        if not account.balance_url or not account.path_balance:
            return []
        problems = []
        body = account._json('balance_body')
        now = fields.Datetime.now()
        if self.balance_mode == 'account':
            wallets = [(account, '', '')]
        else:
            wallets = [(tag, normalise.plate(tag.vehicle_id.license_plate), tag.name)
                       for tag in account.tag_ids if tag.status != 'closed' and tag.vehicle_id]
        for wallet, vehicle, number in wallets:
            label = vehicle or self.name
            try:
                params = render_template(body, self._request_values(vehicle, number, now, now))
                payload = client.call(account.api_method, account.balance_url.strip(), params)
                raw = dig(payload, account.path_balance)
                if raw is None:
                    problems.append(_('%s: the answer has no balance.', label))
                    continue
                wallet.write({'balance': normalise.amount(raw)[0]})
                if wallet._name == 'zivoit.fastag.tag' and account.path_tag_status:
                    status = str(dig(payload, account.path_tag_status) or '').lower()
                    if 'hotlist' in status or 'blacklist' in status or 'blocked' in status:
                        wallet.status = 'hotlist'
                    elif status == 'active':
                        wallet.status = 'active'
            except (FastagApiError, ValueError) as error:
                problems.append(f'{label}: {error}')
                if len(problems) >= 5:
                    break
        return problems

    # ------------------------------------------------------------------
    # Import pipeline shared by the API, the webhook and statement files
    # ------------------------------------------------------------------
    def _words(self, name):
        return {word.strip().upper() for word in (self[name] or '').split(',') if word.strip()}

    def _clean_row(self, row):
        """Validate one row. Returns transaction values, or None for a row to skip."""
        if row.get('error'):
            raise ValueError(row['error'])
        status = str(row.get('status') or '').strip().upper()
        if status in self._words('skip_statuses'):
            return None
        debit, credit = row.get('debit'), row.get('credit')
        if debit not in (None, '') or credit not in (None, ''):
            debit = abs(normalise.amount(debit)[0]) if debit not in (None, '', '-') else 0.0
            credit = abs(normalise.amount(credit)[0]) if credit not in (None, '', '-') else 0.0
            value, sign = (debit, '-') if debit else (credit, '+')
        else:
            value, sign = normalise.amount(row.get('amount'))
        value = abs(value)
        if not value:
            return None
        date = normalise.moment(row.get('date'), self.tz, row.get('time'))
        if date > fields.Datetime.now() + timedelta(days=1):
            raise ValueError(_('The date %s is in the future.', date))
        if date < datetime(2014, 1, 1):
            raise ValueError(_('The date %s is before FASTag existed.', date))
        balance = row.get('closing_balance')
        try:
            balance = normalise.amount(balance)[0] if balance not in (None, '') else None
        except ValueError:
            balance = None
        reference = row.get('reference')
        if isinstance(reference, float) and reference.is_integer():
            reference = int(reference)
        return {
            'reference': str(reference or '').strip().lstrip("'"),
            'date': date, 'amount': value,
            'type': normalise.transaction_type(row.get('type'), sign),
            'reversed': status in self._words('reversed_statuses'),
            'provider_status': status or False,
            'vehicle_number': normalise.plate(row.get('vehicle_number')) or False,
            'tag_number': str(row.get('tag_number') or '').strip().lstrip("'").upper() or False,
            'plaza_name': ' '.join(str(row.get('plaza_name') or '').split()),
            'plaza_code': str(row.get('plaza_code') or '').strip(),
            'charged_class': normalise.vehicle_class(row.get('vehicle_class')),
            'lane': str(row.get('lane') or '').strip() or False,
            'closing_balance': balance or 0.0, 'has_closing_balance': balance is not None,
        }

    def _fallback_reference(self, values, seen):
        """Stable reference for statements without one, so that a second import adds nothing."""
        key = '|'.join(str(item) for item in (
            values['vehicle_number'] or values['tag_number'], values['date'], f"{values['amount']:.2f}",
            values['type'], normalise.plaza_key(values['plaza_name'])))
        seen[key] = seen.get(key, 0) + 1
        digest = hashlib.sha256(f'{key}|{seen[key]}'.encode()).hexdigest()[:16].upper()
        return f'AUTO-{digest}'

    def _find_plaza(self, values, index):
        """Find the plaza by code or name, and create it when it is new."""
        name, code = values.pop('plaza_name'), values.pop('plaza_code')
        by_code, by_name = index
        key = normalise.plaza_key(name)
        plaza_id = by_code.get(code.upper()) if code else None
        plaza_id = plaza_id or by_name.get(key)
        if plaza_id or values['type'] == 'recharge' or not (key or code):
            return plaza_id or False
        plaza = self.env['zivoit.fastag.plaza'].sudo().create({'name': name or code, 'code': code or False})
        if code:
            by_code[code.upper()] = plaza.id
        if key:
            by_name[key] = plaza.id
        return plaza.id

    def _ingest(self, rows, source, problems=None, line_offset=0):
        """Import raw rows, skip known ones and write a sync log."""
        self.ensure_one()
        Transaction = self.env['zivoit.fastag.transaction'].sudo()
        errors, details = 0, list(problems or [])
        skipped, clean, seen = 0, [], {}
        for number, row in enumerate(rows, start=1 + line_offset):
            try:
                values = self._clean_row(row)
            except ValueError as error:
                errors += 1
                if errors <= 100:
                    details.append(_('Row %(number)s: %(error)s', number=number, error=error))
                continue
            if values is None:
                skipped += 1
                continue
            if not values['reference']:
                values['reference'] = self._fallback_reference(values, seen)
            clean.append(values)

        references = {values['reference'] for values in clean}
        existing = {}
        if references:
            wanted = references | {f'{reference}-REV' for reference in references}
            for line in Transaction.search([('account_id', '=', self.id), ('reference', 'in', list(wanted))]):
                existing[line.reference] = line
        plazas = self.env['zivoit.fastag.plaza'].sudo()._index_for_matching() if clean else ({}, {})
        known, to_create, planned, reversals = 0, [], set(), {}
        for values in clean:
            is_reversed = values.pop('reversed') and values['type'] != 'recharge'
            reference = values['reference']
            if is_reversed and values['type'] == 'refund':
                is_reversed = False
            new_reversal = is_reversed and f'{reference}-REV' not in existing and reference not in reversals
            if new_reversal:
                reversals[reference] = values
            if reference in existing or reference in planned:
                if not new_reversal:
                    known += 1
                continue
            planned.add(reference)
            data = dict(values)
            data['plaza_id'] = self._find_plaza(data, plazas)
            to_create.append(data)

        log = self.env['zivoit.fastag.sync.log'].sudo().create({
            'account_id': self.id, 'source': source, 'received': len(rows), 'known': known,
            'skipped': skipped, 'errors': errors})
        for data in to_create:
            data.update(account_id=self.id, log_id=log.id)
        created = Transaction.with_context(tracking_disable=True, mail_create_nosubscribe=True).create(to_create)
        for line in created:
            existing[line.reference] = line
        refunds = Transaction.with_context(tracking_disable=True, mail_create_nosubscribe=True).create([{
            'account_id': self.id, 'log_id': log.id, 'reference': f'{reference}-REV', 'type': 'refund',
            'date': values['date'], 'amount': values['amount'],
            'provider_status': values['provider_status'], 'vehicle_id': existing[reference].vehicle_id.id,
            'tag_id': existing[reference].tag_id.id, 'vehicle_number': existing[reference].vehicle_number,
            'tag_number': existing[reference].tag_number, 'driver_id': existing[reference].driver_id.id,
            'plaza_id': existing[reference].plaza_id.id, 'reversal_of_id': existing[reference].id,
        } for reference, values in reversals.items()])
        total = len(created) + len(refunds)
        if details and not total and not known and not skipped:
            state = 'failed'
        else:
            state = 'partial' if details else 'success'
        message = _('%(new)s new transactions, %(known)s already imported.', new=total, known=known)
        if skipped:
            message += ' ' + _('%s not settled.', skipped)
        if errors:
            message += ' ' + _('%s rows with errors.', errors)
        if state == 'failed':
            message = details[0]
        elif problems:
            message += ' ' + _('%s requests failed.', len(problems))
        if errors > 100:
            details.append(_('and %s more rows', errors - 100))
        log.write({'created': total, 'state': state, 'message': message[:500], 'details': '\n'.join(details)})
        return log

    # ------------------------------------------------------------------
    # Webhook
    # ------------------------------------------------------------------
    def _webhook_signature_valid(self, body, signature):
        self.ensure_one()
        secret = self.sudo().webhook_secret
        if not secret:
            return True
        expected = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
        received = (signature or '').strip().lower().removeprefix('sha256=')
        return hmac.compare_digest(expected.encode(), received.encode('utf-8', 'replace'))

    def _process_webhook(self, payload):
        """Accept one transaction, a list, or the same envelope as the API."""
        self.ensure_one()
        rows = payload
        if isinstance(payload, dict):
            inner = dig(payload, self.path_rows) if self.path_rows else None
            rows = inner if isinstance(inner, (list, dict)) else payload
        if isinstance(rows, dict):
            rows = [rows]
        log = self._ingest([self._map_row(row) for row in rows], 'webhook')
        self._check_low_balance()
        return log

    # ------------------------------------------------------------------
    # Alerts
    # ------------------------------------------------------------------
    def _schedule_alert(self, summary, note=False):
        self.ensure_one()
        user = self.user_id or self.env.ref('base.user_admin')
        self.sudo().activity_schedule(
            'mail.mail_activity_data_warning', user_id=user.id, summary=summary, note=note or '')

    def _check_low_balance(self):
        for account in self.sudo():
            if account.balance_mode == 'tag':
                account.tag_ids._raise_low_balance()
            elif account.is_low and not account.low_alert_sent:
                account.low_alert_sent = True
                account._schedule_alert(_(
                    'Low FASTag balance: %(balance)s left. Suggested recharge %(recharge)s',
                    balance=account.currency_id.format(account.balance),
                    recharge=account.currency_id.format(account.suggested_recharge)))
            elif not account.is_low and account.low_alert_sent:
                account.low_alert_sent = False

    # ------------------------------------------------------------------
    # Accounting
    # ------------------------------------------------------------------
    def _check_accounting_setup(self):
        for account in self:
            missing = [
                account._fields[name].string for name in
                ('journal_id', 'wallet_account_id', 'expense_account_id', 'recharge_account_id')
                if not account[name]]
            if missing:
                raise UserError(_(
                    'Complete the Accounting tab of %(account)s first: %(fields)s.',
                    account=account.name, fields=', '.join(missing)))

    def action_create_default_accounts(self):
        """Fill the empty accounting fields with new or existing accounts."""
        self.ensure_one()
        company = self.company_id
        Account = self.env['account.account'].with_company(company)
        if not company.chart_template and not Account.search_count(
                [('company_ids', 'in', company.id)], limit=1):
            raise UserError(_('Install a chart of accounts for %s first.', company.name))

        def account_for(name, kind, start):
            found = Account.search([
                ('company_ids', 'in', company.id), ('name', '=', name), ('account_type', '=', kind)], limit=1)
            return found or Account.create({
                'name': name, 'account_type': kind, 'code': Account._search_new_account_code(start),
                'company_ids': [(6, 0, company.ids)]})

        values = {}
        if not self.wallet_account_id:
            values['wallet_account_id'] = account_for('FASTag Wallet', 'asset_current', '105100').id
        if not self.expense_account_id:
            values['expense_account_id'] = account_for('Toll Expenses', 'expense', '215100').id
        if not self.recharge_account_id:
            values['recharge_account_id'] = account_for('FASTag Recharge Clearing', 'asset_current', '105200').id
        if not self.journal_id:
            Journal = self.env['account.journal'].with_company(company)
            journal = Journal.search([('company_id', '=', company.id), ('code', '=', 'FTAG')], limit=1)
            values['journal_id'] = (journal or Journal.create({
                'name': 'FASTag', 'code': 'FTAG', 'type': 'general', 'company_id': company.id})).id
        self.write(values)

    def action_post_entries(self):
        lines = self.env['zivoit.fastag.transaction'].search([
            ('account_id', 'in', self.ids), *self.env['zivoit.fastag.transaction']._to_post_domain()])
        if not lines:
            raise UserError(_('Every transaction is already in accounting.'))
        return lines.action_post_entries()

    # ------------------------------------------------------------------
    # Scheduled jobs
    # ------------------------------------------------------------------
    @api.model
    def _cron_sync(self):
        now = fields.Datetime.now()
        accounts = self.search([('provider', '!=', 'file'), ('auto_sync', '=', True)])
        due = accounts.filtered(
            lambda account: account.sudo().api_url and (
                not account.last_attempt or account.last_attempt <= now - timedelta(hours=account.sync_hours, minutes=-5)))
        self.env['ir.cron']._commit_progress(remaining=len(due))
        for account in due:
            try:
                with self.env.cr.savepoint():
                    was_failing = account.state == 'error'
                    log = account._sync()
                    if log.state == 'failed' and not was_failing:
                        account._schedule_alert(_('FASTag sync failed: %s', log.message))
            except Exception as error:
                _logger.exception('FASTag sync failed for account %s', account.id)
                account.write({'state': 'error', 'last_error': str(error)[:250]})
            if not self.env['ir.cron']._commit_progress(1):
                break

    @api.model
    def _cron_daily(self):
        """Nightly: low balances, dispute reminders and journal entries."""
        self.search([])._check_low_balance()
        self.env['zivoit.fastag.dispute']._cron_reminders()
        for account in self.search([('auto_post', '=', True)]):
            lines = self.env['zivoit.fastag.transaction'].search([
                ('account_id', '=', account.id),
                *self.env['zivoit.fastag.transaction']._to_post_domain(),
                ('date_day', '<', fields.Date.context_today(account.with_context(tz=account.tz)))])
            if account.entry_period == 'month':
                month = fields.Date.context_today(account.with_context(tz=account.tz)).replace(day=1)
                lines = lines.filtered(lambda line, month=month: line.date_day < month)
            if not lines:
                continue
            try:
                with self.env.cr.savepoint():
                    lines._post_entries()
            except UserError as error:
                summary = _('FASTag entries were not posted')
                account.write({'last_error': str(error)[:250]})
                if summary not in account.activity_ids.mapped('summary'):
                    account._schedule_alert(summary, note=str(error))

    def action_view_transactions(self):
        self.ensure_one()
        action = self.env['ir.actions.act_window']._for_xml_id('zivoit_fastag_connector.action_fastag_transaction')
        context = {'default_account_id': self.id}
        if self.env.context.get('to_review'):
            context['search_default_to_review'] = 1
        return {**action, 'domain': [('account_id', '=', self.id)], 'context': context}

    def action_view_tags(self):
        self.ensure_one()
        action = self.env['ir.actions.act_window']._for_xml_id('zivoit_fastag_connector.action_fastag_tag')
        return {**action, 'domain': [('account_id', '=', self.id)], 'context': {'default_account_id': self.id}}

    def action_import_statement(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window', 'name': _('Import Statement'), 'target': 'new',
            'res_model': 'zivoit.fastag.import', 'view_mode': 'form', 'context': {'default_account_id': self.id}}
