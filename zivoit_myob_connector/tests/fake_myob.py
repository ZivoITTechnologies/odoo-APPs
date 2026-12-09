# -*- coding: utf-8 -*-
"""In-memory fake of the MYOB Business API used by the test-suite.

It patches ``requests.request`` and ``requests.post`` inside the client module
and implements just enough of MYOB's behaviour: collections with OData
``$filter`` (eq / gt, ``and``), ``$top`` paging with ``NextPageLink``, POST
returning ``Location`` and PUT checking ``RowVersion``.
"""
import json
import re
import uuid
from contextlib import contextmanager
from unittest.mock import patch
from urllib.parse import urlparse, parse_qs

CF = 'https://api.myob.com/accountright/11111111-2222-3333-4444-555555555555'
TOKEN_URL = 'https://secure.myob.com/oauth2/v1/authorize'


class FakeResponse:
    def __init__(self, status, body=None, headers=None):
        self.status_code = status
        self._body = body
        self.headers = headers or {}
        self.text = json.dumps(body) if body is not None else ''
        self.content = self.text.encode()

    def json(self):
        if self._body is None:
            raise ValueError('no body')
        return self._body


class FakeMyob:
    def __init__(self):
        self.store = {}
        self.requests = []
        self.token_requests = []
        self.fail_next = []          # list of (status, body) returned before real handling
        self.expired_tokens = set()
        self.access_token = 'access-1'
        self.refresh_count = 0
        self._row = 0

    # ---------------------------------------------------------------- data
    def add(self, path, record):
        record = dict(record)
        record.setdefault('UID', str(uuid.uuid4()))
        record['RowVersion'] = self._next_row()
        record.setdefault('LastModified', '2026-12-01T10:00:00')
        self.store.setdefault(path, {})[record['UID']] = record
        return record

    def records(self, path):
        return list(self.store.get(path, {}).values())

    def _next_row(self):
        self._row += 1
        return str(1000 + self._row)

    # ------------------------------------------------------------ handlers
    def post(self, url, data=None, headers=None, timeout=None):
        self.token_requests.append(dict(data or {}))
        if data.get('grant_type') == 'authorization_code':
            if data.get('code') != 'good-code':
                return FakeResponse(400, {'error': 'invalid_grant'})
        elif data.get('grant_type') == 'refresh_token':
            self.refresh_count += 1
            self.access_token = 'access-%s' % (self.refresh_count + 1)
        return FakeResponse(200, {
            'access_token': self.access_token, 'refresh_token': 'refresh-%s' % self.refresh_count,
            'expires_in': '1200', 'token_type': 'bearer',
            'user': {'uid': 'u1', 'username': 'owner@example.com'}})

    def request(self, method, url, params=None, data=None, headers=None, timeout=None):
        payload = json.loads(data) if data else None
        self.requests.append({'method': method, 'url': url, 'params': params, 'payload': payload,
                              'headers': headers})
        token = (headers or {}).get('Authorization', '').replace('Bearer ', '')
        if token in self.expired_tokens:
            return FakeResponse(401, {'Errors': [{'Name': 'OAuthTokenIsInvalid'}]})
        if self.fail_next:
            status, body = self.fail_next.pop(0)
            return FakeResponse(status, body)
        parsed = urlparse(url)
        query = {k: v[0] for k, v in parse_qs(parsed.query).items()}
        query.update(params or {})
        base = '%s://%s%s' % (parsed.scheme, parsed.netloc, parsed.path)
        if base.rstrip('/') == 'https://api.myob.com/accountright':
            return FakeResponse(200, [{'Id': CF.rsplit('/', 1)[-1], 'Name': 'Demo Pty Ltd', 'Uri': CF,
                                       'Country': 'AU', 'ProductVersion': '2026.4'}])
        if base.rstrip('/') == CF:
            return FakeResponse(200, {'Id': CF.rsplit('/', 1)[-1], 'Name': 'Demo Pty Ltd', 'Country': 'AU'})
        path = base[len(CF) + 1:]
        if method == 'GET':
            return self._get(path, query)
        if method == 'POST':
            return self._post(path, payload)
        if method == 'PUT':
            return self._put(path, payload)
        return FakeResponse(405, {})

    def _split(self, path):
        parts = path.split('/')
        if re.match(r'^[0-9a-f-]{36}$', parts[-1]):
            return '/'.join(parts[:-1]), parts[-1]
        return path, None

    def _collection(self, path):
        if path in ('Sale/Invoice', 'Purchase/Bill'):
            items = []
            for layout in ('Item', 'Service'):
                items += self.records('%s/%s' % (path, layout))
            return items
        return self.records(path)

    def _get(self, path, query):
        path, uid = self._split(path)
        if uid:
            for rec in self._collection(path):
                if rec['UID'] == uid:
                    return FakeResponse(200, rec)
            return FakeResponse(404, {'Errors': [{'Message': 'Not found'}]})
        items = [r for r in self._collection(path) if self._match(r, query.get('$filter'))]
        top = int(query.get('$top') or 400)
        skip = int(query.get('$skip') or 0)
        page = items[skip:skip + top]
        nxt = None
        if skip + top < len(items):
            nxt = '%s/%s?$top=%s&$skip=%s' % (CF, path, top, skip + top)
            if query.get('$filter'):
                nxt += '&$filter=%s' % query['$filter']
        return FakeResponse(200, {'Items': page, 'NextPageLink': nxt, 'Count': len(items)})

    @staticmethod
    def _value(rec, field):
        for part in field.split('/'):
            rec = (rec or {}).get(part) if isinstance(rec, dict) else None
        return rec

    def _match(self, rec, expr):
        if not expr:
            return True
        for clause in re.split(r'\s+and\s+', expr):
            m = re.match(r"(\S+) (eq|gt) (?:datetime|guid)?'(.*)'$", clause.strip())
            if not m:
                raise AssertionError('Unsupported filter %s' % clause)
            field, op, value = m.groups()
            value = value.replace("''", "'")
            current = self._value(rec, field)
            if op == 'eq' and str(current) != value:
                return False
            if op == 'gt' and not (current and str(current) > value):
                return False
        return True

    def _post(self, path, payload):
        errors = self._validate(path, payload)
        if errors:
            return FakeResponse(400, {'Errors': [{'Name': 'ValidationError', 'Message': e} for e in errors]})
        rec = dict(payload)
        if path.startswith('Sale/Invoice') and not rec.get('Number'):
            rec['Number'] = '%08d' % (len(self.records(path)) + 1)
        if path.startswith('Contact') and not rec.get('DisplayID'):
            rec['DisplayID'] = '*None'
        rec = self.add(path, rec)
        return FakeResponse(201, None, {'Location': '%s/%s/%s' % (CF, path, rec['UID'])})

    def _put(self, path, payload):
        path, uid = self._split(path)
        current = self.store.get(path, {}).get(uid)
        if not current:
            return FakeResponse(404, {'Errors': [{'Message': 'Not found'}]})
        if payload.get('RowVersion') != current['RowVersion']:
            return FakeResponse(409, {'Errors': [{'Name': 'Conflict', 'Message': 'RowVersion mismatch'}]})
        updated = dict(payload, UID=uid, RowVersion=self._next_row(), LastModified='2026-12-02T10:00:00')
        self.store[path][uid] = updated
        return FakeResponse(200, None)

    @staticmethod
    def _validate(path, payload):
        errors = []
        if path.startswith('Contact/'):
            if not (payload.get('CompanyName') or payload.get('LastName')):
                errors.append('Name is required')
            details = payload.get('SellingDetails') if path.endswith('Customer') else payload.get('BuyingDetails')
            if not details or not (details.get('TaxCode') or {}).get('UID'):
                errors.append('TaxCode is required')
        if path == 'Inventory/Item':
            if not payload.get('Number'):
                errors.append('Number is required')
            if payload.get('IsSold') and not payload.get('IncomeAccount'):
                errors.append('IncomeAccount is required for sold items')
        if path.startswith('Sale/Invoice') or path.startswith('Purchase/Bill'):
            key = 'Customer' if path.startswith('Sale') else 'Supplier'
            if not (payload.get(key) or {}).get('UID'):
                errors.append('%s is required' % key)
            if not payload.get('Lines'):
                errors.append('Lines are required')
        return errors

    @contextmanager
    def patched(self):
        target = 'odoo.addons.zivoit_myob_connector.services.myob_client.requests'
        with patch(target + '.request', side_effect=self.request), \
                patch(target + '.post', side_effect=self.post):
            yield self
