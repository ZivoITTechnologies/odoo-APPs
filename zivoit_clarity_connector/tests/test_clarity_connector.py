# -*- coding: utf-8 -*-
import json
from datetime import date, timedelta
from unittest.mock import patch

from odoo.exceptions import UserError
from odoo.tests import HttpCase, TransactionCase, tagged

from .mock_clarity_server import API_KEY, CLIENT_ID, MockClarityServer


class ClarityCommon:

    @classmethod
    def _setup_clarity(cls):
        cls.server = MockClarityServer().start()
        cls.mock = cls.server.app
        cls.Instance = cls.env['clarity.instance']
        cls.instance = cls.Instance.create({
            'name': 'Mock Clarity', 'base_url': cls.server.url, 'auth_type': 'api_key',
            'client_id': CLIENT_ID, 'api_key': API_KEY, 'auto_create_employees': False,
            'resource_match': 'email', 'page_size': 50,
        })
        # two employees already exist in Odoo (matched by e-mail), with users for assignment tests
        Users = cls.env['res.users'].with_context(no_reset_password=True)
        cls.user_john = Users.create({'name': 'John Smith', 'login': 'john.clarity', 'email': 'john.smith@example.com',
                                      'group_ids': [(6, 0, [cls.env.ref('project.group_project_user').id])]})
        cls.user_anita = Users.create({'name': 'Anita Patel', 'login': 'anita.clarity',
                                       'email': 'anita.patel@example.com',
                                       'group_ids': [(6, 0, [cls.env.ref('project.group_project_user').id])]})
        Emp = cls.env['hr.employee']
        cls.emp_john = Emp.search([('user_id', '=', cls.user_john.id)], limit=1) or Emp.create(
            {'name': 'John Smith', 'user_id': cls.user_john.id})
        cls.emp_john.work_email = 'JOHN.SMITH@example.com'
        cls.emp_anita = Emp.search([('user_id', '=', cls.user_anita.id)], limit=1) or Emp.create(
            {'name': 'Anita Patel', 'user_id': cls.user_anita.id})
        cls.emp_anita.work_email = 'anita.patel@example.com'

    def _logs_ok(self, logs):
        for log in logs:
            self.assertEqual(log.state, 'success', '%s: %s' % (log.operation, log.message))


@tagged('post_install', '-at_install', 'clarity')
class TestClarityConnector(ClarityCommon, TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._setup_clarity()

    @classmethod
    def tearDownClass(cls):
        cls.server.stop()
        super().tearDownClass()

    def setUp(self):
        super().setUp()
        self.mock.__init__(seed=True)  # the mock is not rolled back with the DB: reset it per test
        self.instance.timesheet_mode = 'none'

    # ---------------------------------------------------------------- auth
    def test_01_connection_api_key(self):
        self.instance.action_test_connection()
        self.assertEqual(self.instance.state, 'connected')
        self.assertEqual(self.instance.clarity_project_count, 4)

    def test_02_connection_bad_key_and_basic(self):
        self.instance.api_key = 'wrong'
        self.instance.action_test_connection()
        self.assertEqual(self.instance.state, 'error')
        self.assertIn('API-1029', self.instance.last_error)
        self.instance.write({'auth_type': 'basic', 'username': 'admin', 'password': 'clarity'})
        self.instance.action_test_connection()
        self.assertEqual(self.instance.state, 'connected')

    # -------------------------------------------------------------- import
    def test_03_full_import(self):
        logs = self.instance._run_sync()
        self._logs_ok(logs)
        self.assertEqual(self.emp_john.clarity_resource_id and self.emp_john.clarity_unique_name, 'jsmith')
        self.assertEqual(self.emp_anita.clarity_unique_name, 'apatel')
        res_log = logs.filtered(lambda l: l.operation == 'resources')
        self.assertEqual((res_log.updated, res_log.skipped), (2, 2), 'two matched, two not auto-created')

        projects = self.env['project.project'].search([('clarity_instance_id', '=', self.instance.id)])
        self.assertEqual(len(projects), 4)
        dcm = projects.filtered(lambda p: p.clarity_code == 'PR1001')
        self.assertEqual(dcm.name, 'Data Center Migration')
        self.assertEqual(str(dcm.date_start), '2026-01-05')
        self.assertEqual(str(dcm.date), '2026-09-30')
        self.assertEqual(dcm.clarity_stage, 'Execution')
        self.assertAlmostEqual(dcm.clarity_percent_complete, 45.0)
        self.assertEqual(dcm.user_id, self.user_john, 'manager resource mapped to the linked user')
        self.assertTrue(dcm.allow_timesheets and dcm.account_id)

        tasks = dcm.with_context(active_test=False).task_ids
        self.assertEqual(len(tasks), 5)
        sub = tasks.filtered(lambda t: t.clarity_code == 'PR1001-T02a')
        self.assertEqual(sub.parent_id.clarity_code, 'PR1001-T02')
        self.assertTrue(tasks.filtered(lambda t: t.name == 'Go-Live').clarity_is_milestone)
        done = tasks.filtered(lambda t: t.clarity_code == 'PR1001-T01')
        self.assertEqual(done.state, '1_done', 'completed Clarity task is closed in Odoo')
        self.assertIn(self.user_john, done.user_ids, 'assignment imported')
        self.assertIn(self.user_anita, sub.user_ids)
        self.assertFalse(dcm.clarity_dirty)

    def test_04_auto_create_and_pagination(self):
        self.instance.write({'auto_create_employees': True, 'page_size': 2})
        before = len(self.mock.calls)
        logs = self.instance._run_sync(steps=['resources', 'projects'])
        self._logs_ok(logs)
        self.assertEqual(self.env['hr.employee'].search_count([('clarity_instance_id', '=', self.instance.id)]), 4)
        self.assertTrue(self.env['hr.employee'].search([('work_email', '=', 'david.chen@example.com')]))
        # 4 resources + 4 projects with page size 2 -> 2 + 2 list calls (+ 1 empty probe at most)
        self.assertGreaterEqual(len(self.mock.calls) - before, 4)
        self.assertEqual(len(self.instance.project_ids), 4)

    def test_05_incremental_and_filter(self):
        self._logs_ok(self.instance._run_sync(steps=['projects']))
        for p in self.mock.data['projects'].values():
            p['lastUpdatedDate'] = '2020-01-01T00:00:00'
        target = next(p for p in self.mock.data['projects'].values() if p['code'] == 'PR1003')
        target.update({'name': 'Customer Portal Redesign v2', 'lastUpdatedDate': '2999-01-01T00:00:00'})
        log = self.instance._run_sync(steps=['projects'])
        self.assertEqual((log.created, log.updated), (0, 1), 'only the changed project is read')
        self.assertTrue(self.env['project.project'].search([('name', '=', 'Customer Portal Redesign v2')]))
        # filter on stage
        self.instance.project_filter = "(stage = 'planning')"
        log = self.instance._run_sync(steps=['projects'], full=True)
        self.assertEqual(log.updated, 1)

    def test_06_conflict_policy(self):
        self.instance._run_sync(steps=['projects'])
        project = self.env['project.project'].search([('clarity_code', '=', 'PR1002')])
        project.name = 'Renamed in Odoo'
        self.assertTrue(project.clarity_dirty)
        self.instance.conflict_policy = 'odoo_wins'
        self.instance._run_sync(steps=['projects'], full=True)
        self.assertEqual(project.name, 'Renamed in Odoo')
        self.instance.conflict_policy = 'clarity_wins'
        self.instance._run_sync(steps=['projects'], full=True)
        self.assertEqual(project.name, 'SAP S/4HANA Finance Rollout')
        self.assertFalse(project.clarity_dirty)

    def test_07_custom_attribute_mapping(self):
        field = self.env['ir.model.fields']._get('project.project', 'label_tasks')
        self.env['clarity.field.map'].create({'instance_id': self.instance.id, 'object_type': 'project',
                                              'clarity_attribute': 'businessUnit', 'odoo_field_id': field.id,
                                              'direction': 'both'})
        self._logs_ok(self.instance._run_sync(steps=['projects']))
        project = self.env['project.project'].search([('clarity_code', '=', 'PR1001')])
        self.assertEqual(project.label_tasks, 'Corporate IT')

    # -------------------------------------------------------------- export
    def test_08_push_project_and_task(self):
        self.instance.write({'export_projects': True, 'export_tasks': True})
        project = self.env['project.project'].create({
            'name': 'Odoo Born Project', 'clarity_instance_id': self.instance.id, 'clarity_push': True,
            'date_start': '2026-06-01', 'date': '2026-10-31'})
        task = self.env['project.task'].create({'name': 'Odoo Task', 'project_id': project.id})
        logs = self.instance._run_sync(steps=['export_projects', 'export_tasks'])
        self._logs_ok(logs)
        self.assertTrue(project.clarity_id)
        remote = self.mock.data['projects'][int(project.clarity_id)]
        self.assertEqual(remote['code'], 'ODOO-%05d' % project.id)
        self.assertEqual(remote['scheduleStart'], '2026-06-01T08:00:00')
        self.assertTrue(task.clarity_id)
        self.assertEqual(self.mock.tasks[int(project.clarity_id)][int(task.clarity_id)]['name'], 'Odoo Task')
        # update flows back as PATCH
        project.name = 'Odoo Born Project (renamed)'
        task.name = 'Odoo Task (renamed)'
        self.assertTrue(project.clarity_dirty and task.clarity_dirty)
        logs = self.instance._run_sync(steps=['export_projects', 'export_tasks'])
        self.assertEqual(sum(logs.mapped('updated')), 2)
        self.assertEqual(remote['name'], 'Odoo Born Project (renamed)')
        self.assertFalse(project.clarity_dirty)

    def test_09_push_duplicate_code_is_reported(self):
        self.instance.export_projects = True
        project = self.env['project.project'].create({'name': 'Dup', 'clarity_instance_id': self.instance.id,
                                                      'clarity_push': True, 'clarity_code': 'PR1001'})
        log = self.instance._run_sync(steps=['export_projects'])
        self.assertEqual(log.state, 'warning')
        self.assertIn('Duplicate', project.clarity_error)

    # ---------------------------------------------------------- timesheets
    def _week(self):
        monday = date.today() - timedelta(days=date.today().weekday())
        return monday, monday + timedelta(days=1)

    def test_10_timesheet_export_idempotent(self):
        self.instance.timesheet_mode = 'export'
        self._logs_ok(self.instance._run_sync(steps=['resources', 'projects', 'tasks']))
        task = self.env['project.task'].search([('clarity_code', '=', 'PR1001-T02')])
        mon, tue = self._week()
        Line = self.env['account.analytic.line']
        l1 = Line.create({'name': 'build', 'project_id': task.project_id.id, 'task_id': task.id,
                          'employee_id': self.emp_john.id, 'date': mon, 'unit_amount': 6})
        l2 = Line.create({'name': 'build', 'project_id': task.project_id.id, 'task_id': task.id,
                          'employee_id': self.emp_john.id, 'date': tue, 'unit_amount': 2.5})
        self.assertEqual(self.instance.pending_timesheet_count, 2)
        log = self.instance._run_sync(steps=['export_timesheets'])
        self._logs_ok(log)
        self.assertEqual((l1 | l2).mapped('clarity_export_state'), ['exported', 'exported'])
        ts = self.mock.data['timesheets'][int(l1.clarity_timesheet_id)]
        self.assertEqual(str(ts['resourceId']), self.emp_john.clarity_resource_id)
        entry = self.mock.entries[int(l1.clarity_timesheet_id)][int(l1.clarity_entry_id)]
        self.assertEqual(entry['actuals']['total'], 8.5 * 3600)
        self.assertEqual(len(entry['actuals']['segmentList']['segments']), 2)
        # change hours -> re-export patches the same entry, no duplicate
        l2.unit_amount = 4
        self.assertEqual(l2.clarity_export_state, 'pending')
        log = self.instance._run_sync(steps=['export_timesheets'])
        self.assertEqual((log.created, log.updated), (0, 1))
        self.assertEqual(len(self.mock.entries[int(l1.clarity_timesheet_id)]), 1)
        self.assertEqual(entry['actuals']['total'], 10 * 3600)

    def test_11_timesheet_export_errors_and_submit(self):
        self.instance.write({'timesheet_mode': 'export', 'submit_timesheets': True, 'actuals_unit': 'hours'})
        self.instance._run_sync(steps=['resources', 'projects', 'tasks'])
        task = self.env['project.task'].search([('clarity_code', '=', 'PR1002-T01')])
        local = self.env['project.task'].create({'name': 'Odoo only', 'project_id': task.project_id.id})
        mon, _tue = self._week()
        Line = self.env['account.analytic.line']
        ok = Line.create({'name': 'a', 'project_id': task.project_id.id, 'task_id': task.id,
                          'employee_id': self.emp_anita.id, 'date': mon, 'unit_amount': 3})
        bad = Line.create({'name': 'b', 'project_id': task.project_id.id, 'task_id': local.id,
                           'employee_id': self.emp_anita.id, 'date': mon, 'unit_amount': 1})
        log = self.instance._run_sync(steps=['export_timesheets'])
        self.assertEqual(log.state, 'warning')
        self.assertEqual(ok.clarity_export_state, 'exported')
        self.assertEqual(bad.clarity_export_state, 'error')
        self.assertIn('not linked', bad.clarity_error)
        ts = self.mock.data['timesheets'][int(ok.clarity_timesheet_id)]
        self.assertEqual(ts['status']['id'], '1', 'timesheet submitted')
        entry = self.mock.entries[int(ok.clarity_timesheet_id)][int(ok.clarity_entry_id)]
        self.assertEqual(entry['actuals']['total'], 3.0, 'hours unit respected')
        # submitted timesheet is locked -> later change is reported, not lost
        ok.unit_amount = 5
        log = self.instance._run_sync(steps=['export_timesheets'])
        self.assertEqual(ok.clarity_export_state, 'error')
        self.assertIn('cannot be changed', ok.clarity_error)

    def test_12_timesheet_import(self):
        self.instance.write({'timesheet_mode': 'import'})
        logs = self.instance._run_sync()
        self._logs_ok(logs)
        lines = self.env['account.analytic.line'].search([('clarity_origin', '=', 'clarity')])
        self.assertEqual(len(lines), 3)
        self.assertEqual(set(lines.mapped('unit_amount')), {8.0})
        self.assertEqual(lines.employee_id, self.emp_john)
        self.assertEqual(lines.task_id.clarity_code, 'PR1001-T01')
        # re-import is idempotent
        log = self.instance._run_sync(steps=['import_timesheets'])
        self.assertEqual((log.created, log.updated), (0, 3))
        self.assertEqual(self.env['account.analytic.line'].search_count([('clarity_origin', '=', 'clarity')]), 3)
        with self.assertRaises(UserError):
            lines[0].unit_amount = 1
        # imported lines are never exported back
        self.assertEqual(self.instance.pending_timesheet_count, 0)

    # ---------------------------------------------------------- resilience
    def test_13_retry_on_503(self):
        self.mock.fail_next = 2
        with patch('odoo.addons.zivoit_clarity_connector.services.clarity_client.time.sleep'):
            log = self.instance._run_sync(steps=['projects'])
        self._logs_ok(log)
        self.assertEqual(log.created, 4)

    def test_14_unreachable_server(self):
        self.instance.base_url = 'http://127.0.0.1:9'
        with patch('odoo.addons.zivoit_clarity_connector.services.clarity_client.time.sleep'):
            logs = self.instance._run_sync(steps=['projects'])
        self.assertEqual(logs.state, 'failed')
        self.assertEqual(self.instance.state, 'error')

    def test_15_cron_and_wizard(self):
        self.env['clarity.instance']._cron_sync_all()
        self.assertEqual(len(self.instance.project_ids), 4)
        wiz = self.env['clarity.sync.wizard'].create({'instance_id': self.instance.id, 'full_resync': True})
        action = wiz.action_run()
        self.assertEqual(action['res_model'], 'clarity.sync.log')

    def test_16_project_action(self):
        self.instance._run_sync(steps=['projects'])
        project = self.env['project.project'].search([('clarity_code', '=', 'PR1004')])
        remote = self.mock.data['projects'][int(project.clarity_id)]
        remote['name'] = 'Cyber Security Hardening – Phase 2'
        project.action_clarity_sync()
        self.assertEqual(project.name, 'Cyber Security Hardening – Phase 2')
        self.assertEqual(len(project.task_ids), 5)


@tagged('post_install', '-at_install', 'clarity')
class TestClarityWebhook(ClarityCommon, HttpCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._setup_clarity()

    @classmethod
    def tearDownClass(cls):
        cls.server.stop()
        super().tearDownClass()

    def test_webhook(self):
        url = '/clarity/webhook/%s' % self.instance.id
        pid = next(p['_internalId'] for p in self.mock.data['projects'].values() if p['code'] == 'PR1003')
        resp = self.url_open(url, data=json.dumps({'object': 'project', 'id': pid}),
                             headers={'X-Clarity-Token': 'nope', 'Content-Type': 'application/json'})
        self.assertEqual(resp.status_code, 401)
        resp = self.url_open(url, data=json.dumps({'object': 'project', 'id': pid}),
                             headers={'X-Clarity-Token': self.instance.webhook_token,
                                      'Content-Type': 'application/json'})
        self.assertEqual(resp.status_code, 200, resp.text)
        self.assertTrue(resp.json()['ok'])
        project = self.env['project.project'].search([('clarity_id', '=', str(pid))])
        self.assertEqual(project.name, 'Customer Portal Redesign')
        self.assertEqual(len(project.task_ids), 5)
