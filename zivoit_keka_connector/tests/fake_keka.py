# -*- coding: utf-8 -*-
"""In-memory fake of the Keka API used by the automated tests.

It mimics the Keka envelope (``succeeded``/``data``/paging), the OAuth token
endpoint, 90-day range validation, 401 on expired tokens and 429 throttling.
"""
import json
import uuid
from datetime import date, timedelta
from urllib.parse import parse_qs, urlparse

DEP_ENG = 'd0000000-0000-0000-0000-000000000001'
DEP_SALES = 'd0000000-0000-0000-0000-000000000002'
DEP_QA = 'd0000000-0000-0000-0000-000000000003'
LOC_HYD = 'l0000000-0000-0000-0000-000000000001'
LOC_BLR = 'l0000000-0000-0000-0000-000000000002'
JOB_CTO = 'j0000000-0000-0000-0000-000000000001'
JOB_DEV = 'j0000000-0000-0000-0000-000000000002'
JOB_QA = 'j0000000-0000-0000-0000-000000000003'
JOB_SALES = 'j0000000-0000-0000-0000-000000000004'
LT_CASUAL = 'lt000000-0000-0000-0000-000000000001'
LT_SICK = 'lt000000-0000-0000-0000-000000000002'
LT_EARNED = 'lt000000-0000-0000-0000-000000000003'
EMP = ['e0000000-0000-0000-0000-%012d' % i for i in range(1, 9)]


class FakeResponse:
    def __init__(self, status_code, payload=None, headers=None):
        self.status_code = status_code
        self._payload = payload
        self.headers = headers or {}
        self.reason = {200: 'OK', 201: 'Created', 400: 'Bad Request', 401: 'Unauthorized',
                       404: 'Not Found', 429: 'Too Many Requests'}.get(status_code, '')
        self.content = b'' if payload is None else json.dumps(payload).encode()
        self.text = self.content.decode()
        self.ok = status_code < 400

    def json(self):
        if self._payload is None:
            raise ValueError('no json')
        return self._payload


def _employee(idx, number, first, last, email, dep, loc, job, job_title, manager=None,
              gender=1, status=0, exit_date=None, attendance='%s'):
    return {
        'id': EMP[idx], 'employeeNumber': number, 'attendanceNumber': attendance % number[-3:],
        'displayName': '%s %s' % (first, last), 'firstName': first, 'lastName': last,
        'middleName': None, 'email': email, 'personalEmail': '%s.personal@example.com' % first.lower(),
        'workPhone': '+91 40 4000 %04d' % (idx + 1), 'mobilePhone': '+91 98000 %05d' % (idx + 1),
        'homePhone': None, 'gender': gender, 'dateOfBirth': '1990-0%d-1%dT00:00:00Z' % (idx % 9 + 1, idx % 9),
        'joiningDate': '2021-0%d-01T00:00:00Z' % (idx % 9 + 1), 'employmentStatus': status,
        'exitDate': exit_date, 'jobTitle': {'identifier': job, 'title': job_title},
        'groups': [{'id': dep, 'title': 'dep', 'groupType': 2}, {'id': loc, 'title': 'loc', 'groupType': 3}],
        'reportsTo': {'id': manager, 'firstName': 'M', 'lastName': 'X', 'email': 'm@x'} if manager else None,
        'dottedLineManager': None,
        'currentAddress': {'addressLine1': '%d Hitech City Road' % (idx + 10), 'addressLine2': 'Madhapur',
                           'city': 'Hyderabad', 'state': 'Telangana', 'zip': '500081', 'countryCode': 'IN'},
        'image': {'thumbs': {}}, 'customFields': [],
    }


class FakeKeka:
    def __init__(self, today=None, page_size_cap=200):
        self.today = today or date.today()
        self.page_size_cap = page_size_cap
        self.valid_tokens = set()
        self.calls = []
        self.throttle_next = 0
        self.expire_next = False
        self.fail_token = False
        self.created_employees = []
        self.created_leaves = []
        self.updated_personal = []
        self.updated_job = []
        self.punches = []
        self.departments = [
            {'id': DEP_ENG, 'name': 'Engineering', 'description': 'Product engineering',
             'parentDepartmentId': None, 'departmentHeads': [{'id': EMP[0]}], 'isArchived': False},
            {'id': DEP_QA, 'name': 'Quality Assurance', 'parentDepartmentId': DEP_ENG,
             'departmentHeads': [{'id': EMP[4]}], 'isArchived': False},
            {'id': DEP_SALES, 'name': 'Sales', 'parentDepartmentId': None,
             'departmentHeads': [{'id': EMP[5]}], 'isArchived': False},
        ]
        self.locations = [
            {'id': LOC_HYD, 'name': 'Hyderabad HQ', 'address': {
                'addressLine1': 'Plot 12, Cherlapally', 'city': 'Hyderabad', 'state': 'Telangana',
                'zip': '500051', 'countryCode': 'IN'}},
            {'id': LOC_BLR, 'name': 'Bengaluru Office', 'address': {
                'addressLine1': 'MG Road', 'city': 'Bengaluru', 'state': 'Karnataka',
                'zip': '560001', 'countryCode': 'IN'}},
        ]
        self.job_titles = [
            {'identifier': JOB_CTO, 'title': 'Chief Technology Officer'},
            {'identifier': JOB_DEV, 'title': 'Senior Odoo Developer'},
            {'identifier': JOB_QA, 'title': 'QA Engineer'},
            {'identifier': JOB_SALES, 'title': 'Sales Manager'},
        ]
        self.employees = [
            _employee(0, 'ZIT001', 'Ragesh', 'Nair', 'ragesh@zivo-demo.com', DEP_ENG, LOC_HYD, JOB_CTO,
                      'Chief Technology Officer'),
            _employee(1, 'ZIT002', 'Nimish', 'Rao', 'nimish@zivo-demo.com', DEP_ENG, LOC_HYD, JOB_DEV,
                      'Senior Odoo Developer', manager=EMP[0]),
            _employee(2, 'ZIT003', 'Vinoth', 'Kumar', 'vinoth@zivo-demo.com', DEP_ENG, LOC_BLR, JOB_DEV,
                      'Senior Odoo Developer', manager=EMP[0]),
            _employee(3, 'ZIT004', 'Megha', 'Sharma', 'megha@zivo-demo.com', DEP_ENG, LOC_HYD, JOB_DEV,
                      'Senior Odoo Developer', manager=EMP[0], gender=2),
            _employee(4, 'ZIT005', 'Aayushi', 'Verma', 'aayushi@zivo-demo.com', DEP_QA, LOC_HYD, JOB_QA,
                      'QA Engineer', manager=EMP[0], gender=2),
            _employee(5, 'ZIT006', 'Ravi', 'Teja', 'ravi@zivo-demo.com', DEP_SALES, LOC_BLR, JOB_SALES,
                      'Sales Manager'),
            _employee(6, 'ZIT007', 'Priya', 'Iyer', 'priya@zivo-demo.com', DEP_SALES, LOC_BLR, JOB_SALES,
                      'Sales Manager', manager=EMP[5], gender=2),
            _employee(7, 'ZIT008', 'Arjun', 'Mehta', 'arjun@zivo-demo.com', DEP_SALES, LOC_HYD, JOB_SALES,
                      'Sales Manager', manager=EMP[5], status=1,
                      exit_date=(self.today - timedelta(days=20)).isoformat() + 'T00:00:00Z'),
        ]
        self.leave_types = [
            {'identifier': LT_CASUAL, 'name': 'Casual Leave', 'description': '', 'isPaid': True},
            {'identifier': LT_SICK, 'name': 'Sick Leave', 'description': '', 'isPaid': True},
            {'identifier': LT_EARNED, 'name': 'Earned Leave', 'description': '', 'isPaid': True},
        ]
        self.leave_requests = self._build_leaves()
        self.attendance = self._build_attendance()

    # ------------------------------------------------------------------
    def _weekday(self, offset):
        day = self.today + timedelta(days=offset)
        while day.weekday() >= 5:
            day += timedelta(days=1)
        return day

    def _build_leaves(self):
        def leave(i, emp, number, lt, lt_name, start, end, status, fs=0, ts=1, note='Personal work'):
            return {'id': 'lr000000-0000-0000-0000-%012d' % i, 'employeeIdentifier': EMP[emp],
                    'employeeNumber': number, 'fromDate': start.isoformat() + 'T00:00:00Z',
                    'toDate': end.isoformat() + 'T00:00:00Z', 'fromSession': fs, 'toSession': ts,
                    'status': status, 'note': note, 'requestedOn': start.isoformat(),
                    'selection': [{'leaveTypeIdentifier': lt, 'leaveTypeName': lt_name, 'count': 1}]}
        d1 = self._weekday(10)
        d2 = self._weekday(20)
        d3 = self._weekday(30)
        d4 = self._weekday(-12)
        d5 = self._weekday(40)
        return [
            leave(1, 1, 'ZIT002', LT_CASUAL, 'Casual Leave', d1, d1, 1, note='Family function'),
            leave(2, 3, 'ZIT004', LT_SICK, 'Sick Leave', d2, d2, 0, 0, 0, note='Doctor visit (first half)'),
            leave(3, 4, 'ZIT005', LT_EARNED, 'Earned Leave', d3, self._weekday(32), 0, note='Vacation'),
            leave(4, 6, 'ZIT007', LT_CASUAL, 'Casual Leave', d4, d4, 2, note='Rejected request'),
            leave(5, 2, 'ZIT003', LT_EARNED, 'Earned Leave', d5, d5, 4, note='Wedding'),
        ]

    def _build_attendance(self):
        records = []
        idx = 0
        for back in range(1, 15):
            day = self.today - timedelta(days=back)
            if day.weekday() >= 5:
                continue
            for e, emp in enumerate(self.employees[:7]):
                idx += 1
                start_min = 9 * 60 + (e * 7 + back * 3) % 45
                end_min = start_min + 8 * 60 + 30 + (e * 11) % 40
                missing_out = (e == 6 and back == 2)
                records.append({
                    'id': 'at000000-0000-0000-0000-%012d' % idx,
                    'employeeIdentifier': emp['id'], 'employeeNumber': emp['employeeNumber'],
                    'attendanceDate': day.isoformat() + 'T00:00:00', 'dayType': 0,
                    'shiftStartTime': '09:00', 'shiftEndTime': '18:00',
                    'firstInOfTheDay': {'timestamp': '%sT%02d:%02d:00' % (day, start_min // 60, start_min % 60),
                                        'punchStatus': 0},
                    'lastOutOfTheDay': None if missing_out else {
                        'timestamp': '%sT%02d:%02d:00' % (day, end_min // 60, end_min % 60), 'punchStatus': 1},
                    'totalGrossHours': round((end_min - start_min) / 60.0, 2),
                    'totalEffectiveHours': round((end_min - start_min - 45) / 60.0, 2),
                })
        return records

    # ------------------------------------------------------------------
    def _page(self, records, params):
        size = min(int(params.get('pageSize', 100)), self.page_size_cap)
        number = int(params.get('pageNumber', 1))
        total_pages = max(1, -(-len(records) // size))
        chunk = records[(number - 1) * size: number * size]
        return {
            'succeeded': True, 'message': '', 'errors': [], 'data': chunk,
            'pageNumber': number, 'pageSize': size, 'totalPages': total_pages,
            'totalRecords': len(records),
            'firstPage': 'page=1', 'lastPage': 'page=%s' % total_pages,
            'nextPage': 'page=%s' % (number + 1) if number < total_pages else None,
            'previousPage': 'page=%s' % (number - 1) if number > 1 else None,
        }

    def _range(self, params, records, key):
        start = date.fromisoformat(params['from']) if params.get('from') else self.today - timedelta(days=30)
        end = date.fromisoformat(params['to']) if params.get('to') else self.today
        if end < start or (end - start).days > 90:
            return None
        out = [r for r in records if start <= date.fromisoformat(r[key][:10]) <= end
               or (key == 'fromDate' and date.fromisoformat(r['fromDate'][:10]) <= end
                   and date.fromisoformat(r['toDate'][:10]) >= start)]
        if params.get('employeeIds'):
            ids = params['employeeIds'].split(',')
            out = [r for r in out if r['employeeIdentifier'] in ids]
        return out

    def handle(self, method, url, params=None, data=None, headers=None, form=None):
        parsed = urlparse(url)
        query = {k: v[0] for k, v in parse_qs(parsed.query).items()}
        query.update({k: str(v) for k, v in (params or {}).items()})
        path = parsed.path
        self.calls.append((method, path, dict(query)))
        if path.endswith('/connect/token'):
            if self.fail_token or not form or form.get('client_secret') != 'secret':
                return FakeResponse(400, {'error': 'invalid_client'})
            assert form.get('grant_type') == 'kekaapi' and form.get('scope') == 'kekaapi'
            assert form.get('api_key')
            token = 'tok-%s' % uuid.uuid4().hex[:8]
            self.valid_tokens.add(token)
            return FakeResponse(200, {'access_token': token, 'expires_in': 86400, 'token_type': 'Bearer'})
        if path.endswith('/v1/logs') and '/api/' not in path:
            if (headers or {}).get('X-API-Key') != 'ingest-key':
                return FakeResponse(401, {'message': 'Invalid X-API-Key'})
            body = json.loads(data)
            assert len(body) <= 1000
            self.punches.extend(body)
            return FakeResponse(200, {'succeeded': True, 'message': 'Logs accepted', 'data': len(body)})
        auth = (headers or {}).get('Authorization', '')
        if self.expire_next:
            self.expire_next = False
            self.valid_tokens.clear()
        if not auth.startswith('Bearer ') or auth[7:] not in self.valid_tokens:
            return FakeResponse(401, {'message': 'Unauthorized'})
        if self.throttle_next:
            self.throttle_next -= 1
            return FakeResponse(429, {'message': 'rateLimitExceeded'}, {'Retry-After': '1'})
        route = path.split('/api/v1/', 1)[-1]
        body = json.loads(data) if data else None
        if method == 'GET' and route == 'hris/employees':
            records = self.employees
            if query.get('employeeIds'):
                records = [r for r in records if r['id'] in query['employeeIds'].split(',')]
            return FakeResponse(200, self._page(records, query))
        if method == 'GET' and route.startswith('hris/employees/'):
            emp = next((e for e in self.employees if e['id'] == route.split('/')[2]), None)
            if not emp:
                return FakeResponse(404, {'succeeded': False, 'message': 'Employee not found'})
            return FakeResponse(200, {'succeeded': True, 'data': emp})
        if method == 'POST' and route == 'hris/employees':
            if not body.get('Email'):
                return FakeResponse(400, {'succeeded': False, 'message': 'Email is required',
                                          'errors': ['Email is required']})
            new_id = str(uuid.uuid4())
            self.created_employees.append(dict(body, id=new_id))
            return FakeResponse(200, {'succeeded': True, 'message': 'Employee created', 'data': new_id})
        if method == 'PUT' and route.endswith('/personaldetails'):
            self.updated_personal.append((route.split('/')[2], body))
            emp = next((e for e in self.employees if e['id'] == route.split('/')[2]), None)
            if emp:
                emp.update({k: v for k, v in body.items() if k in emp})
            return FakeResponse(200, {'succeeded': True, 'data': route.split('/')[2]})
        if method == 'PUT' and route.endswith('/jobdetails'):
            self.updated_job.append((route.split('/')[2], body))
            return FakeResponse(200, {'succeeded': True, 'data': route.split('/')[2]})
        if method == 'GET' and route == 'hris/departments':
            return FakeResponse(200, self._page(self.departments, query))
        if method == 'GET' and route == 'hris/locations':
            return FakeResponse(200, self._page(self.locations, query))
        if method == 'GET' and route == 'hris/jobtitles':
            return FakeResponse(200, self._page(self.job_titles, query))
        if method == 'GET' and route == 'time/leavetypes':
            return FakeResponse(200, self._page(self.leave_types, query))
        if method == 'GET' and route == 'time/leaverequests':
            records = self._range(query, self.leave_requests, 'fromDate')
            if records is None:
                return FakeResponse(400, {'succeeded': False, 'message': 'Date range cannot exceed 90 days'})
            return FakeResponse(200, self._page(records, query))
        if method == 'POST' and route == 'time/leaverequests':
            new_id = str(uuid.uuid4())
            self.created_leaves.append(dict(body, id=new_id))
            return FakeResponse(200, {'succeeded': True, 'message': 'Leave request created', 'data': new_id})
        if method == 'GET' and route == 'time/leavebalance':
            data = []
            for emp in self.employees[:7]:
                data.append({'employeeIdentifier': emp['id'], 'employeeNumber': emp['employeeNumber'],
                             'leaveBalance': [
                                 {'leaveTypeIdentifier': LT_CASUAL, 'leaveTypeName': 'Casual Leave',
                                  'annualQuota': 12, 'accruedAmount': 11, 'consumedAmount': 3,
                                  'availableBalance': 8},
                                 {'leaveTypeIdentifier': LT_SICK, 'leaveTypeName': 'Sick Leave',
                                  'annualQuota': 6, 'accruedAmount': 5.5, 'consumedAmount': 1,
                                  'availableBalance': 4.5},
                                 {'leaveTypeIdentifier': LT_EARNED, 'leaveTypeName': 'Earned Leave',
                                  'annualQuota': 15, 'accruedAmount': 13.75, 'consumedAmount': 2,
                                  'availableBalance': 11.75}]})
            return FakeResponse(200, self._page(data, query))
        if method == 'GET' and route == 'time/attendance':
            records = self._range(query, self.attendance, 'attendanceDate')
            if records is None:
                return FakeResponse(400, {'succeeded': False, 'message': 'Date range cannot exceed 90 days'})
            return FakeResponse(200, self._page(records, query))
        return FakeResponse(404, {'succeeded': False, 'message': 'Not found: %s %s' % (method, route)})


class FakeSession:
    """Drop-in replacement for ``requests.Session`` routed to :class:`FakeKeka`."""

    def __init__(self, server):
        self.server = server

    def post(self, url, data=None, timeout=None, headers=None):
        return self.server.handle('POST', url, form=data, headers=headers)

    def request(self, method, url, params=None, data=None, headers=None, timeout=None):
        return self.server.handle(method, url, params=params, data=data, headers=headers)
