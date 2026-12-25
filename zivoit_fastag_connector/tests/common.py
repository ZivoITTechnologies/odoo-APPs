import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

from odoo.addons.account.tests.common import AccountTestInvoicingCommon


class FastagCommon(AccountTestInvoicingCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.user.group_ids += (
            cls.env.ref('zivoit_fastag_connector.group_manager') + cls.env.ref('fleet.fleet_group_manager')
            + cls.env.ref('analytic.group_analytic_accounting'))
        cls.company = cls.env.company
        brand = cls.env['fleet.vehicle.model.brand'].create({'name': 'Test Trucks'})
        model = cls.env['fleet.vehicle.model'].create({'name': 'T1', 'brand_id': brand.id})
        cls.driver = cls.env['res.partner'].create({'name': 'Test Driver'})
        cls.vehicle, cls.vehicle_2 = cls.env['fleet.vehicle'].create([
            {'model_id': model.id, 'license_plate': plate, 'driver_id': cls.driver.id, 'company_id': cls.company.id}
            for plate in ('TS 09 AB 1234', 'TS09AB9999')])
        cls.vehicle_model = model
        cls.issuer = cls.env['res.partner'].create({'name': 'Test Issuer', 'email': 'issuer@example.com'})
        cls.account = cls.env['zivoit.fastag.account'].create({
            'name': 'Test Wallet', 'issuer_id': cls.issuer.id, 'provider': 'file', 'min_balance': 1000,
            'company_id': cls.company.id})
        cls.tag, cls.tag_2 = cls.env['zivoit.fastag.tag'].create([
            {'name': 'TAG0001', 'account_id': cls.account.id, 'vehicle_id': cls.vehicle.id, 'vehicle_class': '7'},
            {'name': 'TAG0002', 'account_id': cls.account.id, 'vehicle_id': cls.vehicle_2.id, 'vehicle_class': '7'}])
        cls.plaza = cls.env['zivoit.fastag.plaza'].create({
            'name': 'Alpha Test Toll Plaza', 'code': 'A1', 'latitude': 17.0, 'longitude': 78.0,
            'rate_ids': [(0, 0, {'vehicle_class': '7', 'amount': 300, 'valid_from': '2020-01-01'})]})
        cls.plaza_far = cls.env['zivoit.fastag.plaza'].create({
            'name': 'Omega Test', 'code': 'O9', 'latitude': 19.0, 'longitude': 78.0})
        cls.Transaction = cls.env['zivoit.fastag.transaction']

    @classmethod
    def row(cls, reference, date='2026-03-10 10:00:00', amount='300', plaza='Alpha Test', vehicle='TS09AB1234', **extra):
        return {'reference': reference, 'date': date, 'amount': amount, 'plaza_name': plaza,
                'vehicle_number': vehicle, **extra}

    @classmethod
    def ingest(cls, *rows, account=None, source='file'):
        return (account or cls.account)._ingest(list(rows), source)

    def line(self, reference, account=None):
        return self.Transaction.search([
            ('reference', '=', reference), ('account_id', '=', (account or self.account).id)])


class FakeProvider:
    """A small HTTP server that behaves like a FASTag data provider."""

    def __init__(self):
        self.requests = []
        self.answers = {}
        self.queue = []
        provider = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                size = int(self.headers.get('Content-Length', 0))
                body = json.loads(self.rfile.read(size) or b'{}')
                provider.requests.append((self.path, dict(self.headers), body))
                if provider.queue:
                    status, headers, answer = provider.queue.pop(0)
                else:
                    status, headers, answer = 200, {}, provider.answers.get(self.path, {})
                    if callable(answer):
                        answer = answer(body)
                data = answer if isinstance(answer, bytes) else json.dumps(answer).encode()
                self.send_response(status)
                for key, value in headers.items():
                    self.send_header(key, value)
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args):
                pass

        self.server = HTTPServer(('127.0.0.1', 0), Handler)
        self.url = f'http://127.0.0.1:{self.server.server_port}'
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def stop(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
