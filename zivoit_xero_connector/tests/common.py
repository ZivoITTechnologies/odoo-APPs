# -*- coding: utf-8 -*-
"""In-memory fake of the Xero Accounting API used by the test-suite."""
import json
import re
import uuid
from contextlib import contextmanager
from unittest.mock import patch

from odoo.addons.zivoit_xero_connector.models import xero_client as xc

TENANT = 'tenant-0001'


class FakeResponse:
    def __init__(self, status=200, payload=None, headers=None):
        self.status_code = status
        self._payload = payload
        self.headers = headers or {}
        self.content = json.dumps(payload).encode() if payload is not None else b''
        self.text = self.content.decode()

    def json(self):
        if self._payload is None:
            raise ValueError('no json')
        return self._payload


class FakeXero:
    """Very small behavioural model of Xero's API."""

    def __init__(self, tenants=None):
        self.tenants = tenants or [{'id': 'conn-1', 'tenantId': TENANT, 'tenantType': 'ORGANISATION',
                                    'tenantName': 'Demo Company (AU)'}]
        self.calls = []
        self.token_calls = []
        self.fail_next = []          # list of (status, headers) consumed by next API calls
        self.access_token = 'access-1'
        self.refresh_counter = 1
        self.organisation = {'Name': 'Demo Company (AU)', 'BaseCurrency': 'USD', 'CountryCode': 'AU'}
        self.accounts = [
            {'AccountID': 'acc-200', 'Code': '200', 'Name': 'Sales', 'Type': 'REVENUE', 'Class': 'REVENUE', 'Status': 'ACTIVE'},
            {'AccountID': 'acc-400', 'Code': '400', 'Name': 'Advertising', 'Type': 'EXPENSE', 'Class': 'EXPENSE', 'Status': 'ACTIVE'},
            {'AccountID': 'acc-090', 'Code': '090', 'Name': 'Business Bank Account', 'Type': 'BANK', 'Class': 'ASSET', 'Status': 'ACTIVE'},
        ]
        self.tax_rates = [
            {'Name': 'GST on Income', 'TaxType': 'OUTPUT', 'EffectiveRate': '15.0000', 'Status': 'ACTIVE',
             'CanApplyToRevenue': True, 'CanApplyToExpenses': False},
            {'Name': 'GST on Expenses', 'TaxType': 'INPUT', 'EffectiveRate': '15.0000', 'Status': 'ACTIVE',
             'CanApplyToRevenue': False, 'CanApplyToExpenses': True},
            {'Name': 'Exempt Income', 'TaxType': 'EXEMPTOUTPUT', 'EffectiveRate': '0.0000', 'Status': 'ACTIVE',
             'CanApplyToRevenue': True, 'CanApplyToExpenses': False},
        ]
        self.contacts = {}
        self.items = {}
        self.invoices = {}
        self.credit_notes = {}
        self.payments = {}

    # ------------------------------------------------------------ helpers
    @staticmethod
    def new_id():
        return str(uuid.uuid4())

    def add_contact(self, **vals):
        cid = vals.pop('ContactID', None) or self.new_id()
        c = {'ContactID': cid, 'ContactStatus': 'ACTIVE', 'UpdatedDateUTC': '/Date(1767225600000+0000)/'}
        c.update(vals)
        self.contacts[cid] = c
        return c

    def add_item(self, **vals):
        iid = vals.pop('ItemID', None) or self.new_id()
        item = {'ItemID': iid, 'IsSold': True, 'IsPurchased': True}
        item.update(vals)
        self.items[iid] = item
        return item

    def _totals(self, doc):
        sub = tax = 0.0
        for li in doc.get('LineItems') or []:
            if 'Quantity' not in li and 'LineAmount' not in li:
                continue
            amount = li.get('LineAmount')
            if amount is None:
                amount = float(li.get('Quantity', 1)) * float(li.get('UnitAmount', 0)) * (1 - float(li.get('DiscountRate', 0)) / 100)
                li['LineAmount'] = round(amount, 2)
            rate = next((float(t['EffectiveRate']) for t in self.tax_rates if t['TaxType'] == li.get('TaxType')), 0.0)
            if doc.get('LineAmountTypes') == 'NoTax':
                rate = 0.0
            if 'TaxAmount' not in li:
                if doc.get('LineAmountTypes') == 'Inclusive':
                    li['TaxAmount'] = round(li['LineAmount'] - li['LineAmount'] / (1 + rate / 100), 2)
                else:
                    li['TaxAmount'] = round(li['LineAmount'] * rate / 100, 2)
            if doc.get('LineAmountTypes') == 'Inclusive':
                sub += li['LineAmount'] - li['TaxAmount']
            else:
                sub += li['LineAmount']
            tax += li['TaxAmount']
        doc['SubTotal'] = round(sub, 2)
        doc['TotalTax'] = round(tax, 2)
        doc['Total'] = round(sub + tax, 2)
        doc.setdefault('AmountPaid', 0.0)
        doc['AmountDue'] = round(doc['Total'] - doc['AmountPaid'], 2)

    def add_invoice(self, **vals):
        iid = vals.pop('InvoiceID', None) or self.new_id()
        doc = {'InvoiceID': iid, 'Status': 'AUTHORISED', 'LineAmountTypes': 'Exclusive', 'CurrencyCode': 'USD',
               'DateString': '2026-03-01T00:00:00', 'DueDateString': '2026-03-31T00:00:00',
               'UpdatedDateUTC': '/Date(1767225600000+0000)/'}
        doc.update(vals)
        self._totals(doc)
        self.invoices[iid] = doc
        return doc

    def add_credit_note(self, **vals):
        cid = vals.pop('CreditNoteID', None) or self.new_id()
        doc = {'CreditNoteID': cid, 'Status': 'AUTHORISED', 'LineAmountTypes': 'Exclusive', 'CurrencyCode': 'USD',
               'DateString': '2026-03-05T00:00:00'}
        doc.update(vals)
        self._totals(doc)
        self.credit_notes[cid] = doc
        return doc

    def add_payment(self, **vals):
        pid = vals.pop('PaymentID', None) or self.new_id()
        pay = {'PaymentID': pid, 'Status': 'AUTHORISED', 'Date': '/Date(1772668800000+0000)/'}
        pay.update(vals)
        self.payments[pid] = pay
        return pay

    # ----------------------------------------------------------- transport
    def token_post(self, url, data=None, **kw):
        self.token_calls.append(dict(data or {}))
        if data.get('grant_type') == 'refresh_token' and data.get('refresh_token') == 'revoked':
            return FakeResponse(400, {'error': 'invalid_grant'})
        if url == xc.REVOKE_URL:
            return FakeResponse(200, {})
        self.refresh_counter += 1
        self.access_token = 'access-%s' % self.refresh_counter
        return FakeResponse(200, {'access_token': self.access_token, 'expires_in': 1800,
                                  'refresh_token': 'refresh-%s' % self.refresh_counter,
                                  'token_type': 'Bearer'})

    def request(self, method, url, params=None, json=None, headers=None, timeout=None):
        params = dict(params or {})
        self.calls.append({'method': method, 'url': url, 'params': params, 'json': json,
                           'headers': dict(headers or {})})
        if self.fail_next:
            status, hdrs = self.fail_next.pop(0)
            return FakeResponse(status, {'Message': 'fail %s' % status}, hdrs)
        if headers.get('Authorization') != 'Bearer %s' % self.access_token:
            return FakeResponse(401, {'Title': 'Unauthorized', 'Detail': 'TokenExpired'})
        if url == xc.CONNECTIONS_URL:
            return FakeResponse(200, self.tenants)
        if headers.get('xero-tenant-id') not in [t['tenantId'] for t in self.tenants]:
            return FakeResponse(403, {'Title': 'Forbidden', 'Detail': 'AuthenticationUnsuccessful'})
        path = url.replace(xc.API_BASE_URL, '')
        parts = path.split('/')
        handler = getattr(self, 'h_%s_%s' % (method.lower(), parts[0].lower()), None)
        if not handler:
            return FakeResponse(404, {'Message': 'Not found %s %s' % (method, path)})
        return handler(parts[1] if len(parts) > 1 else None, params, json)

    # ------------------------------------------------------------ handlers
    def h_get_organisation(self, _id, params, body):
        return FakeResponse(200, {'Organisations': [self.organisation]})

    def h_get_accounts(self, _id, params, body):
        return FakeResponse(200, {'Accounts': self.accounts})

    def h_get_taxrates(self, _id, params, body):
        return FakeResponse(200, {'TaxRates': self.tax_rates})

    def _page(self, records, params):
        records = list(records)
        if 'page' in params:
            size = int(params.get('pageSize', 100))
            start = (int(params['page']) - 1) * size
            records = records[start:start + size]
        return records

    def _where_types(self, params):
        return re.findall(r'Type=="(\w+)"', params.get('where') or '')

    def h_get_contacts(self, cid, params, body):
        if cid:
            c = self.contacts.get(cid)
            return FakeResponse(200, {'Contacts': [c]}) if c else FakeResponse(404, {'Message': 'Contact not found'})
        recs = list(self.contacts.values())
        name = re.search(r'Name=="(.*)"', params.get('where') or '')
        if name:
            recs = [c for c in recs if c['Name'] == name.group(1).replace('\\"', '"')]
        return FakeResponse(200, {'Contacts': self._page(recs, params)})

    def h_post_contacts(self, _id, params, body):
        out = []
        for c in body['Contacts']:
            c = dict(c)
            dup = next((x for x in self.contacts.values() if x['Name'] == c['Name']
                        and x['ContactID'] != c.get('ContactID')), None)
            if dup:
                c.update({'HasValidationErrors': True, 'StatusAttributeString': 'ERROR', 'ValidationErrors': [
                    {'Message': 'The contact name %s is already assigned to another contact. '
                                'The contact name must be unique across all active contacts.' % c['Name']}]})
                out.append(c)
                continue
            cid = c.get('ContactID') or self.new_id()
            stored = self.contacts.get(cid, {})
            stored.update(c, ContactID=cid, ContactStatus='ACTIVE')
            self.contacts[cid] = stored
            out.append(dict(stored, StatusAttributeString='OK'))
        return FakeResponse(200, {'Contacts': out})

    def h_get_items(self, iid, params, body):
        if iid:
            item = self.items.get(iid) or next((i for i in self.items.values() if i.get('Code') == iid), None)
            return FakeResponse(200, {'Items': [item]}) if item else FakeResponse(404, {'Message': 'Item not found'})
        return FakeResponse(200, {'Items': list(self.items.values())})

    def h_post_items(self, _id, params, body):
        out = []
        for item in body['Items']:
            item = dict(item)
            if len(item.get('Name', '')) > 50:
                item.update({'StatusAttributeString': 'ERROR', 'ValidationErrors': [{'Message': 'Name too long'}]})
                out.append(item)
                continue
            iid = item.get('ItemID') or next((i['ItemID'] for i in self.items.values()
                                              if i.get('Code') == item['Code']), None) or self.new_id()
            stored = self.items.get(iid, {})
            stored.update(item, ItemID=iid)
            self.items[iid] = stored
            out.append(dict(stored, StatusAttributeString='OK'))
        return FakeResponse(200, {'Items': out})

    def _get_docs(self, store, key, did, params):
        if did:
            doc = store.get(did)
            return FakeResponse(200, {key: [doc]}) if doc else FakeResponse(404, {'Message': 'Not found'})
        types = self._where_types(params)
        docs = [d for d in store.values() if not types or d['Type'] in types]
        statuses = params.get('Statuses')
        if statuses:
            docs = [d for d in docs if d['Status'] in statuses.split(',')]
        return FakeResponse(200, {key: self._page(docs, params)})

    def h_get_invoices(self, did, params, body):
        return self._get_docs(self.invoices, 'Invoices', did, params)

    def h_get_creditnotes(self, did, params, body):
        return self._get_docs(self.credit_notes, 'CreditNotes', did, params)

    def _post_docs(self, store, key, id_key, body):
        if len({d['Type'] for d in body[key]}) > 1:
            return FakeResponse(400, {'Message': 'A validation exception occurred',
                                      'Elements': [{'ValidationErrors': [
                                          {'Message': 'Mixed ACCREC and ACCPAY payloads are not supported'}]}]})
        out = []
        for doc in body[key]:
            doc = json.loads(json.dumps(doc))
            if not self.contacts.get(doc['Contact']['ContactID']):
                doc.update({'HasValidationErrors': True, 'ValidationErrors': [{'Message': 'Contact not found'}]})
                out.append(doc)
                continue
            bad_tax = [li.get('TaxType') for li in doc['LineItems']
                       if li.get('TaxType') and li['TaxType'] not in [t['TaxType'] for t in self.tax_rates]]
            if bad_tax:
                doc.update({'HasValidationErrors': True, 'ValidationErrors': [
                    {'Message': 'The TaxType code %s does not exist or cannot be used.' % bad_tax[0]}]})
                out.append(doc)
                continue
            did = doc.get(id_key) or self.new_id()
            doc[id_key] = did
            self._totals(doc)
            store[did] = doc
            out.append(dict(doc, StatusAttributeString='OK'))
        return FakeResponse(200, {key: out})

    def h_post_invoices(self, _id, params, body):
        return self._post_docs(self.invoices, 'Invoices', 'InvoiceID', body)

    def h_post_creditnotes(self, _id, params, body):
        return self._post_docs(self.credit_notes, 'CreditNotes', 'CreditNoteID', body)

    def h_get_payments(self, pid, params, body):
        return FakeResponse(200, {'Payments': self._page(self.payments.values(), params)})

    def h_put_payments(self, _id, params, body):
        out = []
        for pay in body['Payments']:
            pay = dict(pay)
            inv = self.invoices.get((pay.get('Invoice') or {}).get('InvoiceID')) \
                or self.credit_notes.get((pay.get('CreditNote') or {}).get('CreditNoteID'))
            if not inv:
                pay.update({'StatusAttributeString': 'ERROR', 'ValidationErrors': [{'Message': 'Invoice not found'}]})
                out.append(pay)
                continue
            if pay['Account']['Code'] not in [a['Code'] for a in self.accounts if a['Type'] == 'BANK']:
                pay.update({'StatusAttributeString': 'ERROR', 'ValidationErrors': [
                    {'Message': 'Account code %s is not a bank account' % pay['Account']['Code']}]})
                out.append(pay)
                continue
            pid = self.new_id()
            inv['AmountPaid'] = round(inv.get('AmountPaid', 0) + pay['Amount'], 2)
            inv['AmountDue'] = round(inv['Total'] - inv['AmountPaid'], 2)
            if inv['AmountDue'] <= 0:
                inv['Status'] = 'PAID'
            pay.update(PaymentID=pid, Status='AUTHORISED')
            if 'Invoice' in pay:
                pay['Invoice']['InvoiceNumber'] = inv.get('InvoiceNumber')
            self.payments[pid] = pay
            out.append(dict(pay, StatusAttributeString='OK'))
        return FakeResponse(200, {'Payments': out})


class FakeSession:
    def __init__(self, fake):
        self.fake = fake

    def request(self, *args, **kw):
        return self.fake.request(*args, **kw)

    def post(self, url, **kw):
        return self.fake.token_post(url, **kw)


@contextmanager
def fake_xero(fake):
    """Route every HTTP call of the connector to ``fake``."""
    with patch.object(xc.requests, 'Session', lambda: FakeSession(fake)), \
            patch.object(xc.requests, 'post', lambda url, **kw: fake.token_post(url, **kw)), \
            patch.object(xc.time, 'sleep', lambda s: None):
        yield fake
