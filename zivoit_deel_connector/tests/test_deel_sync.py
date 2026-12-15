# -*- coding: utf-8 -*-
from unittest.mock import MagicMock, patch

from odoo import fields
from odoo.exceptions import UserError
from odoo.tests import tagged

from odoo.addons.account.tests.common import AccountTestInvoicingCommon

from ..models.deel_api import DeelClient


@tagged('post_install', '-at_install', 'deel')
class TestDeelSync(AccountTestInvoicingCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.user.write({'group_ids': [
            (4, cls.env.ref('zivoit_deel_connector.group_deel_manager').id),
            (4, cls.env.ref('project.group_project_manager').id),
            (4, cls.env.ref('hr_timesheet.group_hr_timesheet_approver').id),
        ]})
        cls.deel_vendor = cls.env['res.partner'].create({'name': 'Deel Inc.', 'supplier_rank': 1})
        cls.backend = cls.env['deel.backend'].create({
            'name': 'Deel Test',
            'environment': 'demo',
            'company_id': cls.env.company.id,
            'purchase_journal_id': cls.company_data['default_journal_purchase'].id,
            'expense_account_id': cls.company_data['default_account_expense'].id,
            'deel_partner_id': cls.deel_vendor.id,
            'invoices_since': fields.Date.to_date('2026-01-01'),
        })

    def _sync(self):
        return self.backend._run_full_sync()

    def test_01_test_connection(self):
        self.backend.action_test_connection()
        self.assertEqual(self.backend.state, 'connected')
        self.assertIn('Northwind', self.backend.organization_name)

    def test_02_full_sync(self):
        logs = self._sync()
        self.assertFalse(logs.filtered(lambda l: l.state != 'success'), logs.mapped('message'))
        b = self.backend
        self.assertEqual(self.env['hr.department'].search_count([('deel_id', '!=', False)]), 5)
        self.assertEqual(b.legal_entity_count, 2)
        self.assertEqual(b.employee_count, 10)
        self.assertEqual(b.contract_count, 10)
        self.assertEqual(b.invoice_count, 33)
        self.assertEqual(b.timesheet_count, 20)
        self.assertEqual(b.time_off_count, 6)
        self.assertEqual(b.state, 'connected')
        self.assertEqual(b.last_sync_state, 'success')

        priya = self.env['hr.employee'].search([('deel_person_id', '=', 'hris_001')])
        self.assertEqual(priya.name, 'Priya Sharma')
        self.assertEqual(priya.country_id.code, 'IN')
        self.assertEqual(priya.department_id.name, 'Engineering')
        self.assertEqual(priya.parent_id.deel_person_id, 'hris_008', 'manager hierarchy imported')

        contract = self.env['deel.contract'].search([('deel_id', '=', 'ctr_002')])
        self.assertEqual(contract.category, 'contractor')
        self.assertTrue(contract.is_time_based)
        self.assertTrue(contract.partner_id, 'contractor vendor created')
        self.assertEqual(contract.currency_id.name, 'USD')
        eor = self.env['deel.contract'].search([('deel_id', '=', 'ctr_003')])
        self.assertEqual(eor.category, 'eor')
        self.assertEqual(eor.currency_id.name, 'EUR')
        self.assertTrue(eor.currency_id.active, 'currency activated automatically')
        self.assertFalse(eor.partner_id)
        self.assertEqual(eor.legal_entity_id.deel_id, 'le_us01')

    def test_03_vendor_bills(self):
        self._sync()
        invoices = self.env['deel.invoice'].search([('backend_id', '=', self.backend.id)])
        paid = invoices.filtered(lambda i: i.status == 'paid')
        self.assertTrue(paid)
        self.assertEqual(paid.mapped('move_id'), paid.mapped('move_id').filtered(lambda m: m.move_type == 'in_invoice'))
        self.assertFalse((invoices - paid).mapped('move_id'), 'only paid invoices billed by default')
        self.assertEqual(len(paid.filtered('move_id')), len(paid))

        inv = self.env['deel.invoice'].search([('deel_id', '=', 'inv_003_9')])
        move = inv.move_id
        self.assertEqual(move.state, 'draft')
        self.assertEqual(move.partner_id, self.deel_vendor, 'EOR invoices billed to the Deel vendor')
        self.assertEqual(move.currency_id.name, 'EUR')
        self.assertEqual(move.ref, inv.name)
        self.assertEqual(move.deel_invoice_id, inv)
        self.assertEqual(len(move.invoice_line_ids), 2, 'worker amount + Deel fee')
        self.assertAlmostEqual(move.amount_total, inv.total, places=2)
        self.assertFalse(move.invoice_line_ids.tax_ids)

        contractor_inv = self.env['deel.invoice'].search([('deel_id', '=', 'inv_002_9')])
        self.assertEqual(contractor_inv.move_id.partner_id, contractor_inv.contract_id.partner_id)

        fee_inv = self.env['deel.invoice'].search([('deel_id', '=', 'dinv_9')])
        self.assertEqual(fee_inv.invoice_type, 'deel_fee')
        self.assertEqual(len(fee_inv.move_id.invoice_line_ids), 1)
        self.assertGreater(self.backend.total_spend, 0)

    def test_04_idempotent(self):
        self._sync()
        moves_before = self.env['account.move'].search_count([('deel_invoice_id', '!=', False)])
        logs = self._sync()
        self.assertEqual(sum(logs.mapped('created_count')), 0, 'second sync creates nothing new')
        self.assertGreater(sum(logs.mapped('updated_count')), 0)
        self.assertEqual(self.backend.contract_count, 10)
        self.assertEqual(self.backend.employee_count, 10)
        self.assertEqual(self.env['account.move'].search_count([('deel_invoice_id', '!=', False)]), moves_before)

    def test_05_match_existing_employee_by_email(self):
        existing = self.env['hr.employee'].create({'name': 'P. Sharma', 'work_email': 'priya.sharma@northwind.example'})
        self._sync()
        existing.invalidate_recordset()
        self.assertEqual(existing.deel_person_id, 'hris_001')
        self.assertEqual(self.env['hr.employee'].search_count([('work_email', '=', 'priya.sharma@northwind.example')]), 1)

    def test_06_no_employee_creation(self):
        self.backend.create_missing_employees = False
        self._sync()
        self.assertEqual(self.backend.employee_count, 0)
        self.assertEqual(self.backend.contract_count, 10)

    def test_07_auto_post_and_trigger(self):
        self.backend.write({'auto_post_bills': True, 'bill_trigger': 'approved'})
        self._sync()
        invoices = self.env['deel.invoice'].search([('backend_id', '=', self.backend.id)])
        self.assertTrue(all(invoices.mapped('move_id')))
        self.assertEqual(set(invoices.mapped('move_id.state')), {'posted'})

    def test_08_missing_accounting_setup(self):
        self.backend.write({'create_vendor_bills': False})
        self._sync()
        inv = self.env['deel.invoice'].search([('status', '=', 'paid')], limit=1)
        self.assertFalse(inv.move_id)
        self.backend.expense_account_id = False
        with self.assertRaises(UserError):
            inv.action_create_bill()
        self.backend.expense_account_id = self.company_data['default_account_expense']
        inv.action_create_bill()
        self.assertTrue(inv.move_id)

    def test_09_push_timesheets(self):
        self._sync()
        contract = self.env['deel.contract'].search([('deel_id', '=', 'ctr_002')])
        project = self.env['project.project'].create({'name': 'Client Portal'})
        line = self.env['account.analytic.line'].create({
            'name': 'Checkout page', 'project_id': project.id, 'employee_id': contract.employee_id.id,
            'unit_amount': 6.5, 'date': fields.Date.today(),
        })
        other_emp = self.env['deel.contract'].search([('deel_id', '=', 'ctr_003')]).employee_id
        other = self.env['account.analytic.line'].create({
            'name': 'EOR work', 'project_id': project.id, 'employee_id': other_emp.id,
            'unit_amount': 3, 'date': fields.Date.today(),
        })
        self.backend.push_timesheets_enabled = True
        logs = self.backend._run_full_sync(steps=['push_timesheets'])
        self.assertEqual(logs.created_count, 1)
        self.assertEqual(line.deel_sync_state, 'synced')
        self.assertTrue(line.deel_timesheet_id.startswith('ts_demo_'))
        self.assertEqual(other.deel_sync_state, 'not_synced', 'EOR employees are not time based')
        pushed = self.env['deel.timesheet'].search([('analytic_line_id', '=', line.id)])
        self.assertEqual(pushed.source, 'odoo')
        # second run does not push twice
        logs = self.backend._run_full_sync(steps=['push_timesheets'])
        self.assertEqual(logs.created_count, 0)

    def test_10_push_error_marks_line(self):
        self._sync()
        contract = self.env['deel.contract'].search([('deel_id', '=', 'ctr_006')])
        project = self.env['project.project'].create({'name': 'Infra'})
        line = self.env['account.analytic.line'].create({
            'name': 'Terraform', 'project_id': project.id, 'employee_id': contract.employee_id.id,
            'unit_amount': 2, 'date': fields.Date.today()})
        client = MagicMock()
        from ..models.deel_api import DeelApiError
        client.create_timesheet.side_effect = DeelApiError('Contract is not time based', 400)
        stats = {'created': 0, 'updated': 0, 'failed': 0, 'errors': []}
        self.backend._push_timesheets(client, stats)
        self.assertEqual(stats['failed'], 1)
        self.assertEqual(line.deel_sync_state, 'error')
        self.assertIn('not time based', line.deel_sync_error)

    def test_11_real_client_mapping(self):
        """Production mode with a mocked HTTP layer using Deel API payload shapes."""
        self.backend.write({'environment': 'production', 'api_token': 'secret-token'})
        self.assertEqual(self.backend.api_base_url, 'https://api.letsdeel.com/rest/v2')
        responses = {
            'people': {'data': [{'id': 'p1', 'full_name': 'Ana Lima', 'work_email': 'ana@x.test', 'country': 'BR',
                                 'hiring_type': 'contractor', 'hiring_status': 'active',
                                 'employments': [{'job_title': 'Designer'}]}], 'page': {'total_rows': 1}},
            'contracts': {'data': [{'id': 'c1', 'title': 'Design work', 'type': 'pay_as_you_go_time_based',
                                    'status': 'in_progress',
                                    'worker': {'id': 'p1', 'full_name': 'Ana Lima', 'email': 'ana@x.test'},
                                    'compensation_details': {'amount': '40', 'currency_code': 'USD', 'scale': 'hourly'}}],
                          'page': {'cursor': None}},
            'invoices': {'data': [{'id': 'i1', 'label': 'INV-1', 'status': 'paid', 'currency': 'USD',
                                   'total': '1640', 'amount': '1600', 'deel_fee': '40', 'contract_id': 'c1',
                                   'issued_at': '2026-11-30T00:00:00Z', 'paid_at': '2026-12-02T00:00:00Z'}]},
        }

        def fake_get(self_client, path, params=None):
            return responses.get(path, {'data': []})

        with patch.object(DeelClient, 'get', fake_get):
            logs = self.backend._run_full_sync(steps=['people', 'contracts', 'invoices'])
        self.assertFalse(logs.filtered(lambda l: l.state != 'success'), logs.mapped('message'))
        emp = self.env['hr.employee'].search([('deel_person_id', '=', 'p1')])
        self.assertEqual(emp.job_title, 'Designer')
        inv = self.env['deel.invoice'].search([('deel_id', '=', 'i1')])
        self.assertEqual(inv.contract_id.employee_id, emp)
        self.assertAlmostEqual(inv.move_id.amount_total, 1640.0)

    def test_12_api_error_logged(self):
        self.backend.write({'environment': 'production', 'api_token': 'bad'})
        from ..models.deel_api import DeelApiError

        def boom(self_client, path, params=None):
            raise DeelApiError('Deel API error 401: Unauthorized', status_code=401)

        with patch.object(DeelClient, 'get', boom):
            logs = self.backend._run_full_sync(steps=['people'])
            self.assertEqual(logs.state, 'failed')
            self.assertIn('Unauthorized', logs.message)
            action = self.backend.action_test_connection()
            self.assertEqual(action['params']['type'], 'danger')
        self.assertEqual(self.backend.state, 'error')

    def test_13_missing_token(self):
        self.backend.write({'environment': 'sandbox', 'api_token': False})
        logs = self.backend._run_full_sync()
        self.assertEqual(logs.operation, 'connection')
        self.assertEqual(logs.state, 'failed')

    def test_14_bad_record_does_not_stop_sync(self):
        stats = {'created': 0, 'updated': 0, 'failed': 0, 'errors': []}
        client = MagicMock()
        client.list_contracts.return_value = iter([
            {'id': 'ok1', 'title': 'Fine', 'type': 'eor'},
            {'title': 'no id'},
            {'id': 'ok2', 'title': 'Fine 2', 'type': 'fixed_rate'},
        ])
        self.backend._sync_contracts(client, stats)
        self.assertEqual(stats['created'], 2)
        self.assertEqual(stats['failed'], 1)

    def test_15_wizard_and_cron(self):
        wizard = self.env['deel.sync.wizard'].create({
            'backend_id': self.backend.id, 'invoices': False, 'deel_fee_invoices': False,
            'timesheets': False, 'time_off': False})
        action = wizard.action_run()
        logs = self.env['deel.sync.log'].browse(action['domain'][0][2])
        self.assertEqual(set(logs.mapped('operation')), {'departments', 'legal_entities', 'people', 'contracts'})
        self.assertTrue(logs[0].name.startswith('DEEL/'))
        # cron ignores demo connections and must not crash
        self.env['deel.backend']._cron_sync_all()
        action = self.backend.action_sync_now()
        self.assertEqual(action['tag'], 'display_notification')
        for method in ('action_open_employees', 'action_open_contracts', 'action_open_invoices',
                       'action_open_bills', 'action_open_timesheets', 'action_open_time_off',
                       'action_open_logs', 'action_open_webhooks', 'action_open_legal_entities'):
            self.assertEqual(getattr(self.backend, method)()['type'], 'ir.actions.act_window')

    def test_16_access_rights(self):
        user = self.env['res.users'].create({
            'name': 'Deel Reader', 'login': 'deel_reader',
            'group_ids': [(6, 0, [self.env.ref('zivoit_deel_connector.group_deel_user').id])],
        })
        self._sync()
        contracts = self.env['deel.contract'].with_user(user).search([])
        self.assertEqual(len(contracts), 10)
        from odoo.exceptions import AccessError
        with self.assertRaises(AccessError):
            contracts[0].with_user(user).write({'name': 'hack'})
        with self.assertRaises(AccessError):
            self.backend.with_user(user).api_token  # noqa: B018
