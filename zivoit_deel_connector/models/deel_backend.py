# -*- coding: utf-8 -*-
import json
import logging
import time
import uuid
from datetime import datetime, timedelta

from odoo import _, api, fields, models
from odoo.exceptions import UserError

from .deel_api import DEEL_BASE_URLS, DeelApiError, DeelClient, DeelDemoClient

_logger = logging.getLogger(__name__)

CONTRACT_TYPES = [
    ('eor', 'Employer of Record (EOR)'),
    ('global_payroll', 'Global Payroll'),
    ('employee', 'Direct Employee'),
    ('fixed_rate', 'Contractor - Fixed Rate'),
    ('pay_as_you_go_time_based', 'Contractor - Pay As You Go'),
    ('ongoing_time_based', 'Contractor - Ongoing Time Based'),
    ('fixed_term_time_based', 'Contractor - Fixed Term Time Based'),
    ('milestones', 'Contractor - Milestones'),
    ('payg_milestones', 'Contractor - PAYG Milestones'),
    ('payg_tasks', 'Contractor - PAYG Tasks'),
    ('other', 'Other'),
]
TIME_BASED_TYPES = ('pay_as_you_go_time_based', 'ongoing_time_based', 'fixed_term_time_based')
SYNC_STEPS = [
    ('departments', '_sync_departments'),
    ('legal_entities', '_sync_legal_entities'),
    ('people', '_sync_people'),
    ('contracts', '_sync_contracts'),
    ('invoices', '_sync_invoices'),
    ('deel_fee_invoices', '_sync_deel_fee_invoices'),
    ('timesheets', '_sync_timesheets'),
    ('push_timesheets', '_push_timesheets'),
    ('time_off', '_sync_time_off'),
]


def to_date(value):
    """Parse 'YYYY-MM-DD' or ISO-8601 datetimes returned by Deel."""
    if not value:
        return False
    if isinstance(value, datetime):
        return value.date()
    try:
        return fields.Date.to_date(str(value)[:10])
    except (ValueError, TypeError):
        return False


def to_float(value):
    try:
        return float(value or 0.0)
    except (TypeError, ValueError):
        return 0.0


def dig(data, *keys, default=None):
    """Safe nested dict access: dig(d, 'a', 'b')."""
    for key in keys:
        if not isinstance(data, dict):
            return default
        data = data.get(key)
    return default if data is None else data


class DeelBackend(models.Model):
    _name = 'deel.backend'
    _description = 'Deel Connection'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _order = 'sequence, id'

    name = fields.Char(required=True, default='Deel', tracking=True)
    sequence = fields.Integer(default=10)
    active = fields.Boolean(default=True)
    color = fields.Integer()
    company_id = fields.Many2one('res.company', required=True, default=lambda s: s.env.company)
    currency_id = fields.Many2one(related='company_id.currency_id')

    # ---- connection -------------------------------------------------------
    environment = fields.Selection([
        ('production', 'Production'),
        ('sandbox', 'Sandbox'),
        ('demo', 'Demo (offline sample data)'),
    ], required=True, default='sandbox', tracking=True)
    api_base_url = fields.Char(
        string='API Base URL', compute='_compute_api_base_url', store=True, readonly=False,
        help='Deel REST API v2 base URL. Filled automatically from the environment.')
    api_token = fields.Char(
        string='API Token', groups='zivoit_deel_connector.group_deel_manager', copy=False,
        help='Organization token created in Deel: Apps & Perks > Developer Center > API tokens.')
    state = fields.Selection([
        ('draft', 'Not Connected'),
        ('connected', 'Connected'),
        ('error', 'Error'),
    ], default='draft', required=True, tracking=True, copy=False)
    organization_name = fields.Char(readonly=True, copy=False)
    connection_message = fields.Text(readonly=True, copy=False)
    request_timeout = fields.Integer(default=30)
    max_retries = fields.Integer(default=3, help='Retries on HTTP 429 / 5xx with exponential back-off.')

    # ---- what to sync ------------------------------------------------------
    sync_departments = fields.Boolean(string='Departments', default=True)
    sync_legal_entities = fields.Boolean(string='Legal Entities', default=True)
    sync_people = fields.Boolean(string='People / Employees', default=True)
    sync_contracts = fields.Boolean(string='Contracts', default=True)
    sync_invoices = fields.Boolean(string='Worker Invoices', default=True)
    sync_deel_fee_invoices = fields.Boolean(string='Deel Fee Invoices', default=True)
    sync_timesheets = fields.Boolean(string='Pull Timesheets', default=True)
    push_timesheets_enabled = fields.Boolean(
        string='Push Odoo Timesheets', default=False,
        help='Send Odoo timesheet lines of contractors on time-based contracts to Deel.')
    sync_time_off = fields.Boolean(string='Time Off', default=True)

    # ---- employees -------------------------------------------------------
    create_missing_employees = fields.Boolean(default=True)
    match_employee_by_email = fields.Boolean(default=True)
    create_contractor_partners = fields.Boolean(
        default=True, help='Create a vendor (contact) for each contractor so bills are issued to them.')

    # ---- accounting --------------------------------------------------------
    create_vendor_bills = fields.Boolean(default=True)
    bill_trigger = fields.Selection([
        ('paid', 'Paid invoices only'),
        ('approved', 'Approved, processing or paid invoices'),
    ], default='paid', required=True)
    auto_post_bills = fields.Boolean(default=False)
    purchase_journal_id = fields.Many2one(
        'account.journal', domain="[('type', '=', 'purchase'), ('company_id', '=', company_id)]")
    expense_account_id = fields.Many2one(
        'account.account', string='Workforce Expense Account',
        domain="[('account_type', 'in', ('expense', 'expense_direct_cost'))]")
    fee_account_id = fields.Many2one(
        'account.account', string='Deel Fee Account',
        domain="[('account_type', 'in', ('expense', 'expense_direct_cost'))]")
    deel_partner_id = fields.Many2one(
        'res.partner', string='Deel Vendor',
        help='Vendor used for Deel fee invoices and EOR / payroll invoices.')

    # ---- timesheets -------------------------------------------------------
    timesheet_push_from = fields.Date(default=lambda s: fields.Date.today().replace(day=1))

    # ---- webhooks ---------------------------------------------------------
    webhook_enabled = fields.Boolean(default=True)
    webhook_token = fields.Char(default=lambda s: uuid.uuid4().hex, copy=False, readonly=True)
    webhook_signing_key = fields.Char(groups='zivoit_deel_connector.group_deel_manager', copy=False)
    webhook_url = fields.Char(compute='_compute_webhook_url')

    # ---- scheduling -------------------------------------------------------
    auto_sync = fields.Boolean(default=True)
    sync_interval_hours = fields.Integer(default=6)
    last_sync_date = fields.Datetime(readonly=True, copy=False)
    last_sync_state = fields.Selection([
        ('success', 'Success'), ('warning', 'Warning'), ('failed', 'Failed')], readonly=True, copy=False)
    invoices_since = fields.Date(
        string='Import Invoices Issued From',
        default=lambda s: fields.Date.today() - timedelta(days=365))

    # ---- counters -----------------------------------------------------------
    employee_count = fields.Integer(compute='_compute_counts')
    contract_count = fields.Integer(compute='_compute_counts')
    invoice_count = fields.Integer(compute='_compute_counts')
    bill_count = fields.Integer(compute='_compute_counts')
    timesheet_count = fields.Integer(compute='_compute_counts')
    time_off_count = fields.Integer(compute='_compute_counts')
    log_count = fields.Integer(compute='_compute_counts')
    webhook_count = fields.Integer(compute='_compute_counts')
    legal_entity_count = fields.Integer(compute='_compute_counts')
    total_spend = fields.Monetary(compute='_compute_counts', currency_field='currency_id')
    country_count = fields.Integer(compute='_compute_counts')

    _webhook_token_uniq = models.Constraint('UNIQUE (webhook_token)', 'The webhook token must be unique.')

    # ======================================================================
    # computes
    # ======================================================================
    @api.depends('environment')
    def _compute_api_base_url(self):
        for rec in self:
            rec.api_base_url = DEEL_BASE_URLS.get(rec.environment, 'demo://deel')

    def _compute_webhook_url(self):
        base = self.env['ir.config_parameter'].sudo().get_param('web.base.url', '')
        for rec in self:
            rec.webhook_url = '%s/deel/webhook/%s' % (base.rstrip('/'), rec.webhook_token or '')

    def _compute_counts(self):
        Employee = self.env['hr.employee'].sudo()
        for rec in self:
            contracts = self.env['deel.contract'].search([('backend_id', '=', rec.id)])
            invoices = self.env['deel.invoice'].search([('backend_id', '=', rec.id)])
            rec.employee_count = Employee.search_count([('deel_backend_id', '=', rec.id)])
            rec.contract_count = len(contracts)
            rec.invoice_count = len(invoices)
            rec.bill_count = len(invoices.filtered('move_id'))
            rec.timesheet_count = self.env['deel.timesheet'].search_count([('backend_id', '=', rec.id)])
            rec.time_off_count = self.env['deel.time.off'].search_count([('backend_id', '=', rec.id)])
            rec.log_count = self.env['deel.sync.log'].search_count([('backend_id', '=', rec.id)])
            rec.webhook_count = self.env['deel.webhook.event'].search_count([('backend_id', '=', rec.id)])
            rec.legal_entity_count = self.env['deel.legal.entity'].search_count([('backend_id', '=', rec.id)])
            rec.total_spend = sum(invoices.filtered(lambda i: i.status == 'paid').mapped('total_company_currency'))
            rec.country_count = len(contracts.mapped('country_id'))

    # ======================================================================
    # client helpers
    # ======================================================================
    def _get_client(self):
        self.ensure_one()
        if self.environment == 'demo':
            return DeelDemoClient()
        token = self.sudo().api_token
        if not token:
            raise UserError(_('Please enter the Deel API token on connection "%s".', self.name))
        return DeelClient(self.api_base_url, token, timeout=self.request_timeout or 30,
                          max_retries=self.max_retries)

    def _get_currency(self, code):
        if not code:
            return self.company_id.currency_id
        currency = self.env['res.currency'].with_context(active_test=False).search(
            [('name', '=', str(code).upper())], limit=1)
        if not currency:
            return self.company_id.currency_id
        if not currency.active:
            currency.sudo().active = True
        return currency

    def _get_country(self, code):
        if not code:
            return self.env['res.country']
        return self.env['res.country'].search([('code', '=', str(code).upper()[:2])], limit=1)

    # ======================================================================
    # actions
    # ======================================================================
    def action_test_connection(self):
        failed = []
        for rec in self:
            try:
                org = rec._get_client().get_organization()
                name = org.get('name') or org.get('legal_name') or _('Deel organization')
                rec.write({'state': 'connected', 'organization_name': name,
                           'connection_message': _('Connected successfully to %s.', name)})
            except (DeelApiError, UserError) as exc:
                rec.write({'state': 'error', 'connection_message': str(exc)})
                failed.append(str(exc))
        if failed:
            message, ntype = _('Connection failed: %s', '; '.join(failed)), 'danger'
        else:
            message, ntype = _('Connection successful: %s', self[:1].organization_name), 'success'
        return {
            'type': 'ir.actions.client', 'tag': 'display_notification',
            'params': {'title': _('Deel'), 'type': ntype, 'sticky': bool(failed), 'message': message,
                       'next': {'type': 'ir.actions.client', 'tag': 'soft_reload'}},
        }

    def action_sync_now(self):
        self.ensure_one()
        logs = self.sudo().with_company(self.company_id)._run_full_sync(trigger='manual')
        failed = logs.filtered(lambda l: l.state == 'failed')
        return {
            'type': 'ir.actions.client', 'tag': 'display_notification',
            'params': {
                'title': _('Deel synchronisation finished'),
                'type': 'warning' if failed else 'success',
                'sticky': bool(failed),
                'message': _('%(ok)s step(s) completed, %(ko)s failed. See Sync Logs for details.',
                             ok=len(logs) - len(failed), ko=len(failed)),
                'next': {'type': 'ir.actions.client', 'tag': 'soft_reload'},
            },
        }

    def action_regenerate_webhook_token(self):
        for rec in self:
            rec.webhook_token = uuid.uuid4().hex

    def _action_open(self, model, title, domain, views='list,form', context=None):
        return {
            'type': 'ir.actions.act_window', 'name': title, 'res_model': model,
            'view_mode': views, 'domain': domain, 'context': context or {},
        }

    def action_open_employees(self):
        return self._action_open('hr.employee', _('Deel Employees'),
                                 [('deel_backend_id', '=', self.id)], 'kanban,list,form')

    def action_open_contracts(self):
        return self._action_open('deel.contract', _('Deel Contracts'), [('backend_id', '=', self.id)])

    def action_open_invoices(self):
        return self._action_open('deel.invoice', _('Deel Invoices'), [('backend_id', '=', self.id)],
                                 'list,form,pivot,graph')

    def action_open_bills(self):
        moves = self.env['deel.invoice'].search([('backend_id', '=', self.id)]).mapped('move_id')
        return self._action_open('account.move', _('Deel Vendor Bills'), [('id', 'in', moves.ids)],
                                 context={'default_move_type': 'in_invoice'})

    def action_open_timesheets(self):
        return self._action_open('deel.timesheet', _('Deel Timesheets'), [('backend_id', '=', self.id)])

    def action_open_time_off(self):
        return self._action_open('deel.time.off', _('Deel Time Off'), [('backend_id', '=', self.id)],
                                 'list,calendar,form')

    def action_open_logs(self):
        return self._action_open('deel.sync.log', _('Sync Logs'), [('backend_id', '=', self.id)])

    def action_open_webhooks(self):
        return self._action_open('deel.webhook.event', _('Webhook Events'), [('backend_id', '=', self.id)])

    def action_open_legal_entities(self):
        return self._action_open('deel.legal.entity', _('Legal Entities'), [('backend_id', '=', self.id)])

    # ======================================================================
    # orchestration
    # ======================================================================
    def _is_step_enabled(self, step):
        return {
            'departments': self.sync_departments,
            'legal_entities': self.sync_legal_entities,
            'people': self.sync_people,
            'contracts': self.sync_contracts,
            'invoices': self.sync_invoices,
            'deel_fee_invoices': self.sync_deel_fee_invoices,
            'timesheets': self.sync_timesheets,
            'push_timesheets': self.push_timesheets_enabled,
            'time_off': self.sync_time_off,
        }.get(step, False)

    def _run_full_sync(self, trigger='manual', steps=None):
        self.ensure_one()
        logs = self.env['deel.sync.log']
        try:
            client = self._get_client()
        except UserError as exc:
            return logs.create({'backend_id': self.id, 'operation': 'connection', 'trigger': trigger,
                                'state': 'failed', 'message': str(exc)})
        for step, method in SYNC_STEPS:
            if steps is not None and step not in steps:
                continue
            if steps is None and not self._is_step_enabled(step):
                continue
            logs |= self._run_step(step, method, client, trigger)
        self.write({
            'last_sync_date': fields.Datetime.now(),
            'last_sync_state': 'failed' if any(l.state == 'failed' for l in logs)
            else ('warning' if any(l.state == 'warning' for l in logs) else 'success'),
            'state': 'connected' if not all(l.state == 'failed' for l in logs) else self.state,
        })
        return logs

    def _run_step(self, step, method, client, trigger='manual'):
        start = time.time()
        stats = {'created': 0, 'updated': 0, 'failed': 0, 'errors': []}
        state = 'success'
        message = ''
        try:
            getattr(self, method)(client, stats)
        except DeelApiError as exc:
            state = 'failed'
            message = str(exc)
            _logger.warning('Deel sync step %s failed: %s', step, exc)
        except UserError as exc:
            state = 'failed'
            message = str(exc)
        if stats['failed'] and state == 'success':
            state = 'warning'
        if stats['errors']:
            message = '\n'.join(filter(None, [message] + stats['errors'][:50]))
        return self.env['deel.sync.log'].create({
            'backend_id': self.id,
            'operation': step,
            'trigger': trigger,
            'state': state,
            'created_count': stats['created'],
            'updated_count': stats['updated'],
            'failed_count': stats['failed'],
            'duration': round(time.time() - start, 2),
            'message': message or _('Completed successfully.'),
        })

    def _safe_upsert(self, stats, func, item, label):
        """Run one record upsert inside a savepoint so a bad record never
        breaks the whole synchronisation."""
        try:
            with self.env.cr.savepoint():
                result = func(item)
            if result == 'created':
                stats['created'] += 1
            elif result == 'updated':
                stats['updated'] += 1
        except Exception as exc:  # pylint: disable=broad-except
            stats['failed'] += 1
            stats['errors'].append('%s %s: %s' % (label, (item or {}).get('id', '?'), exc))
            _logger.warning('Deel upsert failed for %s %s: %s', label, (item or {}).get('id', '?'), exc)

    @api.model
    def _cron_sync_all(self):
        now = fields.Datetime.now()
        for backend in self.search([('auto_sync', '=', True), ('environment', '!=', 'demo')]):
            interval = timedelta(hours=max(backend.sync_interval_hours, 1))
            if backend.last_sync_date and backend.last_sync_date + interval > now:
                continue
            try:
                backend.with_company(backend.company_id)._run_full_sync(trigger='cron')
                self.env.cr.commit()  # pylint: disable=invalid-commit
            except Exception:  # pylint: disable=broad-except
                self.env.cr.rollback()
                _logger.exception('Deel scheduled sync failed for backend %s', backend.id)

    # ======================================================================
    # departments & legal entities
    # ======================================================================
    def _sync_departments(self, client, stats):
        for item in client.list_departments():
            self._safe_upsert(stats, self._upsert_department, item, 'Department')

    def _upsert_department(self, item):
        Department = self.env['hr.department'].sudo()
        dept = Department.search([('deel_id', '=', item['id']),
                                  ('company_id', 'in', [self.company_id.id, False])], limit=1)
        name = item.get('name') or item['id']
        if not dept:
            dept = Department.search([('name', '=', name), ('company_id', '=', self.company_id.id)], limit=1)
        vals = {'name': name, 'deel_id': item['id']}
        parent_id = item.get('parent_id') or dig(item, 'parent', 'id')
        if parent_id:
            parent = Department.search([('deel_id', '=', parent_id)], limit=1)
            if parent:
                vals['parent_id'] = parent.id
        if dept:
            dept.write(vals)
            return 'updated'
        vals['company_id'] = self.company_id.id
        Department.create(vals)
        return 'created'

    def _sync_legal_entities(self, client, stats):
        for item in client.list_legal_entities():
            self._safe_upsert(stats, self._upsert_legal_entity, item, 'Legal entity')

    def _upsert_legal_entity(self, item):
        Entity = self.env['deel.legal.entity']
        vals = {
            'name': item.get('name') or item['id'],
            'deel_id': item['id'],
            'backend_id': self.id,
            'country_id': self._get_country(item.get('country')).id,
            'entity_type': item.get('type') or item.get('entity_type'),
            'registration_number': item.get('registration_number'),
        }
        entity = Entity.search([('backend_id', '=', self.id), ('deel_id', '=', item['id'])], limit=1)
        if entity:
            entity.write(vals)
            return 'updated'
        Entity.create(vals)
        return 'created'

    # ======================================================================
    # people
    # ======================================================================
    def _sync_people(self, client, stats):
        people = list(client.list_people())
        for item in people:
            self._safe_upsert(stats, self._upsert_person, item, 'Person')
        # second pass: managers (they may be created after their reports)
        Employee = self.env['hr.employee'].sudo()
        for item in people:
            manager_id = dig(item, 'direct_manager', 'id') or item.get('manager_id')
            if not manager_id:
                continue
            employee = Employee.search([('deel_person_id', '=', item['id'])], limit=1)
            manager = Employee.search([('deel_person_id', '=', manager_id)], limit=1)
            if employee and manager and employee != manager and employee.parent_id != manager:
                try:
                    with self.env.cr.savepoint():
                        employee.parent_id = manager
                except Exception as exc:  # pylint: disable=broad-except
                    stats['errors'].append('Manager of %s: %s' % (item['id'], exc))

    def _find_employee(self, person_id, email):
        Employee = self.env['hr.employee'].sudo().with_context(active_test=False)
        employee = Employee.browse()
        if person_id:
            employee = Employee.search([('deel_person_id', '=', person_id)], limit=1)
        if not employee and email and self.match_employee_by_email:
            employee = Employee.search([('work_email', '=ilike', email),
                                        ('company_id', 'in', [self.company_id.id, False])], limit=1)
        return employee

    def _upsert_person(self, item):
        email = item.get('work_email') or item.get('email')
        employment = (item.get('employments') or [{}])[0] or {}
        name = item.get('full_name') or ' '.join(
            filter(None, [item.get('preferred_first_name') or item.get('first_name'), item.get('last_name')]))
        hiring_type = item.get('hiring_type') or employment.get('hiring_type')
        vals = {
            'deel_person_id': item['id'],
            'deel_backend_id': self.id,
            'deel_hiring_type': hiring_type,
            'deel_hiring_status': item.get('hiring_status') or employment.get('hiring_status'),
            'deel_start_date': to_date(item.get('start_date')),
            'deel_last_sync': fields.Datetime.now(),
        }
        if name:
            vals['name'] = name
        if item.get('job_title') or employment.get('job_title'):
            vals['job_title'] = item.get('job_title') or employment.get('job_title')
        if email:
            vals['work_email'] = email
        country = self._get_country(item.get('country'))
        if country:
            vals['country_id'] = country.id
        dept_id = dig(item, 'department', 'id')
        if dept_id:
            dept = self.env['hr.department'].sudo().search([('deel_id', '=', dept_id)], limit=1)
            if dept:
                vals['department_id'] = dept.id
        employee = self._find_employee(item['id'], email)
        if employee:
            employee.write(vals)
            return 'updated'
        if not self.create_missing_employees:
            return 'skipped'
        vals['company_id'] = self.company_id.id
        vals.setdefault('name', email or item['id'])
        self.env['hr.employee'].sudo().create(vals)
        return 'created'

    # ======================================================================
    # contracts
    # ======================================================================
    def _sync_contracts(self, client, stats):
        for item in client.list_contracts():
            self._safe_upsert(stats, self._upsert_contract, item, 'Contract')

    def _contractor_partner(self, worker, country):
        if not self.create_contractor_partners or not worker:
            return self.env['res.partner']
        Partner = self.env['res.partner'].sudo()
        email = worker.get('email')
        partner = Partner.search([('deel_worker_id', '=', worker.get('id'))], limit=1) if worker.get('id') else Partner
        if not partner and email:
            partner = Partner.search([('email', '=ilike', email)], limit=1)
        vals = {'name': worker.get('full_name') or worker.get('name') or email or worker.get('id'),
                'email': email, 'deel_worker_id': worker.get('id'), 'supplier_rank': 1}
        if country:
            vals['country_id'] = country.id
        if partner:
            partner.write({k: v for k, v in vals.items() if k != 'supplier_rank'})
            return partner
        vals['company_id'] = False
        return Partner.create(vals)

    def _upsert_contract(self, item):
        Contract = self.env['deel.contract']
        raw_type = item.get('type') or 'other'
        ctype = raw_type if raw_type in dict(CONTRACT_TYPES) else 'other'
        worker = item.get('worker') or {}
        comp = item.get('compensation_details') or {}
        country = self._get_country(worker.get('country') or item.get('country_code') or item.get('country'))
        employee = self._find_employee(worker.get('id'), worker.get('email'))
        legal_id = dig(item, 'client', 'legal_entity', 'id') or dig(item, 'legal_entity', 'id')
        legal = self.env['deel.legal.entity'].search(
            [('backend_id', '=', self.id), ('deel_id', '=', legal_id)], limit=1) if legal_id else False
        is_contractor = ctype not in ('eor', 'global_payroll', 'employee')
        partner = self._contractor_partner(worker, country) if is_contractor else self.env['res.partner']
        vals = {
            'name': item.get('title') or item.get('name') or item['id'],
            'deel_id': item['id'],
            'backend_id': self.id,
            'contract_type': ctype,
            'contract_type_raw': raw_type,
            'status': item.get('status'),
            'worker_name': worker.get('full_name') or worker.get('name'),
            'worker_email': worker.get('email'),
            'employee_id': employee.id or False,
            'partner_id': partner.id or False,
            'country_id': country.id or False,
            'job_title': item.get('job_title') or dig(item, 'job_title', 'name'),
            'legal_entity_id': legal.id if legal else False,
            'currency_id': self._get_currency(comp.get('currency_code') or comp.get('currency')).id,
            'rate': to_float(comp.get('amount') or comp.get('gross_annual_salary')),
            'scale': comp.get('scale'),
            'frequency': comp.get('frequency'),
            'start_date': to_date(item.get('start_date') or item.get('effective_date')),
            'end_date': to_date(item.get('termination_date') or item.get('end_date')),
            'raw_data': json.dumps(item, default=str, indent=1)[:20000],
        }
        contract = Contract.search([('backend_id', '=', self.id), ('deel_id', '=', item['id'])], limit=1)
        if contract:
            contract.write(vals)
            return 'updated'
        Contract.create(vals)
        return 'created'

    # ======================================================================
    # invoices & vendor bills
    # ======================================================================
    def _sync_invoices(self, client, stats):
        since = self.invoices_since and fields.Date.to_string(self.invoices_since)
        for item in client.list_invoices(issued_from=since):
            item.setdefault('type', 'worker')
            self._safe_upsert(stats, self._upsert_invoice, item, 'Invoice')

    def _sync_deel_fee_invoices(self, client, stats):
        for item in client.list_deel_invoices():
            item['type'] = 'deel_fee'
            self._safe_upsert(stats, self._upsert_invoice, item, 'Deel invoice')

    def _upsert_invoice(self, item):
        Invoice = self.env['deel.invoice']
        contract_id = item.get('contract_id') or dig(item, 'contract', 'id')
        contract = Invoice.contract_id.browse()
        if contract_id:
            contract = self.env['deel.contract'].search(
                [('backend_id', '=', self.id), ('deel_id', '=', contract_id)], limit=1)
        issued = to_date(item.get('issued_at') or item.get('created_at'))
        if self.invoices_since and issued and issued < self.invoices_since and item.get('type') != 'deel_fee':
            return 'skipped'
        amount = to_float(item.get('amount'))
        total = to_float(item.get('total')) or amount
        vals = {
            'name': item.get('label') or item.get('invoice_number') or item['id'],
            'deel_id': item['id'],
            'backend_id': self.id,
            'invoice_type': 'deel_fee' if item.get('type') == 'deel_fee' else 'worker',
            'status': item.get('status'),
            'currency_id': self._get_currency(item.get('currency')).id,
            'amount': amount or total,
            'deel_fee': to_float(item.get('deel_fee')),
            'vat_total': to_float(item.get('vat_total') or item.get('vat')),
            'total': total,
            'issued_date': issued,
            'due_date': to_date(item.get('due_date')),
            'paid_date': to_date(item.get('paid_at')),
            'contract_id': contract.id or False,
            'raw_data': json.dumps(item, default=str, indent=1)[:20000],
        }
        invoice = Invoice.search([('backend_id', '=', self.id), ('deel_id', '=', item['id'])], limit=1)
        result = 'updated'
        if invoice:
            invoice.write(vals)
        else:
            invoice = Invoice.create(vals)
            result = 'created'
        if self.create_vendor_bills and not invoice.move_id and invoice._is_billable():
            self._create_vendor_bill(invoice)
        return result

    def _check_accounting_setup(self):
        missing = []
        if not self.purchase_journal_id:
            missing.append(_('Purchase Journal'))
        if not self.expense_account_id:
            missing.append(_('Workforce Expense Account'))
        if missing:
            raise UserError(_('Please configure on the Deel connection: %s', ', '.join(missing)))

    def _create_vendor_bill(self, invoice):
        self.ensure_one()
        self._check_accounting_setup()
        contract = invoice.contract_id
        partner = (invoice.partner_id or contract.partner_id or self.deel_partner_id)
        if not partner:
            raise UserError(_('No vendor found for Deel invoice %s. Set a "Deel Vendor" on the connection.',
                              invoice.name))
        fee_account = self.fee_account_id or self.expense_account_id
        lines = []
        if invoice.invoice_type == 'deel_fee':
            lines.append({'name': _('Deel platform fees %s', invoice.name), 'quantity': 1,
                          'price_unit': invoice.total, 'account_id': fee_account.id, 'tax_ids': [(6, 0, [])]})
        else:
            label = contract.name or invoice.name
            period = invoice.issued_date and invoice.issued_date.strftime('%B %Y') or ''
            lines.append({'name': ('%s - %s' % (label, period)).strip(' -'), 'quantity': 1,
                          'price_unit': invoice.amount, 'account_id': self.expense_account_id.id,
                          'tax_ids': [(6, 0, [])]})
            if invoice.deel_fee:
                lines.append({'name': _('Deel fee - %s', label), 'quantity': 1, 'price_unit': invoice.deel_fee,
                              'account_id': fee_account.id, 'tax_ids': [(6, 0, [])]})
            if invoice.vat_total:
                lines.append({'name': _('VAT - %s', label), 'quantity': 1, 'price_unit': invoice.vat_total,
                              'account_id': self.expense_account_id.id, 'tax_ids': [(6, 0, [])]})
        move_vals = {
            'move_type': 'in_invoice',
            'partner_id': partner.id,
            'journal_id': self.purchase_journal_id.id,
            'company_id': self.company_id.id,
            'currency_id': invoice.currency_id.id,
            'invoice_date': invoice.issued_date or fields.Date.today(),
            'invoice_date_due': invoice.due_date or invoice.issued_date or fields.Date.today(),
            'ref': invoice.name,
            'deel_invoice_id': invoice.id,
            'invoice_line_ids': [(0, 0, line) for line in lines],
        }
        move = self.env['account.move'].sudo().with_company(self.company_id).create(move_vals)
        invoice.move_id = move.id
        if self.auto_post_bills:
            move.action_post()
        move.message_post(body=_('Vendor bill created from Deel invoice %s.', invoice.name))
        return move

    # ======================================================================
    # timesheets
    # ======================================================================
    def _sync_timesheets(self, client, stats):
        contracts = self.env['deel.contract'].search([
            ('backend_id', '=', self.id), ('is_time_based', '=', True)])
        for contract in contracts:
            for item in client.list_timesheets(contract.deel_id):
                item.setdefault('contract_id', contract.deel_id)
                self._safe_upsert(stats, self._upsert_timesheet, item, 'Timesheet')

    def _upsert_timesheet(self, item):
        Timesheet = self.env['deel.timesheet']
        contract_id = item.get('contract_id') or dig(item, 'contract', 'id')
        contract = self.env['deel.contract'].search(
            [('backend_id', '=', self.id), ('deel_id', '=', contract_id)], limit=1)
        vals = {
            'deel_id': item['id'],
            'backend_id': self.id,
            'contract_id': contract.id or False,
            'date': to_date(item.get('date') or item.get('date_submitted')),
            'quantity': to_float(item.get('quantity') or item.get('hours')),
            'description': item.get('description'),
            'status': item.get('status'),
        }
        timesheet = Timesheet.search([('backend_id', '=', self.id), ('deel_id', '=', item['id'])], limit=1)
        if timesheet:
            timesheet.write(vals)
            return 'updated'
        vals['source'] = 'deel'
        Timesheet.create(vals)
        return 'created'

    def _get_lines_to_push(self):
        contracts = self.env['deel.contract'].search([
            ('backend_id', '=', self.id), ('is_time_based', '=', True),
            ('employee_id', '!=', False), ('status', 'not in', ('cancelled', 'terminated', 'completed'))])
        domain = [
            ('project_id', '!=', False),
            ('employee_id', 'in', contracts.mapped('employee_id').ids),
            ('deel_sync_state', 'in', (False, 'not_synced', 'error')),
            ('unit_amount', '>', 0),
        ]
        if self.timesheet_push_from:
            domain.append(('date', '>=', self.timesheet_push_from))
        return self.env['account.analytic.line'].sudo().search(domain), contracts

    def _push_timesheets(self, client, stats):
        lines, contracts = self._get_lines_to_push()
        only_ids = self.env.context.get('deel_lines')
        if only_ids is not None:
            lines = lines.filtered(lambda l: l.id in only_ids)
        by_employee = {c.employee_id.id: c for c in contracts}
        for line in lines:
            contract = by_employee.get(line.employee_id.id)
            if not contract:
                continue
            try:
                with self.env.cr.savepoint():
                    data = client.create_timesheet(contract.deel_id, round(line.unit_amount, 2),
                                                   fields.Date.to_string(line.date),
                                                   line.name or line.project_id.name)
                    deel_id = data.get('id') or 'pending'
                    line.write({'deel_timesheet_id': deel_id, 'deel_sync_state': 'synced',
                                'deel_sync_error': False})
                    self.env['deel.timesheet'].create({
                        'deel_id': deel_id, 'backend_id': self.id, 'contract_id': contract.id,
                        'date': line.date, 'quantity': line.unit_amount, 'description': line.name,
                        'status': data.get('status') or 'pending', 'source': 'odoo',
                        'analytic_line_id': line.id,
                    })
                stats['created'] += 1
            except DeelApiError as exc:
                stats['failed'] += 1
                stats['errors'].append('Timesheet line %s: %s' % (line.id, exc))
                line.write({'deel_sync_state': 'error', 'deel_sync_error': str(exc)[:500]})

    # ======================================================================
    # time off
    # ======================================================================
    def _sync_time_off(self, client, stats):
        for item in client.list_time_offs():
            self._safe_upsert(stats, self._upsert_time_off, item, 'Time off')

    def _upsert_time_off(self, item):
        TimeOff = self.env['deel.time.off']
        person_id = item.get('hris_profile_id') or dig(item, 'requester', 'id') or dig(item, 'worker', 'id')
        employee = self._find_employee(person_id, dig(item, 'requester', 'email'))
        type_name = dig(item, 'time_off_type', 'name') or item.get('type') or item.get('reason') or 'Time off'
        vals = {
            'deel_id': item['id'],
            'backend_id': self.id,
            'employee_id': employee.id or False,
            'name': '%s - %s' % (employee.name or person_id or '', type_name),
            'time_off_type': type_name,
            'date_from': to_date(item.get('start_date')),
            'date_to': to_date(item.get('end_date')) or to_date(item.get('start_date')),
            'amount': to_float(item.get('amount') or item.get('days')),
            'unit': item.get('unit') or 'days',
            'status': item.get('status'),
            'description': item.get('description') or item.get('reason'),
        }
        record = TimeOff.search([('backend_id', '=', self.id), ('deel_id', '=', item['id'])], limit=1)
        if record:
            record.write(vals)
            return 'updated'
        TimeOff.create(vals)
        return 'created'

    # ======================================================================
    # webhooks
    # ======================================================================
    def _process_webhook_event(self, event):
        """Route a stored webhook event to the right upsert."""
        self.ensure_one()
        payload = json.loads(event.payload or '{}')
        data = payload.get('data') if isinstance(payload.get('data'), dict) else payload
        resource = data.get('resource') or data.get('object') or {}
        event_type = (event.event_type or '').lower()
        handlers = [
            ('contract', self._upsert_contract),
            ('invoice', self._upsert_invoice),
            ('timesheet', self._upsert_timesheet),
            ('time-off', self._upsert_time_off),
            ('time_off', self._upsert_time_off),
            ('timeoff', self._upsert_time_off),
            ('people', self._upsert_person),
            ('person', self._upsert_person),
            ('employee', self._upsert_person),
            ('worker', self._upsert_person),
            ('department', self._upsert_department),
        ]
        for prefix, handler in handlers:
            if event_type.startswith(prefix) or ('.' + prefix) in event_type:
                if not isinstance(resource, dict) or not resource.get('id'):
                    # no full resource: refresh the related objects from the API
                    step = {'contract': 'contracts', 'invoice': 'invoices', 'timesheet': 'timesheets',
                            'people': 'people', 'person': 'people', 'employee': 'people',
                            'worker': 'people', 'department': 'departments'}.get(prefix, 'time_off')
                    self._run_full_sync(trigger='webhook', steps=[step])
                    return 'processed'
                if prefix == 'contract' and self.environment != 'demo':
                    try:
                        full = self._get_client().get_contract(resource['id'])
                        resource = full or resource
                    except (DeelApiError, UserError):
                        pass
                handler(resource)
                return 'processed'
        return 'ignored'
