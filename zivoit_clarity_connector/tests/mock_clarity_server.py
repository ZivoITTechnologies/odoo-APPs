# -*- coding: utf-8 -*-
"""In-memory mock of the Broadcom Clarity REST API v1 (/ppm/rest/v1).

It reproduces the response envelope (``_results``, ``_totalCount``, ``_pageSize``, ``_internalId``),
API-key / Basic authentication, offset/limit paging, Clarity filter expressions and the
timesheet / time-entry TSV structure, so the connector can be tested end-to-end without a
Clarity licence. Run standalone with:  python3 mock_clarity_server.py 8099
"""
import base64
import copy
import json
import re
import sys
import threading
from datetime import date, datetime, timedelta

from werkzeug.serving import make_server
from werkzeug.wrappers import Request, Response

API_KEY = 'test-api-key'
CLIENT_ID = 'odoo_connector'
USERNAME, PASSWORD = 'admin', 'clarity'


def _now():
    return datetime.utcnow().replace(microsecond=0).isoformat()


class MockClarity:

    def __init__(self, seed=True):
        self.lock = threading.RLock()
        self.next_id = 5000000
        self.data = {'projects': {}, 'resources': {}, 'timePeriods': {}, 'timesheets': {}}
        self.tasks = {}        # project id -> {task id: task}
        self.assignments = {}  # task id -> {assignment id: assignment}
        self.entries = {}      # timesheet id -> {entry id: entry}
        self.calls = []
        self.fail_next = 0     # simulate transient 503s
        if seed:
            self.seed()

    # ----------------------------------------------------------- seed data
    def new_id(self):
        self.next_id += 1
        return self.next_id

    def add(self, coll, rec):
        rid = self.new_id()
        rec.update({'_internalId': rid, 'lastUpdatedDate': _now()})
        self.data[coll][rid] = rec
        return rec

    def seed(self):
        people = [('jsmith', 'John', 'Smith', 'john.smith@example.com'),
                  ('apatel', 'Anita', 'Patel', 'anita.patel@example.com'),
                  ('mgarcia', 'Maria', 'Garcia', 'maria.garcia@example.com'),
                  ('dchen', 'David', 'Chen', 'david.chen@example.com')]
        res = []
        for un, fn, ln, mail in people:
            res.append(self.add('resources', {
                'uniqueName': un, 'firstName': fn, 'lastName': ln, 'fullName': '%s, %s' % (ln, fn),
                'emailAddress': mail, 'isActive': True, 'employmentType': {'id': '300', 'displayValue': 'Employee'},
                'trackMode': {'id': '2', 'displayValue': 'Clarity'}, 'openForTimeEntry': True}))
        projects = [
            ('PR1001', 'Data Center Migration', '2026-01-05', '2026-09-30', 0, 'Approved', 'Execution', 0.45),
            ('PR1002', 'SAP S/4HANA Finance Rollout', '2026-02-02', '2026-12-18', 0, 'Approved', 'Planning', 0.2),
            ('PR1003', 'Customer Portal Redesign', '2026-03-02', '2026-08-28', 1, 'Approved', 'Execution', 0.6),
            ('PR1004', 'Cyber Security Hardening', '2026-04-01', '2026-11-30', 2, 'Unapproved', 'Initiation', 0.05),
        ]
        task_names = ['Requirements & Design', 'Build', 'Testing & UAT', 'Go-Live']
        for i, (code, name, s, f, mgr, status, stage, pct) in enumerate(projects):
            p = self.add('projects', {
                'code': code, 'name': name, 'description': '%s – managed in Broadcom Clarity.' % name,
                'isActive': True, 'scheduleStart': s + 'T08:00:00', 'scheduleFinish': f + 'T17:00:00',
                'manager': {'id': str(res[mgr]['_internalId']), 'displayValue': res[mgr]['fullName']},
                'status': {'id': '1' if status == 'Approved' else '0', 'displayValue': status},
                'stage': {'id': stage.lower(), 'displayValue': stage},
                'percentComplete': pct, 'goal': {'id': 'grow', 'displayValue': 'Grow'},
                'businessUnit': 'Corporate IT'})
            self.tasks[p['_internalId']] = {}
            phase = None
            for j, tn in enumerate(task_names):
                start = datetime.fromisoformat(s) + timedelta(days=30 * j)
                t = self._add_task(p['_internalId'], {
                    'code': '%s-T%02d' % (code, j + 1), 'name': tn,
                    'startDate': start.date().isoformat() + 'T08:00:00',
                    'finishDate': (start + timedelta(days=28)).date().isoformat() + 'T17:00:00',
                    'percentComplete': 1.0 if j == 0 and pct > 0.3 else 0.0,
                    'status': {'id': '1' if j == 0 and pct > 0.3 else '0',
                               'displayValue': 'Completed' if j == 0 and pct > 0.3 else 'Not Started'},
                    'isMilestone': tn == 'Go-Live', 'isOpenForTE': True,
                    'parentTask': None})
                if j == 0:
                    phase = t
                if j == 1:
                    sub = self._add_task(p['_internalId'], {
                        'code': '%s-T02a' % code, 'name': 'Build – Integration layer',
                        'startDate': t['startDate'], 'finishDate': t['finishDate'], 'percentComplete': 0.0,
                        'status': {'id': '0', 'displayValue': 'Not Started'}, 'isMilestone': False,
                        'isOpenForTE': True, 'parentTask': {'id': str(t['_internalId']), 'displayValue': t['name']}})
                    self._add_assignment(sub['_internalId'], res[(i + 1) % 4]['_internalId'])
                self._add_assignment(t['_internalId'], res[i % 4]['_internalId'])
            del phase
        # weekly time periods around "today"
        monday = date.today() - timedelta(days=date.today().weekday())
        for w in range(-4, 3):
            st = monday + timedelta(weeks=w)
            self.add('timePeriods', {'start': st.isoformat() + 'T00:00:00',
                                     'finish': (st + timedelta(days=6)).isoformat() + 'T00:00:00',
                                     'isOpen': True})
        # one approved Clarity timesheet (for the import direction)
        tp = sorted(self.data['timePeriods'].values(), key=lambda r: r['start'])[2]
        ts = self.add('timesheets', {'resourceId': res[0]['_internalId'], 'timePeriodId': tp['_internalId'],
                                     'timePeriodStart': tp['start'], 'timePeriodFinish': tp['finish'],
                                     'status': {'id': '3', 'displayValue': 'Approved'},
                                     'uniqueName': res[0]['uniqueName']})
        first_proj = min(self.tasks)
        first_task = min(self.tasks[first_proj])
        start = tp['start'][:10]
        days = [(date.fromisoformat(start) + timedelta(days=k)).isoformat() for k in range(3)]
        self.entries[ts['_internalId']] = {}
        self._add_entry(ts['_internalId'], first_task, {d: 8 * 3600.0 for d in days}, tp)

    def _add_task(self, pid, rec):
        tid = self.new_id()
        rec.update({'_internalId': tid, 'investmentId': pid, 'lastUpdatedDate': _now()})
        self.tasks[pid][tid] = rec
        return rec

    def _add_assignment(self, tid, rid):
        aid = self.new_id()
        self.assignments.setdefault(tid, {})[aid] = {'_internalId': aid, 'resourceId': rid, 'taskId': tid}

    def _add_entry(self, ts_id, task_id, day_values, tp):
        eid = self.new_id()
        segs = [{'start': d + 'T00:00:00', 'finish': d + 'T00:00:00', 'value': v} for d, v in sorted(day_values.items())]
        self.entries.setdefault(ts_id, {})[eid] = {
            '_internalId': eid, 'taskId': task_id,
            'actuals': {'_type': 'tsv', 'curveType': 'value', 'dataType': 'numeric', 'start': tp['start'],
                        'finish': tp['finish'], 'total': sum(day_values.values()),
                        'segmentList': {'segments': segs}}}
        return self.entries[ts_id][eid]

    # ------------------------------------------------------------- filters
    _clause = re.compile(r"\(\s*([A-Za-z_][\w.]*)\s*(>=|<=|!=|=|>|<)\s*('(?:[^']*)'|[^\s)]+)\s*\)")

    def _match(self, rec, flt):
        if not flt:
            return True
        for attr, op, raw in self._clause.findall(flt):
            val = raw[1:-1] if raw.startswith("'") else raw
            cur = rec.get(attr)
            if isinstance(cur, dict):
                cur = cur.get('id')
            if isinstance(cur, bool):
                cur = 'true' if cur else 'false'
            cur = '' if cur is None else str(cur)
            ok = {'=': cur == val, '!=': cur != val, '>': cur > val, '<': cur < val,
                  '>=': cur >= val, '<=': cur <= val}[op]
            if not ok:
                return False
        return True

    def _list(self, records, req):
        flt = req.args.get('filter')
        rows = [r for r in records if self._match(r, flt)]
        rows.sort(key=lambda r: r['_internalId'])
        offset = int(req.args.get('offset', 0))
        limit = min(int(req.args.get('limit', 25)), 500)
        fields = req.args.get('fields')
        page = rows[offset:offset + limit]
        if fields:
            keep = set(fields.split(',')) | {'_internalId'}
            page = [{k: v for k, v in r.items() if k in keep} for r in page]
        return {'_pageSize': limit, '_recordsReturned': len(page), '_totalCount': len(rows),
                '_results': copy.deepcopy(page)}

    # ---------------------------------------------------------------- WSGI
    def _authorized(self, req):
        auth = req.headers.get('Authorization', '')
        if auth == 'Bearer %s' % API_KEY and req.headers.get('x-api-ppm-client') == CLIENT_ID:
            return True
        if auth.startswith('Basic '):
            try:
                u, p = base64.b64decode(auth[6:]).decode().split(':', 1)
                return (u, p) == (USERNAME, PASSWORD)
            except Exception:
                return False
        return False

    @staticmethod
    def _json(obj, status=200):
        return Response(json.dumps(obj), status=status, mimetype='application/json')

    def _err(self, status, code, msg):
        return self._json({'errorCode': code, 'errorMessage': msg}, status)

    def __call__(self, environ, start_response):
        req = Request(environ)
        with self.lock:
            resp = self.dispatch(req)
        return resp(environ, start_response)

    def dispatch(self, req):
        self.calls.append((req.method, req.path))
        if self.fail_next:
            self.fail_next -= 1
            return self._err(503, 'SVC-503', 'Service temporarily unavailable')
        m = re.match(r'^/ppm/rest/v1/(.*?)/?$', req.path)
        if not m:
            return self._err(404, 'API-1000', 'Not found')
        if not self._authorized(req):
            return self._err(401, 'API-1029', 'Unauthorized. Use a valid API key and x-api-ppm-client header.')
        parts = [p for p in m.group(1).split('/') if p]
        body = req.get_json(silent=True) or {}
        try:
            return self.route(req, parts, body)
        except KeyError:
            return self._err(404, 'API-1005', 'Resource not found')

    def route(self, req, parts, body):
        meth = req.method
        top = parts[0] if parts else ''
        if top in ('projects', 'resources', 'timePeriods', 'timesheets') and len(parts) == 1:
            coll = self.data[top]
            if meth == 'GET':
                return self._json(self._list(list(coll.values()), req))
            if meth == 'POST':
                if top == 'projects':
                    if not body.get('code') or not body.get('name'):
                        return self._err(400, 'API-1018', 'code and name are required')
                    if any(p['code'] == body['code'] for p in coll.values()):
                        return self._err(400, 'API-1019', 'Duplicate project code %s' % body['code'])
                rec = self.add(top, dict(body))
                if top == 'projects':
                    self.tasks[rec['_internalId']] = {}
                if top == 'timesheets':
                    tp = self.data['timePeriods'][int(body['timePeriodId'])]
                    rec.update({'timePeriodStart': tp['start'], 'timePeriodFinish': tp['finish'],
                                'status': {'id': '0', 'displayValue': 'Open'}})
                    self.entries[rec['_internalId']] = {}
                return self._json(copy.deepcopy(rec), 200)
        if top in ('projects', 'resources', 'timePeriods', 'timesheets') and len(parts) == 2:
            rec = self.data[top][int(parts[1])]
            if meth == 'GET':
                return self._json(copy.deepcopy(rec))
            if meth in ('PATCH', 'PUT'):
                if top == 'timesheets' and 'status' in body:
                    rec['status'] = {'id': str(body['status']),
                                     'displayValue': {'0': 'Open', '1': 'Submitted', '3': 'Approved'}.get(str(body['status']), '?')}
                    body = {k: v for k, v in body.items() if k != 'status'}
                rec.update({k: v for k, v in body.items() if not k.startswith('_')})
                rec['lastUpdatedDate'] = _now()
                return self._json(copy.deepcopy(rec))
        if top == 'projects' and len(parts) >= 3 and parts[2] == 'tasks':
            pid = int(parts[1])
            tasks = self.tasks[pid]
            if len(parts) == 3:
                if meth == 'GET':
                    return self._json(self._list(list(tasks.values()), req))
                if meth == 'POST':
                    if not body.get('name'):
                        return self._err(400, 'API-1018', 'name is required')
                    return self._json(copy.deepcopy(self._add_task(pid, dict(body))))
            tid = int(parts[3])
            task = tasks[tid]
            if len(parts) == 4:
                if meth == 'GET':
                    return self._json(copy.deepcopy(task))
                if meth in ('PATCH', 'PUT'):
                    task.update({k: v for k, v in body.items() if not k.startswith('_')})
                    task['lastUpdatedDate'] = _now()
                    return self._json(copy.deepcopy(task))
            if len(parts) == 5 and parts[4] == 'assignments' and meth == 'GET':
                return self._json(self._list(list(self.assignments.get(tid, {}).values()), req))
        if top == 'timesheets' and len(parts) >= 3 and parts[2] == 'timeEntries':
            ts_id = int(parts[1])
            ts = self.data['timesheets'][ts_id]
            entries = self.entries.setdefault(ts_id, {})
            editable = str((ts.get('status') or {}).get('id', '0')) in ('0', '2')
            if len(parts) == 3:
                if meth == 'GET':
                    return self._json(self._list(list(entries.values()), req))
                if meth == 'POST':
                    if not editable:
                        return self._err(400, 'TSE-0010', 'Timesheet is not open for edit')
                    eid = self.new_id()
                    rec = dict(body, _internalId=eid)
                    entries[eid] = rec
                    return self._json(copy.deepcopy(rec))
            eid = int(parts[3])
            if meth in ('PATCH', 'PUT'):
                if not editable:
                    return self._err(400, 'TSE-0010', 'Timesheet is not open for edit')
                entries[eid].update(body)
                return self._json(copy.deepcopy(entries[eid]))
            if meth == 'GET':
                return self._json(copy.deepcopy(entries[eid]))
        return self._err(404, 'API-1000', 'Unsupported endpoint')


class MockClarityServer:
    """Runs MockClarity in a background thread on localhost."""

    def __init__(self, port=0, seed=True):
        self.app = MockClarity(seed=seed)
        self.server = make_server('127.0.0.1', port, self.app, threaded=True)
        self.port = self.server.server_port
        self.url = 'http://127.0.0.1:%s' % self.port
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def start(self):
        self.thread.start()
        return self

    def stop(self):
        self.server.shutdown()


if __name__ == '__main__':
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8099
    srv = MockClarityServer(port=port)
    print('Mock Clarity listening on %s/ppm/rest/v1 (key=%s, client=%s)' % (srv.url, API_KEY, CLIENT_ID))
    srv.server.serve_forever()
