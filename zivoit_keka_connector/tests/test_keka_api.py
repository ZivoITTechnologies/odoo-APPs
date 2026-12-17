# -*- coding: utf-8 -*-
from datetime import date

from odoo.tests import BaseCase, tagged

from ..models.keka_api import KekaApiError, KekaAuthError, KekaClient, date_windows
from .fake_keka import FakeKeka, FakeSession


@tagged('post_install', '-at_install', 'keka')
class TestKekaApiClient(BaseCase):

    def _client(self, server, secret='secret', **kw):
        return KekaClient('acme', 'client', secret, 'apikey', session=FakeSession(server),
                          sleep=lambda s: None, **kw)

    def test_urls(self):
        prod = KekaClient('https://Acme.keka.com/', 'a', 'b', 'c')
        self.assertEqual(prod.base_url, 'https://acme.keka.com/api/v1')
        self.assertEqual(prod.token_url, 'https://login.keka.com/connect/token')
        sandbox = KekaClient('acme', 'a', 'b', 'c', environment='sandbox')
        self.assertEqual(sandbox.base_url, 'https://acme.kekademo.com/api/v1')
        self.assertEqual(sandbox.token_url, 'https://login.kekademo.com/connect/token')

    def test_authenticate_and_token_callback(self):
        server = FakeKeka()
        stored = []
        client = self._client(server, token_callback=lambda t, e: stored.append((t, e)))
        payload = client.authenticate()
        self.assertTrue(payload['access_token'].startswith('tok-'))
        self.assertEqual(stored[0][0], payload['access_token'])
        self.assertGreater(client.token_expiry_ts, 0)

    def test_bad_credentials(self):
        with self.assertRaises(KekaAuthError):
            self._client(FakeKeka(), secret='wrong').authenticate()
        with self.assertRaises(KekaAuthError):
            KekaClient('acme', '', '', '', session=FakeSession(FakeKeka())).authenticate()

    def test_pagination_reads_every_page(self):
        server = FakeKeka(page_size_cap=3)
        employees = self._client(server).get_employees()
        self.assertEqual(len(employees), 8)
        pages = [c for c in server.calls if c[1].endswith('hris/employees')]
        self.assertEqual(len(pages), 3)
        self.assertEqual(pages[0][2]['pageNumber'], '1')

    def test_rate_limit_retry(self):
        server = FakeKeka()
        client = self._client(server)
        server.throttle_next = 2
        self.assertEqual(len(client.get_job_titles()), 4)

    def test_rate_limit_exhausted(self):
        server = FakeKeka()
        client = self._client(server)
        server.throttle_next = 10
        with self.assertRaises(KekaApiError) as err:
            client.get_job_titles()
        self.assertEqual(err.exception.status_code, 429)

    def test_expired_token_is_renewed(self):
        server = FakeKeka()
        client = self._client(server)
        client.authenticate()
        first = client.access_token
        server.expire_next = True
        self.assertEqual(len(client.get_locations()), 2)
        self.assertNotEqual(client.access_token, first)

    def test_api_error_message(self):
        server = FakeKeka()
        with self.assertRaises(KekaApiError) as err:
            self._client(server).create_employee({'FirstName': 'No email'})
        self.assertIn('Email is required', str(err.exception))

    def test_date_windows_respect_90_days(self):
        windows = date_windows(date(2026, 1, 1), date(2026, 12, 31))
        self.assertEqual(windows[0], (date(2026, 1, 1), date(2026, 3, 31)))
        self.assertEqual(windows[-1][1], date(2026, 12, 31))
        for start, end in windows:
            self.assertLessEqual((end - start).days, 89)
        self.assertEqual(date_windows(date(2026, 5, 1), date(2026, 5, 1)),
                         [(date(2026, 5, 1), date(2026, 5, 1))])

    def test_long_attendance_range_is_split(self):
        server = FakeKeka()
        client = self._client(server)
        client.get_attendance(date(2026, 1, 1), date(2026, 8, 1))
        ranges = [c for c in server.calls if c[1].endswith('time/attendance')]
        self.assertEqual(len(ranges), 3)

    def test_punch_batches(self):
        server = FakeKeka()
        client = self._client(server)
        punches = [{'DeviceIdentifier': 'd', 'EmployeeAttendanceNumber': '1',
                    'Timestamp': '2026-01-01T09:00:00', 'Status': 0}] * 2500
        client.push_punches('https://cin01.a.keka.com/v1/logs', 'ingest-key', punches)
        self.assertEqual(len(server.punches), 2500)
        batches = [c for c in server.calls if c[1] == '/v1/logs']
        self.assertEqual(len(batches), 3)
