# -*- coding: utf-8 -*-
# Part of Zivo IT Technologies. See LICENSE file for full copyright and licensing details.
"""Inbound trigger so Clarity (a process / GEL script / Clarity Agent) can push changes in real time.

POST /clarity/webhook/<instance_id>
Header  X-Clarity-Token: <token shown on the connection>
Body    {"object": "project", "id": "5001234"}   -> re-sync one project (and its tasks)
        {"object": "all"}                        -> run the full scheduled sync now
"""
import hmac
import json
import logging

from odoo import http
from odoo.http import request

from ..services.clarity_client import ClarityError

_logger = logging.getLogger(__name__)


class ClarityWebhook(http.Controller):

    @http.route('/clarity/webhook/<int:instance_id>', type='http', auth='public', methods=['POST'], csrf=False)
    def clarity_webhook(self, instance_id, **kw):
        inst = request.env['clarity.instance'].sudo().browse(instance_id).exists()
        token = request.httprequest.headers.get('X-Clarity-Token') or kw.get('token') or ''
        if not inst or not inst.active or not inst.webhook_token \
                or not hmac.compare_digest(token.encode(), inst.webhook_token.encode()):
            return self._reply({'ok': False, 'error': 'unauthorized'}, 401)
        try:
            body = json.loads(request.httprequest.get_data(as_text=True) or '{}')
        except ValueError:
            return self._reply({'ok': False, 'error': 'invalid JSON'}, 400)
        obj = body.get('object', 'project')
        try:
            if obj == 'project' and body.get('id'):
                project, stats = inst._sync_single_project(str(body['id']))
                inst.env['clarity.sync.log'].create({
                    'instance_id': inst.id, 'operation': 'webhook',
                    'state': 'warning' if stats.failed else 'success',
                    'created': stats.created, 'updated': stats.updated, 'failed': stats.failed,
                    'message': 'Project %s (%s)\n%s' % (project.clarity_code, body['id'], '\n'.join(stats.errors))})
                return self._reply({'ok': True, 'project_id': project.id, 'created': stats.created,
                                    'updated': stats.updated, 'failed': stats.failed})
            if obj == 'all':
                logs = inst._run_sync()
                return self._reply({'ok': True, 'steps': len(logs),
                                    'failed': sum(logs.mapped('failed'))})
        except ClarityError as e:
            _logger.warning('Clarity webhook failed: %s', e)
            return self._reply({'ok': False, 'error': str(e)}, 502)
        return self._reply({'ok': False, 'error': 'unsupported payload'}, 400)

    @staticmethod
    def _reply(data, status=200):
        return request.make_json_response(data, status=status)
