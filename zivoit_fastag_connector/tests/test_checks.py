from datetime import timedelta

from odoo import fields
from odoo.exceptions import UserError, ValidationError
from odoo.tests import tagged

from .common import FastagCommon


@tagged('post_install', '-at_install', 'zivoit_fastag')
class TestChecks(FastagCommon):

    def codes(self, reference):
        return sorted(self.line(reference).alert_ids.mapped('code'))

    def test_double_deduction(self):
        self.ingest(self.row('A1'), self.row('A2', '2026-03-10 10:04:00'), self.row('A3', '2026-03-10 11:30:00'),
                    self.row('A4', '2026-03-10 10:02:00', vehicle='TS09AB9999'))
        self.assertEqual([self.codes(name) for name in ('A1', 'A2', 'A3', 'A4')], [[], ['duplicate'], [], []])
        line = self.line('A2')
        self.assertEqual((line.review_state, line.amount_at_risk, line.duplicate_of_id), ('to_review', 300, self.line('A1')))

    def test_out_of_order_duplicate(self):
        self.ingest(self.row('A2', '2026-03-10 10:04:00'))
        self.assertEqual(self.codes('A2'), [])
        self.ingest(self.row('A1'))
        self.assertEqual(self.codes('A2'), ['duplicate'])
        self.line('A1').unlink()
        self.assertEqual(self.codes('A2'), [])

    def test_class_and_rate(self):
        self.ingest(self.row('C1', amount='450', vehicle_class='VC12'),
                    self.row('C2', '2026-03-11 10:00', amount='303'), self.row('C3', '2026-03-12 10:00', amount='350'))
        self.assertEqual(self.codes('C1'), ['class', 'overcharge'])
        self.assertEqual(self.line('C1').amount_at_risk, 150)
        self.assertEqual(self.codes('C2'), [], 'Inside the 2 percent tolerance')
        self.assertEqual(self.codes('C3'), ['overcharge'])
        # A new rate becomes valid later and does not change the past.
        self.env['zivoit.fastag.plaza.rate'].create({
            'plaza_id': self.plaza.id, 'vehicle_class': '7', 'amount': 350, 'valid_from': '2026-04-01'})
        self.ingest(self.row('C4', '2026-04-02 10:00', amount='350'))
        self.assertEqual(self.codes('C4'), [])

    def test_impossible_journey(self):
        self.ingest(self.row('J1'), self.row('J2', '2026-03-10 10:40', plaza='Omega Test'),
                    self.row('J3', '2026-03-11 10:00'), self.row('J4', '2026-03-11 14:00', plaza='Omega Test'))
        self.assertEqual(self.codes('J2'), ['speed'])
        self.assertEqual(self.codes('J4'), [])

    def test_off_trip(self):
        self.company.fastag_flag_off_trip = True
        self.ingest(self.row('O1'))
        self.assertEqual(self.codes('O1'), ['off_trip'])
        self.env['zivoit.fastag.trip'].create({
            'vehicle_id': self.vehicle.id, 'origin': 'A', 'destination': 'B', 'state': 'done',
            'date_start': '2026-03-10 00:00:00', 'date_end': '2026-03-10 12:00:00'})
        self.assertEqual(self.codes('O1'), [])

    def test_decisions_are_kept(self):
        self.ingest(self.row('K1'), self.row('K2', '2026-03-10 10:04:00'))
        line = self.line('K2')
        line.action_clear()
        line._run_checks()
        self.assertEqual(line.review_state, 'cleared')
        line.action_reopen()
        self.assertEqual(line.review_state, 'to_review')

    def test_dispute_with_refund(self):
        today = fields.Datetime.now().replace(microsecond=0)
        first = today - timedelta(days=5)
        self.ingest(self.row('R1', first), self.row('R2', first + timedelta(minutes=3)))
        line = self.line('R2')
        line.action_dispute()
        dispute = line.dispute_ids
        self.assertEqual((dispute.reason, dispute.amount_claimed, dispute.state), ('duplicate', 300, 'draft'))
        self.assertEqual(dispute.deadline, line.date_day + timedelta(days=30))
        self.assertEqual(line.review_state, 'disputed')
        line.action_dispute()
        self.assertEqual(len(line.dispute_ids), 1, 'The open dispute is reused')
        dispute.action_raise()
        self.ingest(self.row('X1', today - timedelta(days=1), amount='50', type='Refund'))
        self.assertEqual(dispute.state, 'raised', 'Another amount does not close the dispute')
        self.ingest(self.row('X2', today - timedelta(days=1), type='Refund'))
        self.assertEqual(dispute.state, 'refunded')
        self.assertEqual(dispute.refund_id, self.line('X2'))
        self.assertEqual(dispute.amount_refunded, 300)
        self.assertEqual(line.review_state, 'cleared')
        with self.assertRaises(UserError):
            dispute.action_cancel()

    def test_dispute_rules(self):
        self.ingest(self.row('Q1'), self.row('Q2', '2026-03-10 10:04:00'),
                    self.row('Q3', '2026-03-11 10:04:00', type='Recharge'))
        with self.assertRaises(UserError):
            self.line('Q3').action_dispute()
        self.line('Q2').action_dispute()
        dispute = self.line('Q2').dispute_ids
        with self.assertRaises(ValidationError):
            dispute.amount_claimed = 301
        dispute.action_raise()
        with self.assertRaises(UserError):
            dispute.action_raise()
        dispute.action_reject()
        self.assertEqual(self.line('Q2').review_state, 'cleared')
        second = self.env['zivoit.fastag.dispute'].create({'transaction_id': self.line('Q2').id})
        second.action_cancel()
        self.assertEqual(self.line('Q2').review_state, 'to_review')

    def test_deadline_reminder(self):
        day = fields.Datetime.now().replace(microsecond=0) - timedelta(days=26)
        self.ingest(self.row('N1', day), self.row('N2', day + timedelta(minutes=2)))
        self.line('N2').action_dispute()
        dispute = self.line('N2').dispute_ids
        self.assertTrue(dispute.is_urgent)
        self.env['zivoit.fastag.dispute']._cron_reminders()
        self.env['zivoit.fastag.dispute']._cron_reminders()
        self.assertEqual(len(dispute.activity_ids), 1)

    def test_letter_and_email(self):
        self.ingest(self.row('M1'), self.row('M2', '2026-03-10 10:04:00'))
        self.line('M2').action_dispute()
        dispute = self.line('M2').dispute_ids
        html = self.env['ir.actions.report']._render_qweb_html(
            'zivoit_fastag_connector.report_dispute', dispute.ids)[0].decode()
        for text in ('M2', 'M1', 'TS 09 AB 1234', '10 Mar 2026 10:04:00', 'Alpha Test Toll Plaza'):
            self.assertIn(text, html)
        action = dispute.action_send_letter()
        composer = self.env['mail.compose.message'].with_context(**action['context']).create({})
        self.assertEqual(composer.partner_ids, self.issuer)
        self.assertIn('TS 09 AB 1234', composer.subject)
        composer._action_send_mail()
        self.assertEqual(dispute.state, 'raised')
        self.assertTrue(dispute.message_ids.filtered(lambda message: message.message_type == 'comment'))

    def test_learn_rates(self):
        self.ingest(*[self.row(f'LR{index}', f'2026-0{index}-10 10:00', amount='120', plaza='Omega Test')
                      for index in range(1, 5)])
        lines = self.Transaction.search([('plaza_id', '=', self.plaza_far.id)])
        today = fields.Datetime.now()
        for index, line in enumerate(lines):
            line.date = today - timedelta(days=index + 1)
        self.plaza_far.action_learn_rates()
        self.assertEqual(self.plaza_far.rate_ids.amount, 120)
        self.plaza_far.action_learn_rates()
        self.assertEqual(len(self.plaza_far.rate_ids), 1)
