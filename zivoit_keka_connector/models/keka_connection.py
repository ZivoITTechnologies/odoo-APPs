# -*- coding: utf-8 -*-
import logging
import time
from contextlib import contextmanager
from datetime import date, datetime, timedelta

import pytz

from odoo import api, fields, models
from odoo.modules import module
from odoo.exceptions import UserError, ValidationError

from .keka_api import KekaApiError, KekaClient

_logger = logging.getLogger(__name__)

SYNC_DIRECTIONS = [
    ('none', 'Disabled'),
    ('import', 'Keka to Odoo'),
    ('export', 'Odoo to Keka'),
    ('both', 'Two-way'),
]

ENTITY_SELECTION = [
    ('connection', 'Connection'),
    ('department', 'Departments'),
    ('job', 'Job Titles'),
    ('location', 'Work Locations'),
    ('employee', 'Employees'),
    ('leave_type', 'Leave Types'),
    ('leave', 'Leave Requests'),
    ('leave_balance', 'Leave Balances'),
    ('attendance', 'Attendance'),
]

# Keka enumerations (developers.keka.com)
KEKA_GENDER = {1: 'male', 2: 'female', 3: 'other'}
ODOO_GENDER = {'male': 1, 'female': 2, 'other': 3}
LEAVE_STATUS = {
    0: 'confirm',      # Pending
    1: 'validate',     # Approved
    2: 'refuse',       # Rejected
    3: 'cancel',       # Cancelled
    4: 'confirm',      # In approval process
}
LEAVE_STATUS_LABEL = {
    0: 'pending', 1: 'approved', 2: 'rejected', 3: 'cancelled', 4: 'in_approval',
}
DAY_TYPES = {0: 'working', 1: 'holiday', 2: 'weekly_off', 3: 'weekly_off', 4: 'weekly_off'}


def _kid(record):
    """Keka identifier of a record (Keka uses both ``id`` and ``identifier``)."""
    if not isinstance(record, dict):
        return record and str(record) or False
    value = record.get('id') or record.get('identifier')
    return value and str(value) or False


def _kname(record, *keys):
    if not isinstance(record, dict):
        return False
    for key in keys or ('name', 'title', 'displayName'):
        if record.get(key):
            return str(record[key]).strip()
    return False


def _kdate(value):
    if not value:
        return False
    if isinstance(value, date):
        return value
    try:
        return fields.Date.to_date(str(value)[:10])
    except (ValueError, TypeError):
        return False


def _enum(value, mapping, default=False):
    """Read an enum that Keka may send as an integer or as a string."""
    if value is None or value is False:
        return default
    if isinstance(value, str):
        lowered = value.strip().lower().replace(' ', '')
        if lowered.isdigit():
            return mapping.get(int(lowered), default)
        for key, label in mapping.items():
            if str(label).replace('_', '') == lowered:
                return label
        return {'notspecified': default, 'nonbinary': 'other', 'pending': 'confirm',
                'approved': 'validate', 'rejected': 'refuse', 'cancelled': 'cancel',
                'inapprovalprocess': 'confirm'}.get(lowered, default)
    return mapping.get(value, default)


class KekaConnection(models.Model):
    _name = 'keka.connection'
    _description = 'Keka Connection'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _order = 'sequence, id'

    # ------------------------------------------------------------------
    # Identity and credentials
    # ------------------------------------------------------------------
    name = fields.Char(required=True, tracking=True, default='Keka HR')
    sequence = fields.Integer(default=10)
    active = fields.Boolean(default=True)
    color = fields.Integer()
    company_id = fields.Many2one(
        'res.company', required=True, default=lambda self: self.env.company, tracking=True)
    state = fields.Selection([
        ('draft', 'Not Connected'),
        ('connected', 'Connected'),
        ('error', 'Error'),
    ], default='draft', required=True, tracking=True, copy=False)
    environment = fields.Selection([
        ('production', 'Production (keka.com)'),
        ('sandbox', 'Sandbox (kekademo.com)'),
    ], default='production', required=True, tracking=True)
    keka_company = fields.Char(
        string='Keka Company Domain', required=True, tracking=True,
        help='Your Keka sub-domain. For https://acme.keka.com enter "acme".')
    client_id = fields.Char(string='Client ID', groups='zivoit_keka_connector.group_keka_manager')
    client_secret = fields.Char(string='Client Secret', groups='zivoit_keka_connector.group_keka_manager')
    api_key = fields.Char(string='API Key', groups='zivoit_keka_connector.group_keka_manager')
    scope = fields.Char(default='kekaapi', required=True)
    grant_type = fields.Char(default='kekaapi', required=True)
    use_custom_endpoints = fields.Boolean(
        help='Override the Keka API and identity URLs, e.g. for a proxy or a dedicated cloud.')
    custom_base_url = fields.Char(string='Custom API Base URL')
    custom_token_url = fields.Char(string='Custom Token URL')
    api_base_url = fields.Char(compute='_compute_urls', string='API Base URL')
    token_url = fields.Char(compute='_compute_urls', string='Token URL')
    access_token = fields.Char(copy=False, groups='base.group_system')
    token_expiry = fields.Datetime(copy=False, readonly=True)
    connected_on = fields.Datetime(copy=False, readonly=True)
    last_error = fields.Text(copy=False, readonly=True)
    tz = fields.Selection(
        '_tz_get', string='Keka Time Zone', required=True,
        default=lambda self: self.env.user.tz or 'Asia/Kolkata',
        help='Time zone of the attendance timestamps returned by Keka.')

    # ------------------------------------------------------------------
    # What to synchronise
    # ------------------------------------------------------------------
    sync_departments = fields.Boolean(string='Departments', default=True)
    sync_job_titles = fields.Boolean(string='Job Titles', default=True)
    sync_locations = fields.Boolean(string='Work Locations', default=True)
    employee_sync = fields.Selection(SYNC_DIRECTIONS, string='Employees', default='both', required=True)
    sync_managers = fields.Boolean(string='Managers and Coaches', default=True)
    match_employee_by = fields.Selection([
        ('email', 'Work Email'),
        ('number', 'Employee Number'),
        ('email_number', 'Work Email, then Employee Number'),
        ('none', 'Never match, always create'),
    ], default='email_number', required=True)
    archive_relieved = fields.Boolean(string='Archive Relieved Employees', default=True)
    import_photos = fields.Boolean(string='Import Profile Photos')
    leave_type_sync = fields.Boolean(string='Leave Types', default=True)
    leave_sync = fields.Selection(SYNC_DIRECTIONS, string='Leave Requests', default='both', required=True)
    import_closed_leaves = fields.Boolean(
        string='Import Rejected / Cancelled Requests',
        help='By default only pending and approved Keka requests are created in Odoo.')
    leave_balance_sync = fields.Boolean(string='Leave Balances', default=True)
    attendance_sync = fields.Selection(SYNC_DIRECTIONS, string='Attendance', default='import', required=True)

    # ------------------------------------------------------------------
    # Rules and defaults
    # ------------------------------------------------------------------
    import_from_date = fields.Date(
        string='Import Data Dated From', default=lambda self: fields.Date.today() - timedelta(days=30),
        help='First date used for attendance and leave on the very first sync.')
    attendance_days_back = fields.Integer(
        string='Attendance Look-back (days)', default=7,
        help='On every scheduled run attendance of the last N days is re-read from Keka.')
    leave_days_back = fields.Integer(string='Leave Look-back (days)', default=60)
    leave_days_ahead = fields.Integer(string='Leave Look-ahead (days)', default=90)
    skip_open_attendance = fields.Boolean(
        string='Skip Days Without Punch-Out', default=True,
        help='Past days that have a first punch-in but no punch-out are not imported.')
    leave_type_validation = fields.Selection([
        ('no_validation', 'No Validation (Keka approves)'),
        ('hr', 'By Time Off Officer'),
        ('manager', "By Employee's Approver"),
    ], string='Approval of Imported Leave Types', default='hr', required=True)

    # Attendance Log Ingestion API (push punches)
    ingestion_url = fields.Char(
        string='Punch Ingestion URL', help='Given by Keka support, e.g. https://cin01.a.keka.com/v1/logs')
    ingestion_api_key = fields.Char(
        string='Ingestion X-API-Key', groups='zivoit_keka_connector.group_keka_manager')
    device_identifier = fields.Char(string='Device Identifier')

    # ------------------------------------------------------------------
    # Scheduling and markers
    # ------------------------------------------------------------------
    auto_sync = fields.Boolean(string='Scheduled Sync', default=True)
    sync_interval = fields.Integer(string='Every (minutes)', default=60)
    next_sync_at = fields.Datetime(copy=False)
    last_sync_at = fields.Datetime(string='Last Sync', copy=False, readonly=True)
    last_employee_sync = fields.Datetime(copy=False)
    last_department_sync = fields.Datetime(copy=False)

    # ------------------------------------------------------------------
    # Statistics
    # ------------------------------------------------------------------
    employee_count = fields.Integer(compute='_compute_counts')
    department_count = fields.Integer(compute='_compute_counts')
    job_count = fields.Integer(compute='_compute_counts')
    location_count = fields.Integer(compute='_compute_counts')
    leave_type_count = fields.Integer(compute='_compute_counts')
    leave_count = fields.Integer(compute='_compute_counts')
    attendance_count = fields.Integer(compute='_compute_counts')
    balance_count = fields.Integer(compute='_compute_counts')
    log_count = fields.Integer(compute='_compute_counts')
    error_count = fields.Integer(compute='_compute_counts')
    log_ids = fields.One2many('keka.sync.log', 'connection_id')

    _keka_company_uniq = models.Constraint(
        'UNIQUE (keka_company, environment, company_id)',
        'This Keka company is already connected for this Odoo company.')

    @api.model
    def _tz_get(self):
        return [(tz, tz) for tz in sorted(pytz.all_timezones, key=lambda t: t if not t.startswith('Etc/') else '_')]

    @api.depends('environment', 'keka_company', 'use_custom_endpoints', 'custom_base_url', 'custom_token_url')
    def _compute_urls(self):
        for rec in self:
            client = KekaClient(
                rec.keka_company or 'company', 'x', 'x', 'x', environment=rec.environment,
                base_url=rec.use_custom_endpoints and rec.custom_base_url or None,
                token_url=rec.use_custom_endpoints and rec.custom_token_url or None)
            rec.api_base_url = client.base_url
            rec.token_url = client.token_url

    def _compute_counts(self):
        models_map = {
            'employee_count': ('hr.employee', []),
            'department_count': ('hr.department', []),
            'job_count': ('hr.job', []),
            'location_count': ('hr.work.location', []),
            'leave_type_count': ('hr.leave.type', []),
            'leave_count': ('hr.leave', [('keka_id', '!=', False)]),
            'attendance_count': ('hr.attendance', [('keka_id', '!=', False)]),
            'balance_count': ('keka.leave.balance', []),
        }
        week_ago = fields.Datetime.now() - timedelta(days=7)
        for rec in self:
            if not rec.id:
                for field_name in list(models_map) + ['log_count', 'error_count']:
                    rec[field_name] = 0
                continue
            for field_name, (model, domain) in models_map.items():
                rec[field_name] = self.env[model].sudo().search_count(
                    [('keka_connection_id', '=', rec.id)] + domain)
            Log = self.env['keka.sync.log'].sudo()
            rec.log_count = Log.search_count([('connection_id', '=', rec.id)])
            rec.error_count = Log.search_count([
                ('connection_id', '=', rec.id), ('state', 'in', ('failed', 'partial')),
                ('started_at', '>=', week_ago)])

    @api.constrains('sync_interval', 'attendance_days_back', 'leave_days_back', 'leave_days_ahead')
    def _check_numbers(self):
        for rec in self:
            if rec.sync_interval < 15:
                raise ValidationError(self.env._('The sync interval must be at least 15 minutes.'))
            if min(rec.attendance_days_back, rec.leave_days_back, rec.leave_days_ahead) < 0:
                raise ValidationError(self.env._('Look-back and look-ahead days cannot be negative.'))

    def write(self, vals):
        credential_fields = {'client_id', 'client_secret', 'api_key', 'environment', 'keka_company',
                             'scope', 'grant_type', 'custom_base_url', 'custom_token_url',
                             'use_custom_endpoints'}
        if credential_fields & set(vals):
            vals.setdefault('state', 'draft')
            self.sudo().access_token = False
        return super().write(vals)

    # ------------------------------------------------------------------
    # Client
    # ------------------------------------------------------------------
    def _get_client(self, sleep=None):
        self.ensure_one()
        rec = self.sudo()

        def _store_token(token, expiry_ts):
            super(KekaConnection, rec).write({
                'access_token': token,
                'token_expiry': datetime.fromtimestamp(expiry_ts, pytz.utc).replace(microsecond=0, tzinfo=None),
            })

        expiry_ts = 0.0
        if rec.token_expiry:
            expiry_ts = pytz.utc.localize(rec.token_expiry).timestamp()
        kwargs = {}
        if sleep is not None:
            kwargs['sleep'] = sleep
        test_session = self.env.context.get('keka_test_session')
        if test_session:  # used by the automated tests only
            kwargs.update(session=test_session, sleep=lambda seconds: None)
        return KekaClient(
            rec.keka_company, rec.client_id, rec.client_secret, rec.api_key,
            environment=rec.environment, scope=rec.scope, grant_type=rec.grant_type,
            access_token=rec.access_token, token_expiry_ts=expiry_ts,
            base_url=rec.use_custom_endpoints and rec.custom_base_url or None,
            token_url=rec.use_custom_endpoints and rec.custom_token_url or None,
            token_callback=_store_token, **kwargs)

    def _notify(self, title, message, notif_type='success', sticky=False, reload=False):
        action = {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {'title': title, 'message': message, 'type': notif_type, 'sticky': sticky},
        }
        if reload:
            action['params']['next'] = {'type': 'ir.actions.client', 'tag': 'soft_reload'}
        return action

    # ------------------------------------------------------------------
    # Buttons
    # ------------------------------------------------------------------
    def action_test_connection(self):
        self.ensure_one()
        try:
            client = self._get_client()
            client.authenticate()
            client.request('GET', 'hris/employees', params={'pageNumber': 1, 'pageSize': 1})
        except KekaApiError as exc:
            self.sudo().write({'state': 'error', 'last_error': str(exc)})
            self.message_post(body=self.env._('Connection test failed: %s', exc))
            return self._notify(self.env._('Keka connection failed'), str(exc), 'danger', sticky=True,
                                reload=True)
        super(KekaConnection, self.sudo()).write({
            'state': 'connected', 'last_error': False,
            'connected_on': self.connected_on or fields.Datetime.now(),
            'next_sync_at': self.next_sync_at or fields.Datetime.now(),
        })
        self.message_post(body=self.env._('Connection to Keka company "%s" verified.', self.keka_company))
        return self._notify(self.env._('Connected'),
                            self.env._('Odoo is connected to Keka company "%s".', self.keka_company),
                            reload=True)

    def action_disconnect(self):
        for rec in self:
            super(KekaConnection, rec.sudo()).write({
                'state': 'draft', 'access_token': False, 'token_expiry': False})
            rec.message_post(body=self.env._('Disconnected from Keka.'))
        return True

    def action_sync_now(self):
        self.ensure_one()
        if self.state != 'connected':
            raise UserError(self.env._('Test the connection before running a sync.'))
        logs = self._run_sync()
        failed = logs.filtered(lambda l: l.state in ('failed', 'partial'))
        message = self.env._(
            '%(created)s created, %(updated)s updated, %(failed)s failed in %(runs)s steps.',
            runs=len(logs), created=sum(logs.mapped('created_count')),
            updated=sum(logs.mapped('updated_count')), failed=sum(logs.mapped('failed_count')))
        self.message_post(body=self.env._('Manual sync finished: %s', message))
        return self._notify(self.env._('Keka sync finished'), message,
                            'warning' if failed else 'success', reload=True)

    def action_open_sync_wizard(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': self.env._('Import / Export'),
            'res_model': 'keka.sync.wizard',
            'view_mode': 'form',
            'target': 'new',
            'context': {'default_connection_id': self.id},
        }

    def _action_open(self, model, name, domain=None, views='list,form', ctx=None):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': name,
            'res_model': model,
            'view_mode': views,
            'views': [(False, view) for view in views.split(',')],
            'domain': [('keka_connection_id', '=', self.id)] + (domain or []),
            'context': dict(ctx or {}, create=False),
        }

    def action_view_employees(self):
        return self._action_open('hr.employee', self.env._('Keka Employees'),
                                 views='kanban,list,form')

    def action_view_departments(self):
        return self._action_open('hr.department', self.env._('Keka Departments'),
                                 views='kanban,list,form')

    def action_view_jobs(self):
        return self._action_open('hr.job', self.env._('Keka Job Titles'))

    def action_view_locations(self):
        return self._action_open('hr.work.location', self.env._('Keka Work Locations'))

    def action_view_leave_types(self):
        return self._action_open('hr.leave.type', self.env._('Keka Leave Types'))

    def action_view_leaves(self):
        return self._action_open('hr.leave', self.env._('Keka Leave Requests'),
                                 [('keka_id', '!=', False)])

    def action_view_attendances(self):
        return self._action_open('hr.attendance', self.env._('Keka Attendance'),
                                 [('keka_id', '!=', False)])

    def action_view_balances(self):
        return self._action_open('keka.leave.balance', self.env._('Keka Leave Balances'),
                                 views='list,pivot')

    def action_view_logs(self):
        self.ensure_one()
        action = self.env['ir.actions.act_window']._for_xml_id('zivoit_keka_connector.action_keka_sync_log')
        action['domain'] = [('connection_id', '=', self.id)]
        return action

    def action_view_errors(self):
        action = self.action_view_logs()
        action['domain'] += [('state', 'in', ('failed', 'partial'))]
        return action

    # ------------------------------------------------------------------
    # Sync engine
    # ------------------------------------------------------------------
    @contextmanager
    def _sync_step(self, entity, direction, logs):
        """Create a sync log, run the step inside a savepoint, store the result."""
        stats = {'created': 0, 'updated': 0, 'skipped': 0, 'failed': 0, 'total': 0,
                 'lines': [], 'message': ''}
        started = time.time()
        log = self.env['keka.sync.log'].sudo().create({
            'connection_id': self.id, 'entity': entity, 'direction': direction,
            'started_at': fields.Datetime.now(), 'state': 'running',
        })
        state = 'success'
        try:
            with self.env.cr.savepoint():
                yield stats
        except (KekaApiError, UserError, ValidationError) as exc:
            state = 'failed'
            stats['message'] = str(exc)
            _logger.warning('Keka %s %s failed: %s', entity, direction, exc)
        except Exception as exc:  # noqa: BLE001 - every error must be logged, never lost
            state = 'failed'
            stats['message'] = '%s: %s' % (type(exc).__name__, exc)
            _logger.exception('Keka %s %s crashed', entity, direction)
        if state == 'success' and stats['failed']:
            state = 'partial'
        if state == 'success' and stats.get('skipped_step'):
            state = 'skipped'
        log.write({
            'state': state,
            'ended_at': fields.Datetime.now(),
            'duration': round(time.time() - started, 2),
            'total_count': stats['total'],
            'created_count': stats['created'],
            'updated_count': stats['updated'],
            'skipped_count': stats['skipped'],
            'failed_count': stats['failed'],
            'message': stats['message'],
            'line_ids': [(0, 0, line) for line in stats['lines'][:500]],
        })
        logs.append(log.id)
        self._maybe_commit()

    def _maybe_commit(self):
        if self.env.context.get('keka_auto_commit') and not module.current_test:
            self.env.cr.commit()  # pylint: disable=invalid-commit

    @staticmethod
    def _line(stats, level, message, ref=False, failed=False, skipped=False):
        stats['lines'].append({'level': level, 'keka_ref': ref or False, 'message': message[:2000]})
        if failed:
            stats['failed'] += 1
        if skipped:
            stats['skipped'] += 1

    def _run_record(self, stats, ref, func):
        """Run ``func`` for one record inside its own savepoint."""
        stats['total'] += 1
        try:
            with self.env.cr.savepoint():
                result = func()
        except (UserError, ValidationError, KekaApiError, ValueError) as exc:
            self._line(stats, 'error', str(exc), ref, failed=True)
            return False
        except Exception as exc:  # noqa: BLE001 - savepoint rolled back, keep going
            _logger.exception('Keka record %s failed', ref)
            self._line(stats, 'error', '%s: %s' % (type(exc).__name__, exc), ref, failed=True)
            return False
        if result in ('created', 'updated', 'skipped'):
            stats[result] += 1
        return result

    def _diff(self, record, vals):
        """Return only the values that actually change ``record``."""
        changed = {}
        for name, value in vals.items():
            field = record._fields.get(name)
            if not field:
                continue
            current = record[name]
            if field.type == 'many2one':
                current = current.id
                value = value or False
            elif field.type in ('date', 'datetime'):
                current = current or False
                value = value or False
            elif field.type in ('char', 'text', 'selection'):
                current = current or False
                value = value or False
            elif field.type == 'binary':
                current = current or False
            if current != value:
                changed[name] = value
        return changed

    def _sync_env(self):
        """Environment used to write HR data: superuser, connection company."""
        return self.with_context(
            tracking_disable=False, keka_sync=True, mail_create_nosubscribe=True,
            allowed_company_ids=[self.company_id.id], lang=self.env.user.lang or 'en_US',
        ).sudo()

    def _run_sync(self, entities=None, date_from=None, date_to=None, full=False):
        """Run every enabled step. ``entities`` restricts the steps that run."""
        self.ensure_one()
        conn = self._sync_env()
        logs = []
        client = conn._get_client()
        want = (lambda name: entities is None or name in entities)
        today = fields.Date.context_today(self)
        run_started = fields.Datetime.now()
        cache = {}

        if self.sync_departments and want('department'):
            with conn._sync_step('department', 'import', logs) as stats:
                conn._import_departments(client, stats, full, cache)
        if self.sync_job_titles and want('job'):
            with conn._sync_step('job', 'import', logs) as stats:
                conn._import_job_titles(client, stats)
        if self.sync_locations and want('location'):
            with conn._sync_step('location', 'import', logs) as stats:
                conn._import_locations(client, stats)
        # Odoo changes go out first so that the import never overwrites them
        if self.employee_sync in ('export', 'both') and want('employee'):
            with conn._sync_step('employee', 'export', logs) as stats:
                conn._export_employees(client, stats)
        if self.employee_sync in ('import', 'both') and want('employee'):
            with conn._sync_step('employee', 'import', logs) as stats:
                conn._import_employees(client, stats, full, cache)
        if self.leave_type_sync and want('leave_type'):
            with conn._sync_step('leave_type', 'import', logs) as stats:
                conn._import_leave_types(client, stats)
        if self.leave_sync in ('export', 'both') and want('leave'):
            with conn._sync_step('leave', 'export', logs) as stats:
                conn._export_leaves(client, stats)
        if self.leave_sync in ('import', 'both') and want('leave'):
            leave_from = date_from or self._range_start(self.leave_days_back, today)
            leave_to = date_to or today + timedelta(days=self.leave_days_ahead)
            with conn._sync_step('leave', 'import', logs) as stats:
                conn._import_leaves(client, stats, leave_from, leave_to)
        if self.leave_balance_sync and want('leave_balance'):
            with conn._sync_step('leave_balance', 'import', logs) as stats:
                conn._import_leave_balances(client, stats)
        if self.attendance_sync in ('import', 'both') and want('attendance'):
            att_from = date_from or self._range_start(self.attendance_days_back, today)
            att_to = min(date_to or today, today)
            with conn._sync_step('attendance', 'import', logs) as stats:
                conn._import_attendance(client, stats, att_from, att_to)
        if self.attendance_sync in ('export', 'both') and want('attendance'):
            with conn._sync_step('attendance', 'export', logs) as stats:
                conn._export_attendance(client, stats)

        super(KekaConnection, self.sudo()).write({
            'last_sync_at': run_started,
            'state': 'connected' if not self.env['keka.sync.log'].browse(logs).filtered(
                lambda l: l.state == 'failed' and 'authentication' in (l.message or '').lower())
            else 'error',
        })
        return self.env['keka.sync.log'].browse(logs)

    def _range_start(self, days_back, today):
        start = today - timedelta(days=days_back)
        if not self.last_sync_at and self.import_from_date:
            start = min(start, self.import_from_date)
        return start

    @api.model
    def _cron_sync_all(self):
        now = fields.Datetime.now()
        connections = self.search([
            ('auto_sync', '=', True), ('state', '=', 'connected'),
            '|', ('next_sync_at', '=', False), ('next_sync_at', '<=', now)])
        for conn in connections:
            super(KekaConnection, conn).write({
                'next_sync_at': now + timedelta(minutes=conn.sync_interval)})
            conn._maybe_commit_ctx()
            try:
                conn.with_context(keka_auto_commit=True)._run_sync()
            except Exception:  # noqa: BLE001 - one tenant must not block the others
                _logger.exception('Scheduled Keka sync failed for connection %s', conn.id)
                self.env.cr.rollback()

    def _maybe_commit_ctx(self):
        self.with_context(keka_auto_commit=True)._maybe_commit()

    # ------------------------------------------------------------------
    # Lookup helpers
    # ------------------------------------------------------------------
    def _map(self, model, active_test=True):
        records = self.env[model].with_context(active_test=active_test).search(
            [('keka_connection_id', '=', self.id), ('keka_id', '!=', False)])
        return {rec.keka_id: rec for rec in records}

    def _country(self, code):
        if not code:
            return self.env['res.country']
        code = str(code).strip()
        Country = self.env['res.country']
        country = Country.search([('code', '=ilike', code)], limit=1) if len(code) == 2 else Country
        if not country:
            country = Country.search(['|', ('name', '=ilike', code), ('code', '=ilike', code[:2])], limit=1)
        return country

    def _state(self, name, country):
        if not name or not country:
            return self.env['res.country.state']
        return self.env['res.country.state'].search([
            ('country_id', '=', country.id), '|', ('name', '=ilike', name), ('code', '=ilike', name)],
            limit=1)

    def _to_utc(self, value):
        """Convert a Keka timestamp to a naive UTC datetime for Odoo."""
        if not value:
            return False
        text = str(value).strip().replace('Z', '+00:00')
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError:
            try:
                parsed = datetime.strptime(text[:19], '%Y-%m-%dT%H:%M:%S')
            except ValueError:
                return False
        if parsed.tzinfo is None:
            parsed = pytz.timezone(self.tz or 'UTC').localize(parsed)
        return parsed.astimezone(pytz.utc).replace(tzinfo=None, microsecond=0)

    def _to_keka_local(self, value):
        local = pytz.utc.localize(value).astimezone(pytz.timezone(self.tz or 'UTC'))
        return local.strftime('%Y-%m-%dT%H:%M:%S')

    # ------------------------------------------------------------------
    # Departments, job titles, locations
    # ------------------------------------------------------------------
    def _import_departments(self, client, stats, full=False, cache=None):
        since = not full and self.last_department_sync
        records = client.get_departments(
            last_modified=since and since.strftime('%Y-%m-%dT%H:%M:%SZ') or None)
        started = fields.Datetime.now()
        Department = self.env['hr.department'].with_context(active_test=False)
        existing = self._map('hr.department', active_test=False)
        parents = {}
        for rec in records:
            keka_id = _kid(rec)
            name = _kname(rec, 'name', 'title', 'displayName')
            if not keka_id or not name:
                self._line(stats, 'warning', 'Department without id or name skipped', keka_id,
                           skipped=True)
                continue
            parent = rec.get('parentDepartmentId') or rec.get('parentId') or _kid(
                rec.get('parentDepartment') or rec.get('parent') or {})
            if parent:
                parents[keka_id] = str(parent)

            def _do(rec=rec, keka_id=keka_id, name=name):
                vals = {
                    'name': name,
                    'active': not rec.get('isArchived', False),
                    'company_id': self.company_id.id,
                    'keka_id': keka_id,
                    'keka_connection_id': self.id,
                }
                department = existing.get(keka_id)
                if not department:
                    department = Department.search([
                        ('name', '=ilike', name), ('company_id', 'in', [self.company_id.id, False]),
                        ('keka_id', '=', False)], limit=1)
                if department:
                    changed = self._diff(department, vals)
                    if changed:
                        department.write(changed)
                    existing[keka_id] = department
                    return 'updated' if changed else 'skipped'
                existing[keka_id] = Department.create(vals)
                return 'created'

            self._run_record(stats, keka_id, _do)
        for child_id, parent_id in parents.items():
            child, parent = existing.get(child_id), existing.get(parent_id)
            if child and parent and child.parent_id != parent and child != parent:
                try:
                    with self.env.cr.savepoint():
                        child.parent_id = parent
                except (UserError, ValidationError) as exc:
                    self._line(stats, 'warning', str(exc), child_id)
        # keep raw heads for the manager pass after employees are imported
        (cache if cache is not None else {})['department_heads'] = {
            _kid(rec): [_kid(h) for h in (rec.get('departmentHeads') or rec.get('heads') or [])
                        if _kid(h)]
            for rec in records if _kid(rec)}
        super(KekaConnection, self).write({'last_department_sync': started})

    def _import_job_titles(self, client, stats):
        Job = self.env['hr.job'].with_context(active_test=False)
        existing = self._map('hr.job', active_test=False)
        for rec in client.get_job_titles():
            keka_id = _kid(rec)
            name = _kname(rec, 'title', 'name')
            if not keka_id or not name:
                self._line(stats, 'warning', 'Job title without id or name skipped', keka_id,
                           skipped=True)
                continue

            def _do(keka_id=keka_id, name=name, rec=rec):
                vals = {'name': name, 'keka_id': keka_id, 'keka_connection_id': self.id,
                        'company_id': self.company_id.id}
                if rec.get('description'):
                    vals['description'] = rec['description']
                job = existing.get(keka_id) or Job.search([
                    ('name', '=ilike', name), ('keka_id', '=', False),
                    ('company_id', 'in', [self.company_id.id, False])], limit=1)
                if job:
                    changed = self._diff(job, vals)
                    if changed:
                        job.write(changed)
                    existing[keka_id] = job
                    return 'updated' if changed else 'skipped'
                existing[keka_id] = Job.create(vals)
                return 'created'

            self._run_record(stats, keka_id, _do)

    def _import_locations(self, client, stats):
        Location = self.env['hr.work.location'].with_context(active_test=False)
        existing = self._map('hr.work.location', active_test=False)
        for rec in client.get_locations():
            keka_id = _kid(rec)
            name = _kname(rec, 'name', 'title')
            if not keka_id or not name:
                self._line(stats, 'warning', 'Location without id or name skipped', keka_id,
                           skipped=True)
                continue

            def _do(keka_id=keka_id, name=name, rec=rec):
                address = rec.get('address') or rec
                country = self._country(address.get('countryCode') or address.get('country'))
                partner_vals = {
                    'name': '%s (%s)' % (self.company_id.name, name),
                    'type': 'other',
                    'street': address.get('addressLine1') or False,
                    'street2': address.get('addressLine2') or False,
                    'city': address.get('city') or False,
                    'zip': address.get('zip') or address.get('zipCode') or False,
                    'country_id': country.id or False,
                    'state_id': self._state(address.get('state'), country).id or False,
                    'parent_id': self.company_id.partner_id.id,
                }
                location = existing.get(keka_id) or Location.search([
                    ('name', '=ilike', name), ('keka_id', '=', False),
                    ('company_id', '=', self.company_id.id)], limit=1)
                if location:
                    partner = location.address_id
                    if partner and partner != self.company_id.partner_id:
                        partner_changes = self._diff(partner, partner_vals)
                        partner_changes.pop('name', None)
                        partner_changes.pop('parent_id', None)
                        if partner_changes:
                            partner.write(partner_changes)
                    changed = self._diff(location, {
                        'name': name, 'keka_id': keka_id, 'keka_connection_id': self.id})
                    if changed:
                        location.write(changed)
                    existing[keka_id] = location
                    return 'updated' if changed else 'skipped'
                partner = self.env['res.partner'].create(partner_vals)
                existing[keka_id] = Location.create({
                    'name': name, 'address_id': partner.id, 'location_type': 'office',
                    'company_id': self.company_id.id, 'keka_id': keka_id,
                    'keka_connection_id': self.id,
                })
                return 'created'

            self._run_record(stats, keka_id, _do)

    # ------------------------------------------------------------------
    # Employees
    # ------------------------------------------------------------------
    def _find_employee(self, rec, by_keka):
        keka_id = _kid(rec)
        if keka_id in by_keka:
            return by_keka[keka_id]
        Employee = self.env['hr.employee'].with_context(active_test=False)
        base = [('company_id', '=', self.company_id.id), ('keka_id', '=', False)]
        email = (rec.get('email') or '').strip()
        number = (rec.get('employeeNumber') or '').strip()
        mode = self.match_employee_by
        if mode in ('email', 'email_number') and email:
            employee = Employee.search(base + [('work_email', '=ilike', email)], limit=1)
            if employee:
                return employee
        if mode in ('number', 'email_number') and number:
            employee = Employee.search(base + ['|', ('keka_employee_number', '=', number),
                                               ('barcode', '=', number)], limit=1)
            if employee:
                return employee
        return Employee

    def _employee_vals(self, rec, maps):
        first = (rec.get('firstName') or '').strip()
        last = (rec.get('lastName') or '').strip()
        middle = (rec.get('middleName') or '').strip()
        name = (rec.get('displayName') or ' '.join(p for p in (first, middle, last) if p)).strip()
        relieved = _enum(rec.get('employmentStatus'), {0: 'working', 1: 'relieved'}, 'working')
        exit_date = _kdate(rec.get('exitDate'))
        if exit_date and exit_date <= fields.Date.context_today(self):
            relieved = 'relieved'
        vals = {
            'name': name or rec.get('email') or rec.get('employeeNumber'),
            'work_email': (rec.get('email') or '').strip() or False,
            'mobile_phone': rec.get('mobilePhone') or False,
            'work_phone': rec.get('workPhone') or False,
            'private_email': rec.get('personalEmail') or False,
            'private_phone': rec.get('homePhone') or False,
            'birthday': _kdate(rec.get('dateOfBirth')),
            'company_id': self.company_id.id,
            'keka_id': _kid(rec),
            'keka_connection_id': self.id,
            'keka_employee_number': rec.get('employeeNumber') or False,
            'keka_attendance_number': rec.get('attendanceNumber') or False,
            'keka_joining_date': _kdate(rec.get('joiningDate') or rec.get('dateJoined')),
            'keka_exit_date': exit_date,
            'keka_employment_status': relieved,
            'keka_first_name': first or False,
            'keka_last_name': last or False,
        }
        gender = _enum(rec.get('gender'), KEKA_GENDER)
        if gender:
            vals['sex'] = gender
        job = rec.get('jobTitle') or {}
        job_id = _kid(job) if isinstance(job, dict) else False
        if job_id:
            job_rec = maps['job'].get(job_id)
            if not job_rec and _kname(job, 'title', 'name'):
                job_rec = self.env['hr.job'].create({
                    'name': _kname(job, 'title', 'name'), 'keka_id': job_id,
                    'keka_connection_id': self.id, 'company_id': self.company_id.id})
                maps['job'][job_id] = job_rec
            if job_rec:
                vals['job_id'] = job_rec.id
                vals['job_title'] = job_rec.name
        elif isinstance(job, str) and job:
            vals['job_title'] = job
        group_ids = [_kid(g) for g in (rec.get('groups') or []) if _kid(g)]
        for key in ('department', 'departmentId'):
            if rec.get(key):
                group_ids.insert(0, _kid(rec[key]) if isinstance(rec[key], dict) else str(rec[key]))
        for gid in group_ids:
            if gid in maps['department']:
                vals['department_id'] = maps['department'][gid].id
                break
        location_ids = list(group_ids)
        for key in ('location', 'locationId'):
            if rec.get(key):
                location_ids.insert(0, _kid(rec[key]) if isinstance(rec[key], dict) else str(rec[key]))
        for lid in location_ids:
            if lid in maps['location']:
                vals['work_location_id'] = maps['location'][lid].id
                break
        address = rec.get('currentAddress') or {}
        if address and any(address.get(k) for k in ('addressLine1', 'city', 'zip')):
            country = self._country(address.get('countryCode'))
            vals.update({
                'private_street': address.get('addressLine1') or False,
                'private_street2': address.get('addressLine2') or False,
                'private_city': address.get('city') or False,
                'private_zip': address.get('zip') or False,
                'private_country_id': country.id or False,
                'private_state_id': self._state(address.get('state'), country).id or False,
            })
        return vals, relieved

    def _import_photo(self, employee, rec):
        image = rec.get('image') or {}
        thumbs = image.get('thumbs') or {}
        url = thumbs.get('200x200') or thumbs.get('50x50')
        if not url or employee.image_1920:
            return
        import base64
        import requests
        try:
            response = requests.get(url, timeout=20)
            if response.ok and response.headers.get('Content-Type', '').startswith('image'):
                employee.image_1920 = base64.b64encode(response.content)
        except requests.RequestException:
            _logger.info('Could not download Keka photo for %s', employee.name)

    def _import_employees(self, client, stats, full=False, cache=None):
        since = not full and self.last_employee_sync
        records = client.get_employees(
            last_modified=since and since.strftime('%Y-%m-%dT%H:%M:%SZ') or None)
        started = fields.Datetime.now()
        Employee = self.env['hr.employee'].with_context(active_test=False, keka_sync=True)
        maps = {
            'job': self._map('hr.job', active_test=False),
            'department': self._map('hr.department', active_test=False),
            'location': self._map('hr.work.location', active_test=False),
        }
        by_keka = self._map('hr.employee', active_test=False)
        for rec in records:
            keka_id = _kid(rec)
            if not keka_id:
                self._line(stats, 'warning', 'Employee without id skipped', skipped=True)
                continue
            ref = rec.get('employeeNumber') or keka_id

            def _do(rec=rec, keka_id=keka_id):
                employee = self._find_employee(rec, by_keka)
                if employee and employee.keka_push_pending and self.employee_sync in ('export', 'both'):
                    by_keka[keka_id] = employee
                    self._line(stats, 'info', 'Odoo changes not yet accepted by Keka, import skipped',
                               rec.get('employeeNumber'))
                    return 'skipped'
                vals, status = self._employee_vals(rec, maps)
                vals['keka_last_sync'] = fields.Datetime.now()
                vals['keka_push_pending'] = False
                if employee:
                    if status == 'relieved' and self.archive_relieved and employee.active:
                        vals['active'] = False
                    elif status == 'working' and not employee.active:
                        vals['active'] = True
                    changed = self._diff(employee, vals)
                    only_marker = set(changed) <= {'keka_last_sync', 'keka_push_pending'}
                    employee.write(changed)
                    by_keka[keka_id] = employee
                    result = 'skipped' if only_marker else 'updated'
                else:
                    if status == 'relieved' and self.archive_relieved:
                        vals['active'] = False
                    employee = Employee.create(vals)
                    by_keka[keka_id] = employee
                    result = 'created'
                if self.import_photos:
                    self._import_photo(employee, rec)
                return result

            self._run_record(stats, ref, _do)
        if self.sync_managers:
            self._link_managers(records, by_keka, stats, (cache or {}).get('department_heads') or {})
        super(KekaConnection, self).write({'last_employee_sync': started})

    def _link_managers(self, records, by_keka, stats, heads=None):
        for rec in records:
            employee = by_keka.get(_kid(rec))
            if not employee:
                continue
            vals = {}
            manager = by_keka.get(_kid(rec.get('reportsTo') or {}))
            if manager and manager != employee:
                vals['parent_id'] = manager.id
            coach = by_keka.get(_kid(rec.get('dottedLineManager') or {}))
            if coach and coach != employee:
                vals['coach_id'] = coach.id
            changed = self._diff(employee, vals)
            if changed:
                try:
                    with self.env.cr.savepoint():
                        employee.with_context(keka_sync=True).write(changed)
                except (UserError, ValidationError) as exc:
                    self._line(stats, 'warning', str(exc), rec.get('employeeNumber'))
        heads = heads or {}
        departments = self._map('hr.department', active_test=False)
        for dep_id, head_ids in heads.items():
            department = departments.get(dep_id)
            head = next((by_keka[h] for h in head_ids if h in by_keka), None)
            if department and head and department.manager_id != head:
                department.manager_id = head

    def _employee_payload(self, employee, create=False):
        parts = (employee.name or '').split(' ', 1)
        first = employee.keka_first_name or parts[0]
        last = employee.keka_last_name or (parts[1] if len(parts) > 1 else '')
        if create:
            payload = {
                'EmployeeNumber': employee.keka_employee_number or employee.barcode or False,
                'DisplayName': employee.name,
                'FirstName': first,
                'LastName': last,
                'Email': employee.work_email,
                'Gender': ODOO_GENDER.get(employee.sex, 0),
                'DateOfBirth': employee.birthday and employee.birthday.isoformat() or None,
                'DateJoined': (employee.keka_joining_date or fields.Date.context_today(self)).isoformat(),
            }
            if employee.department_id.keka_id:
                payload['department'] = employee.department_id.keka_id
            if employee.job_id.keka_id:
                payload['JobTitle'] = employee.job_id.keka_id
            if employee.work_location_id.keka_id:
                payload['Location'] = employee.work_location_id.keka_id
            return {k: v for k, v in payload.items() if v not in (False, None, '')}
        payload = {
            'displayName': employee.name,
            'firstName': first,
            'lastName': last,
            'workPhone': employee.work_phone or None,
            'personalEmail': employee.private_email or None,
            'dateOfBirth': employee.birthday and employee.birthday.isoformat() or None,
            'gender': ODOO_GENDER.get(employee.sex, 0),
        }
        if employee.private_street or employee.private_city:
            payload['currentAddress'] = {
                'addressLine1': employee.private_street or '',
                'addressLine2': employee.private_street2 or '',
                'countryCode': employee.private_country_id.code or '',
                'city': employee.private_city or '',
                'state': employee.private_state_id.name or '',
                'zip': employee.private_zip or '',
            }
        return {k: v for k, v in payload.items() if v is not None}

    @staticmethod
    def _returned_id(response):
        data = response.get('data') if isinstance(response, dict) else response
        if isinstance(data, dict):
            return _kid(data)
        if isinstance(data, list) and data:
            return _kid(data[0]) if isinstance(data[0], dict) else str(data[0])
        return data and str(data) or False

    def _export_employees(self, client, stats, employees=None):
        Employee = self.env['hr.employee'].with_context(keka_sync=True)
        if employees is None:
            employees = Employee.search([
                ('company_id', '=', self.company_id.id),
                '|',
                '&', ('keka_id', '=', False), ('keka_create_in_keka', '=', True),
                '&', ('keka_connection_id', '=', self.id), ('keka_push_pending', '=', True)])
        for employee in employees:
            def _do(employee=employee):
                if not employee.keka_id:
                    if not employee.work_email:
                        raise UserError(self.env._('A work email is required to create %s in Keka.',
                                                   employee.name))
                    response = client.create_employee(self._employee_payload(employee, create=True))
                    new_id = self._returned_id(response)
                    employee.write({
                        'keka_id': new_id, 'keka_connection_id': self.id,
                        'keka_push_pending': False, 'keka_push_error': False,
                        'keka_last_sync': fields.Datetime.now(),
                    })
                    return 'created'
                client.update_personal_details(employee.keka_id, self._employee_payload(employee))
                job_payload = {}
                if employee.job_id.keka_id:
                    job_payload['jobTitle'] = employee.job_id.keka_id
                if employee.work_location_id.keka_id:
                    job_payload['location'] = employee.work_location_id.keka_id
                if employee.parent_id.keka_id:
                    job_payload['reportingManager'] = employee.parent_id.keka_id
                if employee.keka_attendance_number:
                    job_payload['attendanceNumber'] = employee.keka_attendance_number
                if job_payload:
                    client.update_job_details(employee.keka_id, job_payload)
                employee.write({'keka_push_pending': False, 'keka_push_error': False,
                                'keka_last_sync': fields.Datetime.now()})
                return 'updated'

            if self._run_record(stats, employee.name, _do) is False:
                employee.write({'keka_push_error': stats['lines'][-1]['message']})

    # ------------------------------------------------------------------
    # Leave types, leave requests, balances
    # ------------------------------------------------------------------
    def _import_leave_types(self, client, stats):
        LeaveType = self.env['hr.leave.type'].with_context(active_test=False)
        existing = self._map('hr.leave.type', active_test=False)
        for rec in client.get_leave_types():
            keka_id = _kid(rec)
            name = _kname(rec, 'name', 'title')
            if not keka_id or not name:
                self._line(stats, 'warning', 'Leave type without id or name skipped', keka_id,
                           skipped=True)
                continue

            def _do(keka_id=keka_id, name=name, rec=rec):
                leave_type = existing.get(keka_id) or LeaveType.search([
                    ('name', '=ilike', name), ('keka_id', '=', False),
                    ('company_id', 'in', [self.company_id.id, False])], limit=1)
                vals = {'name': name, 'keka_id': keka_id, 'keka_connection_id': self.id,
                        'keka_is_paid': bool(rec.get('isPaid', True))}
                if leave_type:
                    changed = self._diff(leave_type, vals)
                    if changed:
                        leave_type.write(changed)
                    existing[keka_id] = leave_type
                    return 'updated' if changed else 'skipped'
                vals.update({
                    'requires_allocation': False,
                    'leave_validation_type': self.leave_type_validation,
                    'request_unit': 'half_day',
                    'time_type': 'leave',
                    'company_id': self.company_id.id,
                })
                existing[keka_id] = LeaveType.create(vals)
                return 'created'

            self._run_record(stats, keka_id, _do)

    def _leave_type_for(self, rec, type_map):
        selections = rec.get('selection') or rec.get('leaveTypes') or []
        candidates = []
        for item in selections:
            candidates.append((item.get('leaveTypeIdentifier') or item.get('leaveTypeId'),
                               item.get('leaveTypeName')))
        candidates.append((rec.get('leaveTypeIdentifier') or rec.get('leaveTypeId'),
                           rec.get('leaveTypeName')))
        for type_id, type_name in candidates:
            if type_id and str(type_id) in type_map:
                return type_map[str(type_id)]
        for type_id, type_name in candidates:
            if type_id and type_name:
                leave_type = self.env['hr.leave.type'].create({
                    'name': type_name, 'keka_id': str(type_id), 'keka_connection_id': self.id,
                    'requires_allocation': False, 'request_unit': 'half_day',
                    'leave_validation_type': self.leave_type_validation,
                    'company_id': self.company_id.id,
                })
                type_map[str(type_id)] = leave_type
                return leave_type
        return self.env['hr.leave.type']

    def _employee_for(self, rec, by_keka, by_number):
        keka_id = str(rec.get('employeeIdentifier') or rec.get('employeeId') or '')
        if keka_id in by_keka:
            return by_keka[keka_id]
        number = rec.get('employeeNumber')
        return by_number.get(number) if number else None

    def _employee_maps(self):
        by_keka = self._map('hr.employee', active_test=False)
        by_number = {e.keka_employee_number: e for e in by_keka.values() if e.keka_employee_number}
        return by_keka, by_number

    def _apply_leave_status(self, leave, target):
        if not target or leave.state == target:
            return False
        leave = leave.sudo().with_context(leave_skip_state_check=True, mail_activity_automation_skip=True)
        if target == 'validate' and leave.state in ('confirm', 'validate1'):
            leave._action_validate(check_state=False)
        elif target == 'refuse' and leave.state in ('confirm', 'validate1', 'validate'):
            leave.action_refuse()
        elif target == 'cancel' and leave.state in ('confirm', 'validate1', 'validate'):
            leave._force_cancel(self.env._('Cancelled in Keka'), notify_responsibles=False)
        elif target == 'confirm' and leave.state in ('refuse', 'cancel'):
            leave.write({'state': 'confirm'})
        else:
            return False
        return True

    def _import_leaves(self, client, stats, date_from, date_to):
        Leave = self.env['hr.leave'].with_context(
            active_test=False, leave_skip_date_check=True, mail_activity_automation_skip=True,
            keka_sync=True, leave_fast_create=True)
        by_keka, by_number = self._employee_maps()
        type_map = self._map('hr.leave.type', active_test=False)
        records = client.get_leave_requests(date_from, date_to)
        existing = {leave.keka_id: leave for leave in Leave.search([
            ('keka_connection_id', '=', self.id), ('keka_id', '!=', False)])}
        for rec in records:
            keka_id = _kid(rec)
            if not keka_id:
                continue
            status_code = rec.get('status')
            target = _enum(status_code, LEAVE_STATUS, 'confirm')
            status_label = _enum(status_code, LEAVE_STATUS_LABEL, 'pending')

            def _do(rec=rec, keka_id=keka_id, target=target, status_label=status_label):
                employee = self._employee_for(rec, by_keka, by_number)
                if not employee:
                    raise UserError(self.env._(
                        'Employee %s is not imported yet. Run the employee sync first.',
                        rec.get('employeeNumber') or rec.get('employeeIdentifier')))
                leave_type = self._leave_type_for(rec, type_map)
                if not leave_type:
                    raise UserError(self.env._('Leave type of request %s is unknown.', keka_id))
                date_start, date_end = _kdate(rec.get('fromDate')), _kdate(rec.get('toDate'))
                if not date_start or not date_end:
                    raise UserError(self.env._('Leave request %s has no dates.', keka_id))
                from_session = _enum(rec.get('fromSession'), {0: 'am', 1: 'pm'}, 'am')
                to_session = _enum(rec.get('toSession'), {0: 'am', 1: 'pm'}, 'pm')
                vals = {
                    'employee_id': employee.id,
                    'holiday_status_id': leave_type.id,
                    'request_date_from': date_start,
                    'request_date_to': date_end,
                    'request_date_from_period': from_session,
                    'request_date_to_period': to_session,
                    'private_name': rec.get('note') or rec.get('reason') or leave_type.name,
                    'keka_id': keka_id,
                    'keka_connection_id': self.id,
                    'keka_status': status_label,
                    'keka_push_state': 'done',
                    'keka_last_sync': fields.Datetime.now(),
                }
                leave = existing.get(keka_id)
                if leave:
                    changed = self._diff(leave, {k: vals[k] for k in ('keka_status',)})
                    date_keys = ('request_date_from', 'request_date_to', 'holiday_status_id',
                                 'request_date_from_period', 'request_date_to_period')
                    date_changes = self._diff(leave, {k: vals[k] for k in date_keys})
                    if date_changes and leave.state not in ('validate', 'validate1'):
                        changed.update(date_changes)
                    if changed:
                        leave.with_context(leave_skip_state_check=True).write(changed)
                    status_changed = self._apply_leave_status(leave, target)
                    return 'updated' if (changed or status_changed) else 'skipped'
                if target in ('refuse', 'cancel') and not self.import_closed_leaves:
                    return 'skipped'
                leave = Leave.create(vals)
                existing[keka_id] = leave
                self._apply_leave_status(leave, target)
                return 'created'

            self._run_record(stats, keka_id, _do)

    def _export_leaves(self, client, stats, leaves=None):
        if leaves is None:
            leaves = self.env['hr.leave'].search([
                ('keka_id', '=', False),
                ('employee_id.keka_connection_id', '=', self.id),
                ('employee_id.keka_id', '!=', False),
                ('holiday_status_id.keka_id', '!=', False),
                ('state', 'in', ('confirm', 'validate1', 'validate')),
                ('keka_push_state', 'in', (False, 'pending')),
            ])
        for leave in leaves:
            def _do(leave=leave):
                if not leave.employee_id.keka_id or not leave.holiday_status_id.keka_id:
                    raise UserError(self.env._(
                        'The employee and the time off type must both be linked to Keka.'))
                half = leave.request_unit_half
                from_period = half and leave.request_date_from_period or 'am'
                to_period = half and leave.request_date_to_period or 'pm'
                payload = {
                    'employeeId': leave.employee_id.keka_id,
                    'requestedBy': leave.employee_id.keka_id,
                    'fromDate': leave.request_date_from.isoformat(),
                    'toDate': leave.request_date_to.isoformat(),
                    'fromSession': 0 if from_period == 'am' else 1,
                    'toSession': 0 if to_period == 'am' else 1,
                    'leaveTypeId': leave.holiday_status_id.keka_id,
                    'reason': leave.private_name or leave.holiday_status_id.name,
                    'note': self.env._('Created from Odoo (%s)', leave.display_name),
                }
                response = client.create_leave_request(payload)
                leave.with_context(leave_skip_state_check=True).write({
                    'keka_id': self._returned_id(response) or False,
                    'keka_connection_id': self.id,
                    'keka_push_state': 'done',
                    'keka_push_error': False,
                    'keka_status': 'pending',
                    'keka_last_sync': fields.Datetime.now(),
                })
                return 'created'

            if self._run_record(stats, leave.display_name, _do) is False:
                leave.with_context(leave_skip_state_check=True).write({
                    'keka_push_state': 'failed', 'keka_push_error': stats['lines'][-1]['message']})

    def _import_leave_balances(self, client, stats):
        Balance = self.env['keka.leave.balance']
        by_keka, by_number = self._employee_maps()
        type_map = self._map('hr.leave.type', active_test=False)
        records = client.get_leave_balances()
        Balance.search([('keka_connection_id', '=', self.id)]).unlink()
        now = fields.Datetime.now()
        vals_list = []
        for rec in records:
            employee = self._employee_for(rec, by_keka, by_number)
            entries = (rec.get('leaveBalance') or rec.get('leaveBalances') or rec.get('balances')
                       or rec.get('leaveTypes') or [rec])
            for entry in entries:
                stats['total'] += 1
                if not employee:
                    self._line(stats, 'warning', 'Balance for an employee not imported yet',
                               rec.get('employeeNumber') or rec.get('employeeIdentifier'), skipped=True)
                    continue
                type_id = str(entry.get('leaveTypeIdentifier') or entry.get('leaveTypeId') or '')
                leave_type = type_map.get(type_id, self.env['hr.leave.type'])

                def num(*keys):
                    for key in keys:
                        if entry.get(key) is not None:
                            try:
                                return float(entry[key])
                            except (TypeError, ValueError):
                                return 0.0
                    return 0.0

                vals_list.append({
                    'keka_connection_id': self.id,
                    'employee_id': employee.id,
                    'leave_type_id': leave_type.id or False,
                    'keka_leave_type_name': entry.get('leaveTypeName') or leave_type.name or type_id,
                    'available': num('availableBalance', 'balance', 'available'),
                    'accrued': num('accruedAmount', 'accrued', 'totalAccrued'),
                    'consumed': num('consumedAmount', 'consumed', 'totalConsumed'),
                    'annual_quota': num('annualQuota', 'quota', 'annualEntitlement'),
                    'last_sync': now,
                })
        Balance.create(vals_list)
        stats['created'] += len(vals_list)

    # ------------------------------------------------------------------
    # Attendance
    # ------------------------------------------------------------------
    def _import_attendance(self, client, stats, date_from, date_to):
        Attendance = self.env['hr.attendance'].with_context(keka_sync=True)
        by_keka, by_number = self._employee_maps()
        records = client.get_attendance(date_from, date_to)
        today = fields.Date.context_today(self)
        for rec in records:
            employee = self._employee_for(rec, by_keka, by_number)
            day = _kdate(rec.get('attendanceDate'))
            keka_id = _kid(rec) or '%s-%s' % (rec.get('employeeIdentifier'), day)

            def _do(rec=rec, employee=employee, day=day, keka_id=keka_id):
                if not employee:
                    raise UserError(self.env._(
                        'Employee %s is not imported yet.',
                        rec.get('employeeNumber') or rec.get('employeeIdentifier')))
                first_in = self._to_utc((rec.get('firstInOfTheDay') or {}).get('timestamp'))
                last_out = self._to_utc((rec.get('lastOutOfTheDay') or {}).get('timestamp'))
                if not first_in:
                    return 'skipped'  # absent, holiday or weekly off
                if last_out and last_out <= first_in:
                    last_out = False
                if not last_out and day and day < today and self.skip_open_attendance:
                    self._line(stats, 'info', 'No punch-out on %s, day skipped' % day,
                               rec.get('employeeNumber'))
                    return 'skipped'
                vals = {
                    'employee_id': employee.id,
                    'check_in': first_in,
                    'check_out': last_out,
                    'keka_id': keka_id,
                    'keka_connection_id': self.id,
                    'keka_day_type': _enum(rec.get('dayType'), DAY_TYPES, 'working'),
                    'keka_effective_hours': rec.get('totalEffectiveHours') or 0.0,
                    'keka_gross_hours': rec.get('totalGrossHours') or 0.0,
                    'keka_in_pushed': True,
                    'keka_out_pushed': True,
                }
                attendance = Attendance.search([('keka_id', '=', keka_id),
                                                ('keka_connection_id', '=', self.id)], limit=1)
                if attendance:
                    changed = self._diff(attendance, vals)
                    if changed:
                        attendance.write(changed)
                    return 'updated' if changed else 'skipped'
                Attendance.create(vals)
                return 'created'

            self._run_record(stats, rec.get('employeeNumber') or keka_id, _do)

    def _export_attendance(self, client, stats):
        if not (self.ingestion_url and self.sudo().ingestion_api_key and self.device_identifier):
            stats['skipped_step'] = True
            stats['message'] = self.env._(
                'Punch push needs the Punch Ingestion URL, the X-API-Key and the Device Identifier '
                'issued by Keka support (Attendance Log Ingestion API).')
            return
        limit_date = fields.Datetime.now() - timedelta(days=30)
        attendances = self.env['hr.attendance'].search([
            ('keka_id', '=', False),
            ('employee_id.keka_connection_id', '=', self.id),
            ('check_in', '>=', limit_date),
            '|', ('keka_in_pushed', '=', False),
            '&', ('check_out', '!=', False), ('keka_out_pushed', '=', False),
        ], order='check_in')
        punches, pushed = [], []
        for attendance in attendances:
            number = attendance.employee_id.keka_attendance_number
            stats['total'] += 1
            if not number:
                self._line(stats, 'warning', 'Employee %s has no Keka attendance number'
                           % attendance.employee_id.name, skipped=True)
                continue
            marks = {}
            if not attendance.keka_in_pushed:
                punches.append({'DeviceIdentifier': self.device_identifier,
                                'EmployeeAttendanceNumber': number,
                                'Timestamp': self._to_keka_local(attendance.check_in),
                                'Status': 0})
                marks['keka_in_pushed'] = True
            if attendance.check_out and not attendance.keka_out_pushed:
                punches.append({'DeviceIdentifier': self.device_identifier,
                                'EmployeeAttendanceNumber': number,
                                'Timestamp': self._to_keka_local(attendance.check_out),
                                'Status': 1})
                marks['keka_out_pushed'] = True
            pushed.append((attendance, marks))
        if not punches:
            return
        client.push_punches(self.ingestion_url, self.sudo().ingestion_api_key, punches)
        for attendance, marks in pushed:
            attendance.with_context(keka_sync=True).write(marks)
            stats['created'] += 1
        stats['message'] = self.env._('%s punches sent to Keka.', len(punches))
