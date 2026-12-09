# -*- coding: utf-8 -*-
import logging

from werkzeug.utils import redirect

from odoo import http
from odoo.http import request

from ..services.myob_client import MyobApiError

_logger = logging.getLogger(__name__)


class MyobOAuthController(http.Controller):

    @http.route('/myob/oauth/callback', type='http', auth='user', methods=['GET'])
    def myob_oauth_callback(self, code=None, state=None, businessId=None, error=None, **kwargs):
        backend_id = (state or '').split('-', 1)[0]
        if not backend_id.isdigit():
            return request.not_found()
        backend = request.env['myob.backend'].browse(int(backend_id)).exists()
        if not backend or not request.env.user.has_group('zivoit_myob_connector.group_myob_manager'):
            return request.not_found()
        target = '/odoo/action-zivoit_myob_connector.action_myob_backend/%s' % backend.id
        if error or not code:
            backend.sudo().write({'state': 'error', 'last_error': error or 'Authorisation cancelled.'})
            return redirect(target)
        try:
            backend._oauth_callback(code, state, business_id=businessId)
        except (MyobApiError, Exception) as exc:  # show the reason on the form
            _logger.warning('MYOB OAuth callback failed: %s', exc)
            request.env.cr.rollback()
            backend.sudo().write({'state': 'error', 'last_error': str(exc)})
        return redirect(target)
