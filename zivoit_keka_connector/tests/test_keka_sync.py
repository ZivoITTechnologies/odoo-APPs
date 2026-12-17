# -*- coding: utf-8 -*-
from datetime import datetime, timedelta

from odoo import fields
from odoo.exceptions import UserError
from odoo.tests import TransactionCase, tagged

from .fake_keka import DEP_ENG, DEP_QA, EMP, LT_CASUAL, FakeKeka, FakeSession


@tagged('post_install', '-at_install', 'keka')
class TestKekaSync(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env = cls.env(context=dict(cls.env.context, tracking_disable=True))
        cls.company = cls.env.company
        cls.company.resource_calendar_id.tz = 'Asia/Kolkata'
        cls.conn = cls.env['keka.connection'].create({
            'name': 'Keka Test',
            'keka_company': 'zivodemo',
            'client_id': 'client',
            'client_secret': 'secret',
            'api_key': 'apikey',
            'tz': 'Asia/Kolkata',
            'import_from_date': fields.Date.today() - timedelta(days=20),
            'attendance_days_back': 20,
        })

    def setUp(self):
        super().setUp()
        self.server = FakeKeka(today=fields.Date.today())
        self.env = self.env(context=dict(self.env.context, keka_test_session=FakeSession(self.server)))
        self.conn = self.conn.with_env(self.env)

    def _connect(self):
        self.conn.action_test_connection()
        self.assertEqual(self.conn.state, 'connected')

    def _employee(self, number):
        return self.env['hr.employee'].with_context(active_test=False).search(
            [('keka_employee_number', '=', number)])

    # ------------------------------------------------------------------
    def test_01_test_connection(self):
        self._connect()
        self.assertTrue(self.conn.sudo().access_token)
        self.assertTrue(self.conn.token_expiry)
        self.conn.action_disconnect()
        self.assertEqual(self.conn.state, 'draft')
        self.assertFalse(self.conn.sudo().access_token)

    def test_02_bad_credentials(self):
        self.conn.client_secret = 'wrong'
        self.conn.action_test_connection()
        self.assertEqual(self.conn.state, 'error')
        self.assertIn('authentication failed', self.conn.last_error)
        with self.assertRaises(UserError):
            self.conn.action_sync_now()

    def test_03_full_import(self):
        self._connect()
        logs = self.conn._run_sync()
        self.assertFalse(logs.filtered(lambda l: l.state == 'failed'),
                         logs.filtered(lambda l: l.state == 'failed').mapped('message'))

        # organisation
        departments = self.env['hr.department'].search([('keka_connection_id', '=', self.conn.id)])
        self.assertEqual(len(departments), 3)
        qa = departments.filtered(lambda d: d.keka_id == DEP_QA)
        eng = departments.filtered(lambda d: d.keka_id == DEP_ENG)
        self.assertEqual(qa.parent_id, eng)
        self.assertEqual(self.conn.job_count, 4)
        self.assertEqual(self.conn.location_count, 2)
        hyd = self.env['hr.work.location'].search([('keka_id', '!=', False), ('name', '=', 'Hyderabad HQ')])
        self.assertEqual(hyd.address_id.city, 'Hyderabad')
        self.assertEqual(hyd.address_id.country_id.code, 'IN')

        # employees
        self.assertEqual(self.conn.employee_count, 7, 'the relieved employee is archived')
        self.assertEqual(self.env['hr.employee'].with_context(active_test=False).search_count(
            [('keka_connection_id', '=', self.conn.id)]), 8)
        ragesh, nimish, megha = self._employee('ZIT001'), self._employee('ZIT002'), self._employee('ZIT004')
        self.assertEqual(nimish.name, 'Nimish Rao')
        self.assertEqual(nimish.work_email, 'nimish@zivo-demo.com')
        self.assertEqual(nimish.parent_id, ragesh)
        self.assertEqual(nimish.department_id, eng)
        self.assertEqual(nimish.job_id.name, 'Senior Odoo Developer')
        self.assertEqual(nimish.work_location_id, hyd)
        self.assertEqual(nimish.keka_attendance_number, '002')
        self.assertEqual(nimish.private_city, 'Hyderabad')
        self.assertEqual(nimish.private_state_id.name, 'Telangana')
        self.assertEqual(megha.sex, 'female')
        self.assertEqual(eng.manager_id, ragesh)
        relieved = self._employee('ZIT008')
        self.assertFalse(relieved.active)
        self.assertEqual(relieved.keka_employment_status, 'relieved')

        # leave types and requests
        self.assertEqual(self.conn.leave_type_count, 3)
        leaves = self.env['hr.leave'].search([('keka_connection_id', '=', self.conn.id)])
        self.assertEqual(len(leaves), 4, 'rejected request must be skipped by default')
        approved = leaves.filtered(lambda l: l.employee_id == nimish)
        self.assertEqual(approved.state, 'validate')
        self.assertEqual(approved.keka_status, 'approved')
        half_day = leaves.filtered(lambda l: l.employee_id == megha)
        self.assertEqual(half_day.state, 'confirm')
        self.assertEqual(half_day.request_date_from_period, 'am')
        self.assertEqual(half_day.request_date_to_period, 'am')
        self.assertAlmostEqual(half_day.number_of_days, 0.5)
        in_approval = leaves.filtered(lambda l: l.employee_id == self._employee('ZIT003'))
        self.assertEqual(in_approval.keka_status, 'in_approval')

        # balances
        self.assertEqual(self.conn.balance_count, 21)
        balance = self.env['keka.leave.balance'].search([
            ('employee_id', '=', nimish.id), ('keka_leave_type_name', '=', 'Earned Leave')])
        self.assertAlmostEqual(balance.available, 11.75)

        # attendance: 7 employees per weekday, one day without punch-out skipped
        keka_days = {r['attendanceDate'][:10] for r in self.server.attendance
                     if r['employeeNumber'] == 'ZIT001'}
        expected = len(keka_days) * 7 - 1
        self.assertEqual(self.conn.attendance_count, expected)
        attendance = self.env['hr.attendance'].search([('employee_id', '=', nimish.id)], limit=1,
                                                      order='check_in desc')
        source = next(r for r in self.server.attendance if r['employeeNumber'] == 'ZIT002'
                      and r['attendanceDate'][:10] == str(attendance.check_in.date()))
        local_in = datetime.fromisoformat(source['firstInOfTheDay']['timestamp'])
        self.assertEqual(attendance.check_in, local_in - timedelta(hours=5, minutes=30),
                         'Keka local time must be stored in UTC')
        self.assertTrue(attendance.keka_effective_hours > 0)

        att_log = logs.filtered(lambda l: l.entity == 'attendance' and l.direction == 'import')
        self.assertEqual(att_log.state, 'success')
        self.assertTrue(att_log.line_ids.filtered(lambda l: 'No punch-out' in l.message))

    def test_04_second_run_is_idempotent(self):
        self._connect()
        self.conn._run_sync()
        counts = (self.conn.employee_count, self.conn.attendance_count, self.conn.leave_count)
        logs = self.conn._run_sync(full=True)
        self.conn.invalidate_recordset()
        self.assertEqual((self.conn.employee_count, self.conn.attendance_count, self.conn.leave_count), counts)
        imports = logs.filtered(lambda l: l.direction == 'import' and l.entity != 'leave_balance')
        self.assertEqual(sum(imports.mapped('created_count')), 0)
        self.assertFalse(self.server.created_leaves, 'imported leaves must never be pushed back')

    def test_05_match_existing_employee(self):
        existing = self.env['hr.employee'].create({'name': 'Ravi T', 'work_email': 'RAVI@zivo-demo.com'})
        self._connect()
        self.conn._run_sync(entities={'employee'})
        self.assertEqual(existing.keka_id, EMP[5])
        self.assertEqual(existing.name, 'Ravi Teja')
        self.assertEqual(self.env['hr.employee'].search_count([('work_email', 'ilike', 'ravi@zivo-demo.com')]), 1)

    def test_06_leave_status_changes_in_keka(self):
        self._connect()
        self.conn._run_sync(entities={'employee', 'leave_type', 'leave'})
        leave = self.env['hr.leave'].search([('keka_id', '=', self.server.leave_requests[2]['id'])])
        self.assertEqual(leave.state, 'confirm')
        self.server.leave_requests[2]['status'] = 1
        self.conn._run_sync(entities={'leave'})
        self.assertEqual(leave.state, 'validate')
        self.server.leave_requests[2]['status'] = 3
        self.conn._run_sync(entities={'leave'})
        self.assertEqual(leave.with_context(active_test=False).state, 'cancel')

    def test_07_push_leave_to_keka(self):
        self._connect()
        self.conn._run_sync(entities={'department', 'job', 'location', 'employee', 'leave_type'})
        priya = self._employee('ZIT007')
        casual = self.env['hr.leave.type'].search([('keka_id', '=', LT_CASUAL)])
        day = fields.Date.today() + timedelta(days=50)
        while day.weekday() >= 5:
            day += timedelta(days=1)
        leave = self.env['hr.leave'].with_context(tracking_disable=True).create({
            'employee_id': priya.id, 'holiday_status_id': casual.id,
            'request_date_from': day, 'request_date_to': day, 'private_name': 'Trip',
        })
        self.assertEqual(leave.keka_push_state, 'pending')
        logs = self.conn._run_sync(entities={'leave'})
        export = logs.filtered(lambda l: l.direction == 'export')
        self.assertEqual(export.created_count, 1)
        sent = self.server.created_leaves[-1]
        self.assertEqual(sent['employeeId'], EMP[6])
        self.assertEqual(sent['leaveTypeId'], LT_CASUAL)
        self.assertEqual(sent['fromDate'], day.isoformat())
        self.assertEqual((sent['fromSession'], sent['toSession']), (0, 1))
        self.assertEqual(leave.keka_push_state, 'done')
        self.assertEqual(leave.keka_id, sent['id'])

    def test_08_push_leave_button_error(self):
        self._connect()
        employee = self.env['hr.employee'].create({'name': 'Not In Keka'})
        leave_type = self.env['hr.leave.type'].create({'name': 'Local', 'requires_allocation': False})
        day = fields.Date.today() + timedelta(days=60)
        while day.weekday() >= 5:
            day += timedelta(days=1)
        leave = self.env['hr.leave'].create({
            'employee_id': employee.id, 'holiday_status_id': leave_type.id,
            'request_date_from': day, 'request_date_to': day})
        with self.assertRaises(UserError):
            leave.action_keka_push()

    def test_09_create_and_update_employee_in_keka(self):
        self._connect()
        self.conn._run_sync(entities={'department', 'job', 'employee'})
        new = self.env['hr.employee'].create({
            'name': 'Kiran Reddy', 'work_email': 'kiran@zivo-demo.com', 'keka_create_in_keka': True,
            'department_id': self.env['hr.department'].search([('keka_id', '=', DEP_ENG)]).id})
        logs = self.conn._run_sync(entities={'employee'})
        export = logs.filtered(lambda l: l.direction == 'export')
        self.assertEqual(export.created_count, 1)
        created = self.server.created_employees[-1]
        self.assertEqual(created['Email'], 'kiran@zivo-demo.com')
        self.assertEqual((created['FirstName'], created['LastName']), ('Kiran', 'Reddy'))
        self.assertEqual(created['department'], DEP_ENG)
        self.assertEqual(new.keka_id, created['id'])

        nimish = self._employee('ZIT002')
        nimish.work_phone = '+91 40 1234 5678'
        self.assertTrue(nimish.keka_push_pending)
        nimish.with_context(keka_test_session=FakeSession(self.server)).action_keka_push()
        self.assertFalse(nimish.keka_push_pending)
        emp_id, payload = self.server.updated_personal[-1]
        self.assertEqual(emp_id, EMP[1])
        self.assertEqual(payload['workPhone'], '+91 40 1234 5678')
        self.assertEqual(payload['currentAddress']['city'], 'Hyderabad')

    def test_10_employee_without_email_fails_cleanly(self):
        self._connect()
        self.env['hr.employee'].create({'name': 'No Mail', 'keka_create_in_keka': True})
        logs = self.conn._run_sync(entities={'employee'})
        export = logs.filtered(lambda l: l.direction == 'export')
        self.assertEqual(export.state, 'partial')
        self.assertEqual(export.failed_count, 1)
        self.assertIn('work email', export.line_ids.message)

    def test_11_push_attendance_punches(self):
        self._connect()
        self.conn._run_sync(entities={'employee'})
        self.conn.write({'attendance_sync': 'both', 'ingestion_url': 'https://cin01.a.keka.com/v1/logs',
                         'ingestion_api_key': 'ingest-key', 'device_identifier': 'odoo-device-1'})
        self.conn.action_test_connection()
        nimish = self._employee('ZIT002')
        check_in = fields.Datetime.now().replace(microsecond=0, second=0) - timedelta(hours=3)
        attendance = self.env['hr.attendance'].create({
            'employee_id': nimish.id, 'check_in': check_in, 'check_out': check_in + timedelta(hours=2)})
        logs = self.conn._run_sync(entities={'attendance'})
        export = logs.filtered(lambda l: l.direction == 'export')
        self.assertEqual(export.state, 'success', export.message)
        punches = [p for p in self.server.punches if p['EmployeeAttendanceNumber'] == '002']
        self.assertEqual([p['Status'] for p in punches], [0, 1])
        local = check_in + timedelta(hours=5, minutes=30)
        self.assertEqual(punches[0]['Timestamp'], local.strftime('%Y-%m-%dT%H:%M:%S'))
        self.assertEqual(punches[0]['DeviceIdentifier'], 'odoo-device-1')
        self.assertTrue(attendance.keka_in_pushed and attendance.keka_out_pushed)
        # nothing sent twice
        self.conn._run_sync(entities={'attendance'})
        self.assertEqual(len([p for p in self.server.punches if p['EmployeeAttendanceNumber'] == '002']), 2)

    def test_12_punch_push_without_setup_is_skipped(self):
        self._connect()
        self.conn.attendance_sync = 'export'
        self.conn.action_test_connection()
        logs = self.conn._run_sync(entities={'attendance'})
        self.assertEqual(logs.state, 'skipped')

    def test_13_unknown_employee_is_reported(self):
        self._connect()
        self.conn._run_sync(entities={'leave_type'})
        logs = self.conn._run_sync(entities={'leave'})
        imported = logs.filtered(lambda l: l.direction == 'import')
        self.assertEqual(imported.state, 'partial')
        self.assertTrue(all('not imported yet' in m for m in imported.line_ids.mapped('message')))

    def test_14_api_failure_is_logged_not_raised(self):
        self._connect()
        self.server.throttle_next = 50
        logs = self.conn._run_sync(entities={'department'})
        self.assertEqual(logs.state, 'failed')
        self.assertIn('429', logs.message + str(logs.mapped('message')) or '')

    def test_15_wizard_and_cron(self):
        self._connect()
        wizard = self.env['keka.sync.wizard'].create({
            'connection_id': self.conn.id, 'do_attendance': False, 'do_balances': False,
            'do_leaves': False})
        action = wizard.action_run()
        self.assertEqual(action['res_model'], 'keka.sync.log')
        self.assertTrue(self.conn.employee_count)
        self.conn.next_sync_at = fields.Datetime.now() - timedelta(minutes=1)
        self.env['keka.connection']._cron_sync_all()
        self.assertGreater(self.conn.next_sync_at, fields.Datetime.now())
        self.assertTrue(self.conn.last_sync_at)

    def test_16_smart_buttons(self):
        self._connect()
        for method in ('action_view_employees', 'action_view_departments', 'action_view_jobs',
                       'action_view_locations', 'action_view_leave_types', 'action_view_leaves',
                       'action_view_attendances', 'action_view_balances', 'action_view_logs',
                       'action_view_errors', 'action_open_sync_wizard'):
            action = getattr(self.conn, method)()
            self.assertIn('res_model', action)
            self.env[action['res_model']].search(action.get('domain') or [])

    def test_17_refresh_employee(self):
        self._connect()
        self.conn._run_sync(entities={'employee'})
        nimish = self._employee('ZIT002')
        nimish.with_context(keka_sync=True).name = 'Old Name'
        self.server.employees[1]['displayName'] = 'Nimish R. Rao'
        nimish.action_keka_refresh()
        self.assertEqual(nimish.name, 'Nimish R. Rao')

    def test_18_two_way_does_not_overwrite_odoo_changes(self):
        self._connect()
        self.conn._run_sync(entities={'employee'})
        nimish = self._employee('ZIT002')
        nimish.work_phone = '+91 40 9999 0000'
        logs = self.conn._run_sync(entities={'employee'})
        self.assertEqual(nimish.work_phone, '+91 40 9999 0000')
        self.assertFalse(nimish.keka_push_pending)
        self.assertEqual(self.server.updated_personal[-1][1]['workPhone'], '+91 40 9999 0000')
        export = logs.filtered(lambda l: l.direction == 'export')
        self.assertEqual(export.updated_count, 1)

    def test_19_failed_push_keeps_odoo_values(self):
        self._connect()
        self.conn._run_sync(entities={'employee'})
        nimish = self._employee('ZIT002')
        nimish.work_phone = '+91 40 1111 2222'
        self.server.throttle_next = 0
        original = self.server.handle

        def broken(method, url, **kw):
            if method == 'PUT':
                from .fake_keka import FakeResponse
                return FakeResponse(400, {'succeeded': False, 'message': 'Invalid phone'})
            return original(method, url, **kw)
        self.server.handle = broken
        self.conn._run_sync(entities={'employee'})
        self.assertEqual(nimish.work_phone, '+91 40 1111 2222')
        self.assertTrue(nimish.keka_push_pending)
        self.assertIn('Invalid phone', nimish.keka_push_error)
