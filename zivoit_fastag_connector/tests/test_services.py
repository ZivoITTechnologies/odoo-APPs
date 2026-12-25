from datetime import datetime

from odoo.tests import BaseCase, tagged

from ..services import normalise, statement
from ..services.fastag_api import dig, render_template


@tagged('post_install', '-at_install', 'zivoit_fastag')
class TestServices(BaseCase):

    def test_amount(self):
        cases = {
            '80.00': (80, ''), 'Rs. 1,240.50': (1240.5, ''), 'INR 95': (95, ''), '-115.00': (-115, '-'),
            '+ 500.00': (500, '+'), '80.00 DR': (-80, '-'), '500 Cr': (500, '+'), '(80)': (-80, '-'),
            '\u20b9 1,00,000': (100000, ''), 75: (75, ''), -20.5: (-20.5, '-')}
        for value, expected in cases.items():
            self.assertEqual(normalise.amount(value), expected, value)
        for value in ('', None, 'free', '1.2.3', float('nan'), True):
            with self.assertRaises(ValueError):
                normalise.amount(value)

    def test_moment(self):
        expected = datetime(2026, 4, 14, 5, 50)
        for text in ('14-04-2026 11:20:00', '14/04/2026 11:20', '14-Apr-2026 | 11:20 AM', '2026-04-14 11:20:00',
                     '2026-04-14T11:20:00+05:30', '2026-04-14T05:50:00Z', '14 Apr 2026 11:20', '1776145800',
                     '1776145800000', '20260414112000'):
            self.assertEqual(normalise.moment(text, 'Asia/Kolkata'), expected, text)
        self.assertEqual(normalise.moment('14-04-2026', 'Asia/Kolkata', '11:20 AM'), expected)
        self.assertEqual(normalise.moment(datetime(2026, 4, 14), 'Asia/Kolkata', 11.0 / 24 + 20 / 1440), expected)
        # Day comes first: 3 April, not 4 March.
        self.assertEqual(normalise.moment('03/04/2026 12:00', 'UTC').month, 4)
        for text in ('', None, 'yesterday', '32-01-2026'):
            with self.assertRaises(ValueError):
                normalise.moment(text, 'Asia/Kolkata')

    def test_type_class_plaza(self):
        kinds = {
            ('Toll debit', ''): 'toll', ('Debit', ''): 'toll', ('Wallet top-up (UPI)', ''): 'recharge',
            ('', '+'): 'recharge', ('', '-'): 'toll', ('Refund of toll', '+'): 'refund',
            ('Chargeback accepted', ''): 'refund', ('Credit', ''): 'recharge', ('Airport parking', ''): 'parking',
            ('Tag issuance fee', ''): 'fee', ('Toll charge credit card', ''): 'toll', ('Recharge', ''): 'recharge'}
        for (text, sign), kind in kinds.items():
            self.assertEqual(normalise.transaction_type(text, sign), kind, text)
        for value, code in {'VC7': '7', 'Class 12': '12', '04': '4', 'VC20': '4', 'VC99': False, None: False}.items():
            self.assertEqual(normalise.vehicle_class(value), code)
        self.assertEqual(normalise.plaza_key('KORLAPAHAD Toll-Plaza'), normalise.plaza_key('Korlapahad'))
        self.assertEqual(normalise.plate(' ts-09 ab 1234 '), 'TS09AB1234')

    def test_paths_and_templates(self):
        payload = {'data': {'rows': [{'plaza': {'name': 'X'}}]}}
        self.assertEqual(dig(payload, 'data.rows.0.plaza.name'), 'X')
        self.assertIsNone(dig(payload, 'data.missing.name'))
        self.assertIs(dig(payload, ''), payload)
        self.assertEqual(
            render_template({'a': '{{page}}', 'q': ['v={{ vehicle }}!']}, {'page': 2, 'vehicle': 'TS1'}),
            {'a': 2, 'q': ['v=TS1!']})

    def test_headings(self):
        cases = {
            'Transaction Date & Time': 'date', 'Transaction ID': 'reference', 'Txn Date': 'date',
            'Vehicle Registration Number': 'vehicle_number', 'Vehicle Class': 'vehicle_class',
            'Toll Plaza Name': 'plaza_name', 'Plaza Code': 'plaza_code', 'Closing Balance (Rs)': 'closing_balance',
            'Opening Balance': 'ignore', 'Amount (Dr)': 'debit', 'Amount (CR)': 'credit', 'Amount': 'amount',
            'Activity': 'type', 'Tag Account No': 'tag_number', 'Lane ID': 'lane', 'Processed Date Time': 'ignore',
            'Unique Transaction ID': 'reference', 'Something Else': 'ignore', 'Transaction Status': 'status'}
        for heading, target in cases.items():
            self.assertEqual(statement.heading_target(heading), target, heading)

    def test_statement_files(self):
        with self.assertRaises(statement.StatementError):
            statement.read_rows('a.pdf', b'%PDF-1.7')
        with self.assertRaises(statement.StatementError):
            statement.read_rows('a.csv', b'')
        with self.assertRaises(statement.StatementError):
            statement.read_rows('a.xlsx', b'PK\x03\x04broken')
        rows = statement.read_rows('a.csv', 'Date;Amount;Plaza\n01-01-2026;80;"A; B"\n'.encode('utf-16'))
        self.assertEqual(rows[1], ['01-01-2026', '80', 'A; B'])
        with self.assertRaises(statement.StatementError):
            statement.find_header([['hello', 'world'], ['1', '2']])
