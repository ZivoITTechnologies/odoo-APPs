from odoo.exceptions import UserError, ValidationError
from odoo.tests import tagged

from .common import FastagCommon


@tagged('post_install', '-at_install', 'zivoit_fastag')
class TestTripAccounting(FastagCommon):

    def trip(self, **values):
        return self.env['zivoit.fastag.trip'].create({
            'vehicle_id': self.vehicle.id, 'origin': 'Hyderabad', 'destination': 'Pune',
            'date_start': '2026-03-10 00:00:00', 'date_end': '2026-03-11 00:00:00', 'state': 'done', **values})

    def services(self):
        return self.env['fleet.vehicle.log.services'].search([('vehicle_id', '=', self.vehicle.id)])

    def test_trip_collects_tolls(self):
        self.ingest(self.row('T1'), self.row('T2', '2026-03-12 10:00'))
        trip = self.trip(toll_budget=500)
        self.assertEqual(trip.transaction_ids, self.line('T1'))
        # Crossings that arrive after the trip was created are attached as well.
        self.ingest(self.row('T3', '2026-03-10 18:00'), self.row('T4', '2026-03-10 18:00', vehicle='TS09AB9999'))
        self.assertEqual((trip.toll_total, trip.toll_count, trip.toll_variance), (600, 2, 100))
        self.ingest(self.row('T3', '2026-03-10 18:00', status='REVERSED'))
        self.assertEqual(trip.toll_total, 300)
        trip.date_end = '2026-03-10 06:00:00'
        self.assertEqual(trip.transaction_ids, self.line('T1'))
        trip.action_reset()
        self.assertFalse(trip.transaction_ids)

    def test_trip_overlap(self):
        self.trip()
        with self.assertRaises(ValidationError):
            self.trip(date_start='2026-03-10 12:00:00', date_end='2026-03-12 00:00:00')
        self.trip(date_start='2026-03-11 00:00:00', date_end='2026-03-12 00:00:00')
        with self.assertRaises(ValidationError):
            self.trip(date_start='2026-04-02 00:00:00', date_end='2026-04-01 00:00:00')
        planned = self.trip(date_start='2026-03-10 12:00:00', date_end=False, state='planned')
        with self.assertRaises(ValidationError):
            planned.action_start()

    def test_trip_invoice(self):
        customer = self.env['res.partner'].create({'name': 'Customer'})
        self.ingest(self.row('I1'))
        trip = self.trip(partner_id=customer.id, rebill=True, markup=10)
        trip.action_create_invoice()
        self.assertEqual(trip.invoice_id.amount_untaxed, 330)
        self.assertEqual(trip.invoice_id.partner_id, customer)
        trip.invoice_id.action_post()
        with self.assertRaises(UserError):
            trip.action_create_invoice()
        with self.assertRaises(UserError):
            trip.action_reset()
        with self.assertRaises(UserError):
            trip.unlink()
        # Tolls that arrive after the invoice do not change the invoiced trip.
        self.ingest(self.row('I2', '2026-03-10 18:00'))
        self.assertEqual(trip.toll_total, 300)
        trip.invoice_id.button_draft()
        trip.invoice_id.button_cancel()
        trip.action_create_invoice()
        self.assertEqual(trip.invoice_id.state, 'draft')
        with self.assertRaises(UserError):
            self.trip(vehicle_id=self.vehicle_2.id, partner_id=customer.id).action_create_invoice()

    def test_customer_does_not_pay_a_double_deduction(self):
        customer = self.env['res.partner'].create({'name': 'Customer'})
        self.ingest(self.row('DD1'), self.row('DD2', '2026-03-10 10:03'))
        trip = self.trip(partner_id=customer.id, rebill=True)
        self.assertEqual((trip.toll_total, trip.toll_billable), (600, 300))
        self.line('DD2').action_dispute()
        self.assertEqual(trip.toll_billable, 300)
        trip.action_create_invoice()
        self.assertEqual(trip.invoice_id.amount_untaxed, 300)
        self.line('DD2').dispute_ids.action_cancel()
        self.line('DD2').action_clear()
        self.assertEqual(trip.toll_billable, 600, 'The toll was accepted as correct')

    def test_fleet_costs(self):
        self.ingest(self.row('F1'), self.row('F2', '2026-03-10 18:00'), self.row('F3', '2026-03-11 10:00'))
        self.assertEqual(sorted(self.services().mapped('amount')), [300, 600])
        self.account.service_log_mode = 'transaction'
        self.assertEqual(self.services().mapped('amount'), [300, 300, 300])
        self.account.service_log_mode = 'day'
        self.assertEqual(sorted(self.services().mapped('amount')), [300, 600])
        self.line('F2').vehicle_id = self.vehicle_2
        self.assertEqual(self.services().mapped('amount'), [300, 300])
        self.line('F3').unlink()
        self.assertEqual(len(self.services()), 1)
        self.account.service_log_mode = 'none'
        self.assertFalse(self.services())

    def test_day_uses_indian_time(self):
        # 01:00 in India is the evening before in UTC.
        self.ingest(self.row('Z1', '2026-03-10 01:00'))
        self.assertEqual(str(self.line('Z1').date_day), '2026-03-10')

    def test_journal_entries(self):
        with self.assertRaises(UserError):
            self.account.action_post_entries()
        plan = self.env['account.analytic.plan'].create({'name': 'Vehicles'})
        analytic = self.env['account.analytic.account'].create({'name': 'TS09AB1234', 'plan_id': plan.id})
        self.vehicle.fastag_analytic_id = analytic
        self.ingest(self.row('E1'), self.row('E2', '2026-03-10 18:00', vehicle='TS09AB9999'),
                    self.row('E3', '2026-03-10 19:00', amount='5000', type='Recharge', vehicle=''),
                    self.row('E4', '2026-03-11 10:00'), self.row('E5', '2026-03-11 12:00', type='Refund'))
        with self.assertRaises(UserError):
            self.account.action_post_entries()
        self.account.action_create_default_accounts()
        self.account.action_create_default_accounts()
        self.account.action_post_entries()
        moves = self.Transaction.search([('account_id', '=', self.account.id)]).move_id.sorted('date')
        self.assertEqual(len(moves), 2)
        self.assertEqual(set(moves.mapped('state')), {'posted'})
        first = {line.account_id: line for line in moves[0].line_ids if line.account_id != self.account.expense_account_id}
        self.assertEqual(first[self.account.wallet_account_id].balance, 4400)
        self.assertEqual(first[self.account.recharge_account_id].balance, -5000)
        costs = moves[0].line_ids.filtered(lambda line: line.account_id == self.account.expense_account_id)
        self.assertEqual(costs.mapped('balance'), [300, 300])
        cost = costs.filtered(lambda line: line.vehicle_id == self.vehicle)
        self.assertEqual(cost.analytic_distribution, {str(analytic.id): 100})
        # The second day has a toll and a refund of the same amount.
        self.assertEqual(sum(moves[1].line_ids.mapped('debit')), 0)
        with self.assertRaises(UserError):
            self.account.action_post_entries()
        with self.assertRaises(UserError):
            self.line('E1').amount = 1
        with self.assertRaises(UserError):
            self.line('E1').unlink()
        # A cancelled entry frees its transactions.
        moves[0].button_draft()
        moves[0].button_cancel()
        self.assertFalse(self.line('E1').is_posted)
        self.account.entry_period = 'month'
        self.account.action_post_entries()
        self.assertTrue(self.line('E1').is_posted)
        self.assertNotEqual(self.line('E1').move_id, moves[0])

    def test_automatic_posting(self):
        self.account.action_create_default_accounts()
        self.account.auto_post = True
        self.ingest(self.row('AP1'))
        self.env['zivoit.fastag.account']._cron_daily()
        self.assertTrue(self.line('AP1').is_posted)
        self.ingest(self.row('AP2', '2026-03-12 10:00'))
        self.account.journal_id = False
        self.env['zivoit.fastag.account']._cron_daily()
        self.env['zivoit.fastag.account']._cron_daily()
        self.assertFalse(self.line('AP2').is_posted)
        self.assertEqual(len(self.account.activity_ids), 1)

    def test_statement_report(self):
        self.ingest(self.row('V1'), self.row('V2', '2026-03-12 10:00', vehicle='TS09AB9999', amount='500'),
                    self.row('V3', '2026-03-12 10:00', vehicle='XX00XX0000'))
        self.company.external_report_layout_id = self.env.ref('web.external_layout_standard')
        wizard = self.env['zivoit.fastag.statement'].create({'date_from': '2026-03-01', 'date_to': '2026-03-31'})
        self.assertEqual([section['total'] for section in wizard._sections()], [500, 300, 300])
        self.assertEqual(wizard.action_print()['report_name'], 'zivoit_fastag_connector.report_statement')
        html = self.env['ir.actions.report']._render_qweb_html(
            'zivoit_fastag_connector.report_statement', wizard.ids)[0].decode()
        self.assertIn('Unknown vehicle', html)
        self.assertIn('TS 09 AB 1234', html)
        wizard.vehicle_ids = self.vehicle
        self.assertEqual(len(wizard._sections()), 1)
        wizard.date_from = '2026-03-20'
        with self.assertRaises(UserError):
            wizard.action_print()

    def test_dashboard(self):
        self.ingest(self.row('H1'))
        for days in (30, 90, 365, 7):
            data = self.Transaction.get_dashboard_data(days)
            self.assertEqual(len(data['trend']['labels']), len(data['trend']['values']))
        year = self.Transaction.get_dashboard_data(365)
        self.assertEqual(year['spend'], 300)
        self.assertEqual(year['vehicles'][0]['id'], self.vehicle.id)
