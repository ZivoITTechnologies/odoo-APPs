import base64
import io
from datetime import datetime

from openpyxl import Workbook

from odoo.exceptions import UserError
from odoo.tests import tagged

from .common import FastagCommon

CSV = """FASTag Account Statement,,,,,,
Customer ID,884422,,,,,
,,,,,,
Transaction Date Time,Transaction ID,Vehicle Number,Toll Plaza Name,Activity,Amount (Rs),Closing Balance
10-03-2026 10:00:00,T1,TS09AB1234,Alpha Test Toll Plaza,Toll Debit,300.00,"4,700.00"
10-03-2026 12:30:00,T2,TS09AB1234,Brand New Plaza,Toll Debit,120.00,"4,580.00"
11-03-2026 09:00:00,R1,,,Recharge,"2,000.00","6,580.00"
11-03-2026 09:30:00,T3,TS09AB1234,Alpha Test Toll Plaza,Toll Debit,abc,"6,580.00"
,,,,Total,420.00,
"""


@tagged('post_install', '-at_install', 'zivoit_fastag')
class TestImport(FastagCommon):

    def wizard(self, name, content, account=None):
        wizard = self.env['zivoit.fastag.import'].create({
            'account_id': (account or self.account).id, 'filename': name, 'file': base64.b64encode(content)})
        wizard.action_read()
        return wizard

    def test_csv_statement(self):
        wizard = self.wizard('statement.csv', CSV.encode())
        self.assertEqual(wizard.state, 'map')
        self.assertEqual(wizard.column_ids.mapped('target'), [
            'date', 'reference', 'vehicle_number', 'plaza_name', 'type', 'amount', 'closing_balance'])
        wizard.action_import()
        log = wizard.log_id
        self.assertEqual((log.state, log.created, log.errors), ('partial', 3, 1))
        self.assertIn('"abc" is not an amount', log.details)
        line = self.line('T1')
        self.assertEqual(line.vehicle_id, self.vehicle)
        self.assertEqual(line.tag_id, self.tag)
        self.assertEqual(line.driver_id, self.driver)
        self.assertEqual(line.plaza_id, self.plaza)
        self.assertEqual(line.date, datetime(2026, 3, 10, 4, 30))
        self.assertEqual(self.line('T2').plaza_id.name, 'Brand New Plaza')
        self.assertEqual(self.line('R1').type, 'recharge')
        self.assertEqual(self.line('R1').expense_amount, 0)
        self.assertEqual(self.account.balance, 6580)
        # The same file again adds nothing.
        again = self.wizard('statement.csv', CSV.encode())
        again.action_import()
        self.assertEqual((again.log_id.created, again.log_id.known), (0, 3))

    def test_excel_with_debit_credit_and_time(self):
        book = Workbook()
        sheet = book.active
        sheet.append(['Statement of account'])
        sheet.append([])
        sheet.append(['Txn Date', 'Txn Time', 'Vehicle No', 'Plaza Name', 'Debit', 'Credit', 'Tag ID'])
        sheet.append([datetime(2026, 3, 10), '10:00 AM', 'TS09AB1234', 'Alpha Test', 300, None, 'TAG0001'])
        sheet.append([datetime(2026, 3, 10), '10:00 AM', 'TS09AB1234', 'Alpha Test', 300, None, 'TAG0001'])
        sheet.append([datetime(2026, 3, 11), '09:15 AM', '', '', None, 1500, ''])
        stream = io.BytesIO()
        book.save(stream)
        wizard = self.wizard('statement.xlsx', stream.getvalue())
        wizard.action_import()
        # There is no reference column: identical rows are kept and a second import is still safe.
        self.assertEqual(wizard.log_id.created, 3, wizard.log_id.details)
        self.assertEqual(wizard.review_count, 1)
        lines = wizard.log_id.transaction_ids
        self.assertEqual(set(lines.mapped('type')), {'toll', 'recharge'})
        self.assertTrue(all(line.reference.startswith('AUTO-') for line in lines))
        again = self.wizard('statement.xlsx', stream.getvalue())
        again.action_import()
        self.assertEqual((again.log_id.created, again.log_id.known), (0, 3))

    def test_mapping_is_checked_and_remembered(self):
        content = b'When,Bill Date,What,Amount\n01-03-2026,01-03-2026,Alpha Test,300\n'
        wizard = self.env['zivoit.fastag.import'].create({
            'account_id': self.account.id, 'filename': 'a.csv', 'file': base64.b64encode(content)})
        with self.assertRaises(UserError):
            wizard.action_read()
        wizard = self.wizard('a.csv', b'Date,Vehicle,Code X,Amount\n01-03-2026,TS09AB1234,Alpha Test,300\n')
        column = wizard.column_ids.filtered(lambda item: item.name == 'Code X')
        self.assertEqual(column.target, 'ignore')
        column.target = 'amount'
        with self.assertRaises(UserError):
            wizard.action_import()
        column.target = 'plaza_name'
        wizard.action_import()
        self.assertEqual(wizard.log_id.transaction_ids.plaza_id, self.plaza)
        again = self.wizard('a.csv', b'Date,Vehicle,Code X,Amount\n02-03-2026,TS09AB1234,Alpha Test,300\n')
        self.assertEqual(again.column_ids.filtered(lambda item: item.name == 'Code X').target, 'plaza_name')

    def test_statuses(self):
        log = self.ingest(
            self.row('S1', status='DEBITED'), self.row('S2', '2026-03-11 10:00', status='FAILED'),
            self.row('S3', '2026-03-12 10:00', status='REVERSED'))
        self.assertEqual((log.created, log.skipped), (3, 1))
        self.assertFalse(self.line('S2'))
        refund = self.line('S3-REV')
        self.assertEqual(refund.reversal_of_id, self.line('S3'))
        self.assertEqual((self.line('S3') | refund).mapped('expense_amount'), [300, -300])
        # A toll that is reversed later gets its refund on the next import, once.
        for expected in (1, 0):
            log = self.ingest(self.row('S1', status='REVERSED'))
            self.assertEqual(log.created, expected)
        self.assertEqual(self.line('S1-REV').amount, 300)

    def test_bad_rows_do_not_stop_the_import(self):
        log = self.ingest(
            self.row('B1', date='nonsense'), self.row('B2', date='2099-01-01 10:00'),
            self.row('B3', date='2001-01-01 10:00'), self.row('B4', amount=None), self.row('B5', amount='0'),
            {'error': 'broken'}, self.row('B6'))
        self.assertEqual((log.created, log.errors, log.skipped, log.state), (1, 5, 1, 'partial'))
        self.assertEqual(self.ingest(self.row('B7', date='')).state, 'failed')
        self.assertEqual(self.ingest().state, 'success')

    def test_late_vehicle_and_tag(self):
        self.ingest(self.row('L1', vehicle='KA01ZZ0001'), self.row('L2', '2026-03-11 10:00', vehicle='', tag_number='tag777'))
        self.assertEqual(self.line('L1').alert_ids.mapped('code'), ['unmatched'])
        vehicle = self.env['fleet.vehicle'].create({
            'model_id': self.vehicle_model.id, 'license_plate': 'KA-01-ZZ-0001', 'company_id': self.company.id})
        self.assertEqual(self.line('L1').vehicle_id, vehicle)
        self.assertEqual(self.line('L1').review_state, 'none')
        self.assertTrue(self.line('L1').service_log_id)
        self.env['zivoit.fastag.tag'].create({
            'name': 'TAG777', 'account_id': self.account.id, 'vehicle_id': vehicle.id})
        self.assertEqual(self.line('L2').vehicle_id, vehicle)
        self.assertEqual(vehicle.fastag_count, 2)

    def test_driver_history(self):
        old_driver = self.env['res.partner'].create({'name': 'Old Driver'})
        self.vehicle.log_drivers.unlink()
        self.env['fleet.vehicle.assignation.log'].create({
            'vehicle_id': self.vehicle.id, 'driver_id': old_driver.id,
            'date_start': '2026-03-01', 'date_end': '2026-03-31'})
        self.ingest(self.row('D1'), self.row('D2', '2026-04-10 10:00'))
        self.assertEqual(self.line('D1').driver_id, old_driver)
        self.assertEqual(self.line('D2').driver_id, self.driver)

    def test_balance_order(self):
        self.ingest(self.row('W2', '2026-03-12 10:00', closing_balance='700'),
                    self.row('W1', '2026-03-10 10:00', closing_balance='1000'))
        self.assertEqual(self.account.balance, 700)
        # Older rows do not change the balance. Newer rows without a closing balance move it.
        self.ingest(self.row('W0', '2026-03-01 10:00'), self.row('W3', '2026-03-13 10:00', amount='300'))
        self.assertEqual(self.account.balance, 400)
        # A recharge that arrives late still counts, and so do corrections.
        self.ingest(self.row('W4', '2026-03-12 18:00', amount='1000', type='Recharge', vehicle='', plaza=''))
        self.assertEqual(self.account.balance, 1400)
        self.line('W3').amount = 500
        self.assertEqual(self.account.balance, 1200)
        self.line('W4').unlink()
        self.assertEqual(self.account.balance, 200)
        self.account.balance = 900
        self.ingest(self.row('W5', '2026-03-14 10:00'))
        self.assertEqual(self.account.balance, 900, 'A balance typed today already includes older tolls')
        self.assertTrue(self.account.is_low)
        self.account.low_alert_sent = False
        self.account._check_low_balance()
        self.account._check_low_balance()
        self.assertEqual(len(self.account.activity_ids), 1)

    def test_five_thousand_rows(self):
        rows = [self.row(f'P{index}', datetime(2025, 1 + index % 12, 1 + index % 28, index % 24, index % 60),
                         vehicle='TS09AB1234' if index % 2 else 'TS09AB9999') for index in range(5000)]
        log = self.ingest(*rows)
        self.assertEqual(log.created, 5000)
        services = self.env['fleet.vehicle.log.services'].search([('vehicle_id', 'in', (self.vehicle | self.vehicle_2).ids)])
        self.assertAlmostEqual(sum(services.mapped('amount')), 1500000)
