# -*- coding: utf-8 -*-
# Part of Zivo IT Technologies. See LICENSE file for full copyright and licensing details.
import logging
import secrets
import time
from collections import defaultdict
from datetime import timedelta

from odoo import _, api, fields, models
from odoo.exceptions import UserError
from odoo.tools import html2plaintext, plaintext2html

from ..services.clarity_client import (
    ClarityClient, ClarityError, build_tsv, clarity_date, internal_id, lookup_id, lookup_label, tsv_segments,
)

_logger = logging.getLogger(__name__)

PROJECT_FIELDS = ['code', 'name', 'description', 'isActive', 'scheduleStart', 'scheduleFinish', 'manager',
                  'status', 'stage', 'percentComplete', 'lastUpdatedDate']
TASK_FIELDS = ['code', 'name', 'startDate', 'finishDate', 'percentComplete', 'status', 'isMilestone',
               'isOpenForTE', 'parentTask', 'lastUpdatedDate']
RESOURCE_FIELDS = ['uniqueName', 'firstName', 'lastName', 'fullName', 'emailAddress', 'isActive',
                   'employmentType', 'lastUpdatedDate']
# Clarity timesheet status ids: 0 Open, 1 Submitted, 2 Returned, 3 Approved, 4 Posted, 5 Adjusted
EDITABLE_TS_STATUS = ('0', '2')
APPROVED_TS_STATUS = ('3', '4', '5')
STEP_ORDER = ['resources', 'projects', 'tasks', 'export_projects', 'export_tasks',
              'export_timesheets', 'import_timesheets']


class SyncStats:
    def __init__(self):
        self.created = self.updated = self.skipped = self.failed = 0
        self.errors = []

    def error(self, ref, exc):
        self.failed += 1
        if len(self.errors) < 50:
            self.errors.append('%s: %s' % (ref, exc))


class ClarityInstance(models.Model):
    _name = 'clarity.instance'
    _description = 'Broadcom Clarity Connection'
    _inherit = ['mail.thread']
    _order = 'sequence, id'

    name = fields.Char(required=True, tracking=True, default='Clarity PPM')
    sequence = fields.Integer(default=10)
    active = fields.Boolean(default=True)
    company_id = fields.Many2one('res.company', required=True, default=lambda s: s.env.company)
    color = fields.Integer()
    state = fields.Selection([('draft', 'Not Connected'), ('connected', 'Connected'), ('error', 'Error')],
                             default='draft', readonly=True, copy=False, tracking=True)
    last_error = fields.Text(readonly=True, copy=False)

    # ---- connection
    base_url = fields.Char('Clarity URL', required=True, tracking=True,
                           help='Root URL of your Clarity server, e.g. https://cppm1234.ondemand.ca.com '
                                'or https://clarity.mycompany.com:8080')
    url_context = fields.Char('REST Context', default='ppm', required=True,
                              help="Web context in front of /rest/v1. 'ppm' for most systems; "
                                   "'tokens' for some GCP SaaS tenants using SSO.")
    auth_type = fields.Selection([('api_key', 'API Key (recommended)'), ('basic', 'Username / Password')],
                                 default='api_key', required=True, tracking=True)
    client_id = fields.Char('API Client ID', help='Clarity API client code (sent as x-api-ppm-client).')
    api_key = fields.Char('API Key', groups='zivoit_clarity_connector.group_clarity_manager', copy=False)
    username = fields.Char(groups='zivoit_clarity_connector.group_clarity_manager')
    password = fields.Char(groups='zivoit_clarity_connector.group_clarity_manager', copy=False)
    verify_ssl = fields.Boolean('Verify SSL Certificate', default=True)
    timeout = fields.Integer('Timeout (s)', default=30)
    page_size = fields.Integer('Page Size', default=200, help='Records per REST call (Clarity maximum 500).')
    clarity_project_count = fields.Integer('Projects visible in Clarity', readonly=True, copy=False)

    # ---- scope
    sync_resources = fields.Boolean('Import Resources', default=True)
    resource_match = fields.Selection([('email', 'Work Email'), ('name', 'Employee Name')],
                                      default='email', string='Match Employees By')
    auto_create_employees = fields.Boolean('Create Missing Employees')
    sync_projects = fields.Boolean('Import Projects', default=True)
    project_filter = fields.Char('Clarity Project Filter', default='(isActive = true)',
                                 help="Clarity REST filter expression applied to /projects, "
                                      "e.g. (isActive = true) and (stage = 'execution')")
    archive_inactive = fields.Boolean('Archive Inactive Projects', default=True)
    sync_tasks = fields.Boolean('Import Tasks / WBS', default=True)
    sync_assignments = fields.Boolean('Import Task Assignments', default=True)
    close_completed_tasks = fields.Boolean('Close Completed Tasks', default=True)
    export_projects = fields.Boolean('Push Odoo Projects to Clarity')
    export_tasks = fields.Boolean('Push Odoo Tasks to Clarity')
    timesheet_mode = fields.Selection([('none', 'Do not sync'), ('export', 'Odoo ➜ Clarity'),
                                       ('import', 'Clarity ➜ Odoo'), ('both', 'Both directions')],
                                      default='export', required=True, string='Timesheets')
    actuals_unit = fields.Selection([('seconds', 'Seconds (Clarity default)'), ('hours', 'Hours')],
                                    default='seconds', required=True, string='Clarity Actuals Unit')
    submit_timesheets = fields.Boolean('Submit Timesheets After Export')
    import_timesheet_status = fields.Selection([('approved', 'Approved / Posted only'), ('all', 'All statuses')],
                                               default='approved', required=True)
    timesheet_days_back = fields.Integer('Timesheet Window (days)', default=45)
    conflict_policy = fields.Selection([('clarity_wins', 'Clarity wins'), ('odoo_wins', 'Odoo wins')],
                                       default='clarity_wins', required=True,
                                       help='What happens when a record was changed in Odoo and in Clarity '
                                            'since the last synchronisation.')
    auto_sync = fields.Boolean('Scheduled Sync', default=True)

    # ---- watermarks
    last_resource_sync = fields.Datetime(readonly=True, copy=False)
    last_project_sync = fields.Datetime(readonly=True, copy=False)
    last_sync = fields.Datetime('Last Synchronisation', readonly=True, copy=False)
    webhook_token = fields.Char(readonly=True, copy=False, groups='zivoit_clarity_connector.group_clarity_manager',
                                default=lambda s: secrets.token_urlsafe(24))
    webhook_url = fields.Char(compute='_compute_webhook_url')

    # ---- relations / stats
    project_ids = fields.One2many('project.project', 'clarity_instance_id')
    log_ids = fields.One2many('clarity.sync.log', 'instance_id')
    field_map_ids = fields.One2many('clarity.field.map', 'instance_id', string='Custom Field Mapping')
    project_count = fields.Integer(compute='_compute_counts')
    task_count = fields.Integer(compute='_compute_counts')
    employee_count = fields.Integer(compute='_compute_counts')
    pending_timesheet_count = fields.Integer(compute='_compute_counts')
    error_log_count = fields.Integer(compute='_compute_counts')

    @api.depends('project_ids')
    def _compute_counts(self):
        Task = self.env['project.task']
        Emp = self.env['hr.employee']
        Line = self.env['account.analytic.line']
        Log = self.env['clarity.sync.log']
        for rec in self:
            rec.project_count = len(rec.project_ids.filtered('clarity_id'))
            rec.task_count = Task.search_count([('clarity_instance_id', '=', rec.id)]) if rec.id else 0
            rec.employee_count = Emp.search_count([('clarity_instance_id', '=', rec.id)]) if rec.id else 0
            rec.pending_timesheet_count = Line.search_count(rec._pending_line_domain()) if rec.id else 0
            rec.error_log_count = Log.search_count([('instance_id', '=', rec.id),
                                                    ('state', 'in', ('failed', 'warning'))]) if rec.id else 0

    def _compute_webhook_url(self):
        base = self.env['ir.config_parameter'].sudo().get_param('web.base.url', '')
        for rec in self:
            rec.webhook_url = '%s/clarity/webhook/%s' % (base, rec.id) if rec.id else False

    @api.constrains('page_size')
    def _check_page_size(self):
        for rec in self:
            if not 1 <= rec.page_size <= 500:
                raise UserError(_('Page size must be between 1 and 500 (Clarity REST limit).'))

    # ================================================================ client
    def _client(self):
        self.ensure_one()
        me = self.sudo()
        return ClarityClient(me.base_url, context=me.url_context, auth_type=me.auth_type, client_id=me.client_id,
                             api_key=me.api_key, username=me.username, password=me.password,
                             timeout=me.timeout or 30, verify_ssl=me.verify_ssl)

    def _factor(self):
        return 3600.0 if self.actuals_unit == 'seconds' else 1.0

    @staticmethod
    def _combine(*parts):
        parts = [p.strip() for p in parts if p and p.strip()]
        if len(parts) <= 1:
            return parts[0] if parts else None
        return ' and '.join(p if p.startswith('(') else '(%s)' % p for p in parts)

    @staticmethod
    def _since(dt):
        if not dt:
            return None
        # small overlap protects against clock skew between Odoo and Clarity
        return "(lastUpdatedDate > '%s')" % fields.Datetime.to_string(dt - timedelta(minutes=5)).replace(' ', 'T')

    # =============================================================== actions
    def action_test_connection(self):
        self.ensure_one()
        try:
            count = self._client().ping()
        except ClarityError as e:
            self.write({'state': 'error', 'last_error': str(e)})
            return self._notify(_('Connection failed'), str(e), 'danger')
        self.write({'state': 'connected', 'last_error': False, 'clarity_project_count': count})
        return self._notify(_('Connected to Clarity'),
                            _('Authentication succeeded. %s project(s) are visible to this API user.', count),
                            'success')

    def action_sync_now(self):
        self.ensure_one()
        logs = self.with_context(clarity_uid=self.env.uid)._run_sync()
        failed = logs.filtered(lambda l: l.state == 'failed')
        msg = _('%(steps)s step(s) run – %(c)s created, %(u)s updated, %(f)s failed.',
                steps=len(logs), c=sum(logs.mapped('created')), u=sum(logs.mapped('updated')),
                f=sum(logs.mapped('failed')))
        return self._notify(_('Clarity synchronisation finished'), msg, 'warning' if failed else 'success')

    def action_open_sync_wizard(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window', 'res_model': 'clarity.sync.wizard', 'view_mode': 'form',
            'target': 'new', 'name': _('Synchronise with Clarity'), 'context': {'default_instance_id': self.id},
        }

    def action_regenerate_token(self):
        for rec in self:
            rec.sudo().webhook_token = secrets.token_urlsafe(24)

    def _open(self, model, domain, name):
        return {'type': 'ir.actions.act_window', 'res_model': model, 'name': name,
                'view_mode': 'list,form', 'domain': domain, 'context': {'create': False}}

    def action_view_projects(self):
        return self._open('project.project', [('clarity_instance_id', '=', self.id), ('clarity_id', '!=', False)],
                          _('Clarity Projects'))

    def action_view_tasks(self):
        return self._open('project.task', [('clarity_instance_id', '=', self.id)], _('Clarity Tasks'))

    def action_view_employees(self):
        return self._open('hr.employee', [('clarity_instance_id', '=', self.id)], _('Clarity Resources'))

    def action_view_timesheets(self):
        return self._open('account.analytic.line', self._pending_line_domain(), _('Timesheets to Export'))

    def action_view_logs(self):
        action = self._open('clarity.sync.log', [('instance_id', '=', self.id)], _('Sync Logs'))
        action['view_mode'] = 'list,form'
        return action

    @staticmethod
    def _notify(title, message, kind):
        return {'type': 'ir.actions.client', 'tag': 'display_notification',
                'params': {'title': title, 'message': message, 'type': kind, 'sticky': kind == 'danger',
                           'next': {'type': 'ir.actions.client', 'tag': 'soft_reload'}}}

    # ================================================================= cron
    @api.model
    def _cron_sync_all(self):
        for inst in self.search([('auto_sync', '=', True)]):
            try:
                inst._run_sync()
            except Exception:  # never let one tenant break the others
                _logger.exception('Clarity scheduled sync failed for %s', inst.name)

    # ========================================================= orchestration
    def _enabled_steps(self):
        self.ensure_one()
        return {
            'resources': self.sync_resources,
            'projects': self.sync_projects,
            'tasks': self.sync_tasks,
            'export_projects': self.export_projects,
            'export_tasks': self.export_tasks,
            'export_timesheets': self.timesheet_mode in ('export', 'both'),
            'import_timesheets': self.timesheet_mode in ('import', 'both'),
        }

    def _run_sync(self, steps=None, full=False):
        logs = self.env['clarity.sync.log']
        # the engine runs as superuser (like a scheduled job); access is gated by the Clarity Manager group
        for inst in self.sudo():
            enabled = inst._enabled_steps()
            client = inst._client()
            for step in STEP_ORDER:
                if (steps is None and enabled[step]) or (steps is not None and step in steps):
                    logs |= inst._run_step(step, client, full)
            inst.last_sync = fields.Datetime.now()
        return logs

    def _run_step(self, step, client, full=False):
        self.ensure_one()
        stats = SyncStats()
        started = time.time()
        calls_before = client.request_count
        state, message = 'success', False
        try:
            with self.env.cr.savepoint():
                getattr(self, '_step_%s' % step)(client, stats, full)
            state = 'warning' if stats.failed else 'success'
            if self.state != 'connected':
                self.write({'state': 'connected', 'last_error': False})
        except ClarityError as e:
            state, message = 'failed', str(e)
            self.write({'state': 'error', 'last_error': message})
        except Exception as e:
            _logger.exception('Clarity step %s failed', step)
            state, message = 'failed', '%s: %s' % (type(e).__name__, e)
        if stats.errors:
            message = '\n'.join(filter(None, [message] + stats.errors))
        return self.env['clarity.sync.log'].sudo().create({
            'user_id': self.env.context.get('clarity_uid') or self.env.uid,
            'instance_id': self.id, 'operation': step, 'state': state, 'message': message,
            'created': stats.created, 'updated': stats.updated, 'skipped': stats.skipped,
            'failed': stats.failed, 'api_calls': client.request_count - calls_before,
            'duration': round(time.time() - started, 2),
        })

    # ======================================================== field mapping
    def _map_attrs(self, obj):
        return [m.clarity_attribute for m in self.field_map_ids if m.active and m.object_type == obj
                and m.direction in ('import', 'both')]

    def _apply_import_map(self, obj, data, vals):
        for m in self.field_map_ids:
            if m.active and m.object_type == obj and m.direction in ('import', 'both') \
                    and m.clarity_attribute in data:
                vals[m.odoo_field_id.name] = m._to_odoo(data[m.clarity_attribute])

    def _apply_export_map(self, obj, record, payload):
        for m in self.field_map_ids:
            if m.active and m.object_type == obj and m.direction in ('export', 'both'):
                payload[m.clarity_attribute] = m._to_clarity(record[m.odoo_field_id.name])

    # ============================================================ resources
    def _employee_for_resource(self, rid):
        if not rid:
            return self.env['hr.employee']
        return self.env['hr.employee'].with_context(active_test=False).search(
            [('clarity_resource_id', '=', str(rid)), ('clarity_instance_id', '=', self.id)], limit=1)

    def _step_resources(self, client, stats, full):
        started = fields.Datetime.now()
        flt = None if full else self._since(self.last_resource_sync)
        for res in client.iterate('resources', RESOURCE_FIELDS + self._map_attrs('resource'), flt, self.page_size):
            try:
                with self.env.cr.savepoint():
                    self._import_resource(res, stats)
            except Exception as e:
                stats.error(res.get('uniqueName') or internal_id(res), e)
        self.last_resource_sync = started

    def _import_resource(self, res, stats):
        Emp = self.env['hr.employee'].with_context(active_test=False, clarity_sync=True)
        rid = internal_id(res)
        name = ' '.join(filter(None, [res.get('firstName'), res.get('lastName')])) or res.get('fullName') \
            or res.get('uniqueName')
        email = (res.get('emailAddress') or '').strip().lower()
        emp = self._employee_for_resource(rid)
        if not emp:
            domain = [('company_id', 'in', [self.company_id.id, False])]
            if self.resource_match == 'email' and email:
                emp = Emp.search(domain + [('work_email', '=ilike', email)], limit=1)
            elif self.resource_match == 'name' and name:
                emp = Emp.search(domain + [('name', '=ilike', name)], limit=1)
        vals = {'clarity_resource_id': rid, 'clarity_unique_name': res.get('uniqueName'),
                'clarity_instance_id': self.id}
        self._apply_import_map('resource', res, vals)
        if emp:
            emp.write(vals)
            stats.updated += 1
        elif self.auto_create_employees:
            vals.update({'name': name, 'work_email': email or False, 'company_id': self.company_id.id})
            Emp.create(vals)
            stats.created += 1
        else:
            stats.skipped += 1

    # ============================================================= projects
    def _step_projects(self, client, stats, full):
        started = fields.Datetime.now()
        flt = self._combine(self.project_filter or '', '' if full else (self._since(self.last_project_sync) or ''))
        for data in client.iterate('projects', PROJECT_FIELDS + self._map_attrs('project'), flt, self.page_size):
            try:
                with self.env.cr.savepoint():
                    self._import_project(data, stats)
            except Exception as e:
                stats.error(data.get('code') or internal_id(data), e)
        self.last_project_sync = started

    def _import_project(self, data, stats):
        Project = self.env['project.project'].with_context(active_test=False, clarity_sync=True)
        cid = internal_id(data)
        project = Project.search([('clarity_id', '=', cid), ('clarity_instance_id', '=', self.id)], limit=1)
        if not project and data.get('code'):
            project = Project.search([('clarity_code', '=', data['code']), ('clarity_instance_id', '=', self.id)],
                                     limit=1)
        if project and project.clarity_dirty and self.conflict_policy == 'odoo_wins':
            project.write({'clarity_id': cid})
            stats.skipped += 1
            return project
        start, finish = clarity_date(data.get('scheduleStart')), clarity_date(data.get('scheduleFinish'))
        if start and finish and finish < start:
            finish = start
        is_active = data.get('isActive', True) in (True, 'true', 1)
        vals = {
            'name': data.get('name') or data.get('code'),
            'clarity_id': cid,
            'clarity_code': data.get('code'),
            'clarity_instance_id': self.id,
            'clarity_status': lookup_label(data.get('status')),
            'clarity_stage': lookup_label(data.get('stage')),
            'clarity_percent_complete': float(data.get('percentComplete') or 0.0) * 100.0,
            'clarity_manager_name': lookup_label(data.get('manager')),
            'clarity_is_active': is_active,
            'clarity_last_sync': fields.Datetime.now(),
            'clarity_dirty': False,
            'date_start': start,
            'date': finish,
        }
        if 'description' in data:
            vals['description'] = plaintext2html(data.get('description') or '')
        manager = self._employee_for_resource(lookup_id(data.get('manager')))
        if manager.user_id:
            vals['user_id'] = manager.user_id.id
        if self.archive_inactive:
            vals['active'] = is_active
        self._apply_import_map('project', data, vals)
        if project:
            project.write(vals)
            stats.updated += 1
        else:
            vals.update({'company_id': self.company_id.id, 'allow_timesheets': True})
            project = Project.create(vals)
            stats.created += 1
        return project

    # ================================================================ tasks
    def _step_tasks(self, client, stats, full, projects=None):
        projects = projects or self.env['project.project'].search(
            [('clarity_instance_id', '=', self.id), ('clarity_id', '!=', False), ('clarity_sync_tasks', '=', True)])
        for project in projects:
            started = fields.Datetime.now()
            flt = None if full else self._since(project.clarity_last_task_sync)
            parents = []
            try:
                rows = list(client.iterate('projects/%s/tasks' % project.clarity_id,
                                           TASK_FIELDS + self._map_attrs('task'), flt, self.page_size))
            except ClarityError as e:
                stats.error(project.display_name, e)
                continue
            for data in rows:
                try:
                    with self.env.cr.savepoint():
                        task = self._import_task(project, data, stats)
                        if task:
                            parents.append((task, lookup_id(data.get('parentTask'))))
                            if self.sync_assignments:
                                self._import_assignments(client, project, task)
                except Exception as e:
                    stats.error('%s / %s' % (project.clarity_code, data.get('code') or data.get('name')), e)
            for task, parent_cid in parents:
                parent = self._task_for(parent_cid) if parent_cid else self.env['project.task']
                if task.parent_id != parent:
                    task.with_context(clarity_sync=True).parent_id = parent.id
            project.with_context(clarity_sync=True).clarity_last_task_sync = started

    def _task_for(self, cid):
        if not cid:
            return self.env['project.task']
        return self.env['project.task'].with_context(active_test=False).search(
            [('clarity_id', '=', str(cid)), ('clarity_instance_id', '=', self.id)], limit=1)

    def _import_task(self, project, data, stats):
        Task = self.env['project.task'].with_context(active_test=False, clarity_sync=True, mail_notrack=True)
        cid = internal_id(data)
        task = self._task_for(cid)
        if task and task.clarity_dirty and self.conflict_policy == 'odoo_wins':
            stats.skipped += 1
            return task
        status = data.get('status')
        completed = str(lookup_id(status)) == '1' or str(lookup_label(status)).lower() == 'completed'
        finish = data.get('finishDate')
        vals = {
            'name': data.get('name') or data.get('code'),
            'project_id': project.id,
            'clarity_id': cid,
            'clarity_code': data.get('code'),
            'clarity_instance_id': self.id,
            'clarity_start_date': clarity_date(data.get('startDate')),
            'clarity_finish_date': clarity_date(finish),
            'date_deadline': finish and str(finish).replace('T', ' ')[:19] or False,
            'clarity_percent_complete': float(data.get('percentComplete') or 0.0) * 100.0,
            'clarity_status': lookup_label(status),
            'clarity_is_milestone': bool(data.get('isMilestone')),
            'clarity_open_for_te': data.get('isOpenForTE', True) in (True, 'true', 1),
            'clarity_dirty': False,
        }
        if completed and self.close_completed_tasks:
            vals['state'] = '1_done'
        self._apply_import_map('task', data, vals)
        if task:
            task.write(vals)
            stats.updated += 1
        else:
            task = Task.create(vals)
            stats.created += 1
        return task

    def _import_assignments(self, client, project, task):
        res_ids = [str(a.get('resourceId')) for a in client.iterate(
            'projects/%s/tasks/%s/assignments' % (project.clarity_id, task.clarity_id),
            ['resourceId'], None, self.page_size) if a.get('resourceId')]
        users = self.env['hr.employee'].search(
            [('clarity_instance_id', '=', self.id), ('clarity_resource_id', 'in', res_ids)]).mapped('user_id')
        if users and set(users.ids) != set(task.user_ids.ids):
            task.with_context(clarity_sync=True, mail_notrack=True).user_ids = [(6, 0, users.ids)]

    # =========================================================== exports
    def _step_export_projects(self, client, stats, full):
        projects = self.env['project.project'].with_context(active_test=False).search([
            ('clarity_instance_id', '=', self.id), ('clarity_push', '=', True),
            '|', ('clarity_id', '=', False), ('clarity_dirty', '=', True)])
        for project in projects:
            try:
                with self.env.cr.savepoint():
                    self._export_project(client, project, stats)
            except Exception as e:
                project.with_context(clarity_sync=True).clarity_error = str(e)
                stats.error(project.display_name, e)

    def _export_project(self, client, project, stats):
        code = project.clarity_code or 'ODOO-%05d' % project.id
        payload = {'code': code, 'name': project.name, 'isActive': bool(project.active)}
        if project.date_start:
            payload['scheduleStart'] = '%sT08:00:00' % project.date_start
        if project.date:
            payload['scheduleFinish'] = '%sT17:00:00' % project.date
        if project.description:
            payload['description'] = html2plaintext(project.description)[:2000]
        self._apply_export_map('project', project, payload)
        if project.clarity_id:
            client.patch('projects/%s' % project.clarity_id, payload)
            stats.updated += 1
        else:
            res = client.post('projects', payload)
            project.with_context(clarity_sync=True).clarity_id = internal_id(res)
            stats.created += 1
        project.with_context(clarity_sync=True).write({
            'clarity_code': code, 'clarity_dirty': False, 'clarity_error': False,
            'clarity_last_sync': fields.Datetime.now()})

    def _step_export_tasks(self, client, stats, full):
        tasks = self.env['project.task'].search([
            ('project_id.clarity_instance_id', '=', self.id), ('project_id.clarity_id', '!=', False),
            '|', ('clarity_id', '=', False), ('clarity_dirty', '=', True)])
        for task in tasks:
            try:
                with self.env.cr.savepoint():
                    self._export_task(client, task, stats)
            except Exception as e:
                task.with_context(clarity_sync=True).clarity_error = str(e)
                stats.error(task.display_name, e)

    def _export_task(self, client, task, stats):
        project = task.project_id
        start = task.clarity_start_date or project.date_start or fields.Date.context_today(self)
        finish = task.date_deadline and task.date_deadline.date() or task.clarity_finish_date or start
        if finish < start:
            finish = start
        code = task.clarity_code or 'ODOO-T%05d' % task.id
        payload = {'name': task.name, 'code': code, 'startDate': '%sT08:00:00' % start,
                   'finishDate': '%sT17:00:00' % finish}
        if task.parent_id.clarity_id:
            payload['parentTask'] = int(task.parent_id.clarity_id) if task.parent_id.clarity_id.isdigit() \
                else task.parent_id.clarity_id
        self._apply_export_map('task', task, payload)
        if task.clarity_id:
            client.patch('projects/%s/tasks/%s' % (project.clarity_id, task.clarity_id), payload)
            stats.updated += 1
        else:
            res = client.post('projects/%s/tasks' % project.clarity_id, payload)
            task.with_context(clarity_sync=True).clarity_id = internal_id(res)
            stats.created += 1
        task.with_context(clarity_sync=True).write({
            'clarity_code': code, 'clarity_instance_id': self.id, 'clarity_dirty': False, 'clarity_error': False,
            'clarity_start_date': start, 'clarity_finish_date': finish})

    # =========================================================== timesheets
    def _pending_line_domain(self):
        self.ensure_one()
        return [('project_id.clarity_instance_id', '=', self.id), ('clarity_origin', '=', 'odoo'),
                ('clarity_export_state', 'in', ('pending', 'error')), ('project_id', '!=', False)]

    def _time_periods(self, client, date_from, date_to):
        flt = "(finish >= '%sT00:00:00') and (start <= '%sT23:59:59')" % (date_from, date_to)
        periods = []
        for p in client.iterate('timePeriods', ['start', 'finish', 'isOpen'], flt, 500):
            periods.append((clarity_date(p['start']), clarity_date(p['finish']), internal_id(p),
                            p.get('isOpen', True) in (True, 'true', 1)))
        return sorted(periods)

    def _step_export_timesheets(self, client, stats, full):
        Line = self.env['account.analytic.line'].with_context(clarity_sync=True)
        date_from = fields.Date.context_today(self) - timedelta(days=self.timesheet_days_back or 45)
        pending = Line.search(self._pending_line_domain() + [('date', '>=', date_from)])
        if not pending:
            return
        periods = self._time_periods(client, min(pending.mapped('date')), max(pending.mapped('date')))
        factor = self._factor()

        def period_for(day):
            day = str(day)
            for start, finish, pid, is_open in periods:
                if start <= day <= finish:
                    return start, finish, pid, is_open
            return None

        groups = defaultdict(lambda: self.env['account.analytic.line'])
        for line in pending:
            reason = None
            if not line.task_id.clarity_id:
                reason = _('Task is not linked to a Clarity task.')
            elif not line.employee_id.clarity_resource_id:
                reason = _('Employee is not linked to a Clarity resource.')
            per = period_for(line.date) if not reason else None
            if not reason and not per:
                reason = _('No Clarity time period covers %s.', line.date)
            elif per and not per[3]:
                reason = _('Clarity time period %(s)s – %(f)s is closed.', s=per[0], f=per[1])
            if reason:
                line.write({'clarity_export_state': 'error', 'clarity_error': reason})
                stats.error(line.display_name, reason)
                continue
            groups[(line.employee_id.clarity_resource_id, per, line.task_id.clarity_id)] |= line

        ts_cache, entry_cache, touched = {}, {}, set()
        for (res_id, per, task_cid), lines in groups.items():
            start, finish, period_id, _open = per
            try:
                with self.env.cr.savepoint():
                    ts = self._get_or_create_timesheet(client, res_id, period_id, ts_cache)
                    ts_id = internal_id(ts)
                    if str(lookup_id(ts.get('status')) or '0') not in EDITABLE_TS_STATUS:
                        raise ClarityError(_('Clarity timesheet is %s and cannot be changed.',
                                             lookup_label(ts.get('status'))))
                    # recompute from *all* Odoo lines of the group: the export is idempotent
                    employee = lines[0].employee_id
                    all_lines = Line.search([('employee_id', '=', employee.id), ('task_id', '=', lines[0].task_id.id),
                                             ('date', '>=', start), ('date', '<=', finish),
                                             ('clarity_origin', '=', 'odoo')])
                    day_values = defaultdict(float)
                    for ln in all_lines:
                        day_values[str(ln.date)] += ln.unit_amount * factor
                    payload = {'taskId': int(task_cid) if str(task_cid).isdigit() else task_cid,
                               'actuals': build_tsv(dict(day_values), start, finish)}
                    if ts_id not in entry_cache:
                        entry_cache[ts_id] = {str(e.get('taskId')): internal_id(e) for e in client.iterate(
                            'timesheets/%s/timeEntries' % ts_id, ['taskId'], None, 500)}
                    entry_id = entry_cache[ts_id].get(str(task_cid))
                    if entry_id:
                        client.patch('timesheets/%s/timeEntries/%s' % (ts_id, entry_id), {'actuals': payload['actuals']})
                        stats.updated += 1
                    else:
                        entry_id = internal_id(client.post('timesheets/%s/timeEntries' % ts_id, payload))
                        entry_cache[ts_id][str(task_cid)] = entry_id
                        stats.created += 1
                    all_lines.write({'clarity_export_state': 'exported', 'clarity_error': False,
                                     'clarity_timesheet_id': ts_id, 'clarity_entry_id': entry_id,
                                     'clarity_exported_on': fields.Datetime.now()})
                    touched.add(ts_id)
            except Exception as e:
                lines.write({'clarity_export_state': 'error', 'clarity_error': str(e)})
                stats.error('%s %s' % (lines[0].employee_id.name, start), e)
        if self.submit_timesheets:
            for ts_id in touched:
                try:
                    client.put('timesheets/%s' % ts_id, {'status': '1'}, headers={'x-api-force-patch': 'true'})
                except ClarityError as e:
                    stats.error('Submit timesheet %s' % ts_id, e)

    def _get_or_create_timesheet(self, client, res_id, period_id, cache):
        key = (str(res_id), str(period_id))
        if key not in cache:
            flt = '(resourceId = %s) and (timePeriodId = %s)' % (res_id, period_id)
            found = list(client.iterate('timesheets', ['resourceId', 'timePeriodId', 'status'], flt, 5))
            if found:
                cache[key] = found[0]
            else:
                cache[key] = client.post('timesheets', {
                    'status': '0',
                    'timePeriodId': int(period_id) if str(period_id).isdigit() else period_id,
                    'resourceId': int(res_id) if str(res_id).isdigit() else res_id})
        return cache[key]

    def _step_import_timesheets(self, client, stats, full):
        Line = self.env['account.analytic.line'].with_context(clarity_sync=True)
        factor = self._factor()
        date_from = fields.Date.context_today(self) - timedelta(days=self.timesheet_days_back or 45)
        flt = "(timePeriodFinish >= '%sT00:00:00')" % date_from
        for ts in client.iterate('timesheets', ['resourceId', 'timePeriodId', 'timePeriodStart', 'timePeriodFinish',
                                                'status'], flt, self.page_size):
            status = str(lookup_id(ts.get('status')) or '0')
            if self.import_timesheet_status == 'approved' and status not in APPROVED_TS_STATUS:
                continue
            employee = self._employee_for_resource(ts.get('resourceId'))
            if not employee:
                stats.skipped += 1
                continue
            ts_id = internal_id(ts)
            for entry in client.iterate('timesheets/%s/timeEntries' % ts_id, ['taskId', 'actuals'], None, 500):
                task = self._task_for(entry.get('taskId'))
                if not task:
                    stats.skipped += 1
                    continue
                entry_id = internal_id(entry)
                for day, value in tsv_segments(entry.get('actuals')):
                    key = '%s:%s' % (entry_id, day)
                    try:
                        with self.env.cr.savepoint():
                            hours = round(value / factor, 4)
                            line = Line.search([('clarity_entry_key', '=', key)], limit=1)
                            if not hours:
                                if line:
                                    line.unlink()
                                continue
                            vals = {'unit_amount': hours, 'date': day, 'task_id': task.id,
                                    'project_id': task.project_id.id, 'employee_id': employee.id}
                            if line:
                                line.write(vals)
                                stats.updated += 1
                            else:
                                vals.update({'name': _('Clarity timesheet %s', task.clarity_code or task.name),
                                             'clarity_origin': 'clarity', 'clarity_export_state': 'imported',
                                             'clarity_entry_key': key, 'clarity_timesheet_id': ts_id,
                                             'clarity_entry_id': entry_id})
                                Line.create(vals)
                                stats.created += 1
                    except Exception as e:
                        stats.error('%s %s' % (employee.name, day), e)

    # ==================================================== single-record sync
    def _sync_single_project(self, clarity_project_id):
        """Used by the webhook and the *Sync with Clarity* project action."""
        self.ensure_one()
        self = self.sudo()
        client = self._client()
        stats = SyncStats()
        data = client.get('projects/%s' % clarity_project_id,
                          params={'fields': ','.join(PROJECT_FIELDS + self._map_attrs('project'))})
        project = self._import_project(data, stats)
        if self.sync_tasks and project.clarity_sync_tasks:
            self._step_tasks(client, stats, True, projects=project)
        return project, stats
