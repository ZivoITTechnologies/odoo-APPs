# -*- coding: utf-8 -*-
import json
import logging
import time
from datetime import timedelta

import requests

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError
from odoo.tools.misc import format_amount

from . import vertex_simulator

_logger = logging.getLogger(__name__)

DEPLOYMENT_DEFAULTS = {
    'cloud_verx': {
        'auth_url': 'https://auth.vertexcloud.com/oauth/token',
        'base_url': 'https://calcconnect.vertexsmb.com/vertex-ws',
    },
    'cloud_legacy': {
        'auth_url': 'https://auth.vertexsmb.com/identity/connect/token',
        'base_url': 'https://calcconnect.vertexsmb.com/vertex-ws',
    },
    'ondemand': {
        'auth_url': 'https://<customer>.ondemand.vertexinc.com/oseries-auth/oauth/token',
        'base_url': 'https://<customer>.ondemand.vertexinc.com/vertex-ws',
    },
    'onprem': {
        'auth_url': 'https://<server:port>/oseries-auth/oauth/token',
        'base_url': 'https://<server:port>/vertex-ws',
    },
}


class VertexApiError(UserError):
    """Raised when the Vertex API answers with an error or cannot be reached."""


class VertexConfig(models.Model):
    _name = 'vertex.config'
    _description = 'Vertex O Series Connection'
    _inherit = ['mail.thread']
    _order = 'sequence, id'

    name = fields.Char(required=True, default='Vertex O Series', tracking=True)
    sequence = fields.Integer(default=10)
    active = fields.Boolean(default=True, tracking=True)
    company_id = fields.Many2one(
        'res.company', required=True, default=lambda self: self.env.company, tracking=True)
    state = fields.Selection([
        ('draft', 'Not Connected'),
        ('connected', 'Connected'),
        ('error', 'Error'),
    ], default='draft', readonly=True, copy=False, tracking=True)

    # ---- Connection -------------------------------------------------------
    use_simulator = fields.Boolean(
        'Simulation Mode', default=True, tracking=True,
        help="Answer every request with the built-in offline simulator instead of "
             "calling Vertex. Use it to configure and test the full flow before your "
             "Vertex credentials are ready. Simulated rates are illustrative only.")
    deployment = fields.Selection([
        ('cloud_verx', 'O Series Cloud (VERX IDP)'),
        ('cloud_legacy', 'O Series Cloud (Legacy IDP)'),
        ('ondemand', 'O Series On-Demand'),
        ('onprem', 'O Series On-Premise'),
    ], default='cloud_verx', required=True, tracking=True)
    auth_url = fields.Char('Authorization URL', tracking=True)
    base_url = fields.Char(
        'Calculation Base URL', tracking=True,
        help="Base URL ending with /vertex-ws. Endpoints such as /v2/supplies are appended.")
    client_id = fields.Char('Client ID', groups='account.group_account_manager', copy=False)
    client_secret = fields.Char('Client Secret', groups='account.group_account_manager', copy=False)
    audience = fields.Char(
        default='verx://migration-api',
        help="OAuth audience used by the VERX identity provider (O Series Cloud).")
    company_code = fields.Char(
        'Vertex Company Code', tracking=True,
        help="Taxpayer company code as configured in Vertex O Series.")
    division_code = fields.Char('Division Code')
    department_code = fields.Char('Department Code')
    timeout = fields.Integer('Timeout (seconds)', default=30)

    access_token = fields.Char(groups='base.group_system', copy=False)
    token_expiry = fields.Datetime(groups='base.group_system', copy=False)

    # ---- Behaviour ---------------------------------------------------------
    calc_on_sale = fields.Boolean(
        'Calculate on Quotations', default=True,
        help="Compute Vertex tax automatically when a quotation is confirmed.")
    calc_on_invoice = fields.Boolean(
        'Calculate & Commit on Invoice Posting', default=True,
        help="Send an INVOICE message when a customer invoice or credit note is "
             "posted, so the transaction is recorded in the Vertex tax journal.")
    delete_on_cancel = fields.Boolean(
        'Delete Transaction on Reset / Cancel', default=True,
        help="Delete the committed Vertex transaction when an invoice is reset to "
             "draft or cancelled.")
    replace_taxes = fields.Boolean(
        'Replace Odoo Taxes', default=True,
        help="Remove existing sales taxes from document lines and use only the "
             "Vertex calculated tax. Disable to keep non-Vertex taxes (e.g. excise).")
    apply_to_all = fields.Boolean(
        'Apply to All Customers', default=False,
        help="If enabled, every sales document of this company is sent to Vertex. "
             "Otherwise only documents with a fiscal position flagged "
             "'Use Vertex Tax' are sent.")
    allowed_country_ids = fields.Many2many(
        'res.country', string='Destination Countries',
        default=lambda self: self.env.ref('base.us', raise_if_not_found=False),
        help="Only documents shipped to these countries are sent to Vertex. "
             "Leave empty for all countries.")
    error_mode = fields.Selection([
        ('block', 'Block the operation'),
        ('warn', 'Warn and keep current taxes'),
    ], default='block', required=True,
        help="What to do when Vertex cannot be reached or returns an error.")
    tax_account_id = fields.Many2one(
        'account.account', 'Tax Payable Account',
        domain="[('account_type', 'in', ('liability_current', 'liability_non_current'))]",
        help="Account used on the Vertex taxes created automatically by the connector.")
    tax_group_id = fields.Many2one(
        'account.tax.group', 'Tax Group',
        help="Tax group of the Vertex taxes. A 'Vertex Sales Tax' group is created when empty.")
    rate_mode = fields.Selection([
        ('jurisdiction', 'Combined jurisdiction rate (clean rates, e.g. 9.5%)'),
        ('exact', 'Exact Vertex amount (rate derived to 4 decimals)'),
    ], default='jurisdiction', required=True, string='Tax Rate Mode',
        help="Combined jurisdiction rate: Odoo uses the sum of the jurisdiction rates returned "
             "by Vertex, which keeps a small set of readable taxes; cent-level rounding "
             "differences are displayed on the document.\n"
             "Exact Vertex amount: the rate is derived from the line tax so Odoo matches the "
             "Vertex amount to the cent.")
    default_product_class = fields.Char(
        'Default Product Class',
        help="Product class sent when neither the product nor its category defines one.")
    log_level = fields.Selection([
        ('none', 'Disabled'),
        ('errors', 'Errors only'),
        ('all', 'All requests'),
    ], default='all', required=True, string='API Logging')
    log_retention_days = fields.Integer('Keep Logs (days)', default=90)

    log_count = fields.Integer(compute='_compute_log_count')
    last_test_message = fields.Text(readonly=True, copy=False)

    @api.constrains('company_id', 'active')
    def _check_one_active_per_company(self):
        for rec in self.filtered('active'):
            if self.search_count([('company_id', '=', rec.company_id.id), ('id', '!=', rec.id)]):
                raise ValidationError(_("Only one active Vertex connection is allowed per company."))

    # ---- Compute / onchange -----------------------------------------------
    def _compute_log_count(self):
        data = self.env['vertex.log'].sudo()._read_group(
            [('config_id', 'in', self.ids)], ['config_id'], ['__count'])
        counts = {config.id: count for config, count in data}
        for rec in self:
            rec.log_count = counts.get(rec.id, 0)

    @api.onchange('deployment')
    def _onchange_deployment(self):
        defaults = DEPLOYMENT_DEFAULTS.get(self.deployment, {})
        self.auth_url = defaults.get('auth_url')
        self.base_url = defaults.get('base_url')

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            defaults = DEPLOYMENT_DEFAULTS.get(vals.get('deployment') or 'cloud_verx', {})
            vals.setdefault('auth_url', defaults.get('auth_url'))
            vals.setdefault('base_url', defaults.get('base_url'))
        return super().create(vals_list)

    @api.constrains('timeout', 'log_retention_days')
    def _check_positive(self):
        for rec in self:
            if rec.timeout <= 0:
                raise ValidationError(_("The timeout must be greater than zero."))
            if rec.log_retention_days < 0:
                raise ValidationError(_("Log retention cannot be negative."))

    def write(self, vals):
        if {'client_id', 'client_secret', 'auth_url', 'deployment', 'audience'} & set(vals):
            vals = dict(vals, access_token=False, token_expiry=False)
        return super().write(vals)

    # ---- Lookup ------------------------------------------------------------
    @api.model
    def _get_config(self, company=None):
        company = company or self.env.company
        return self.sudo().search([('company_id', '=', company.id)], limit=1)

    # ---- Authentication ----------------------------------------------------
    def _get_token(self, force=False):
        self.ensure_one()
        rec = self.sudo()
        if rec.use_simulator:
            return 'SIMULATOR'
        if not force and rec.access_token and rec.token_expiry and \
                rec.token_expiry > fields.Datetime.now() + timedelta(seconds=60):
            return rec.access_token
        if not (rec.client_id and rec.client_secret and rec.auth_url):
            raise VertexApiError(_("Vertex connection '%s' is missing the Client ID, "
                                   "Client Secret or Authorization URL.", rec.name))
        if rec.deployment == 'cloud_verx':
            body = {
                'client_id': rec.client_id,
                'client_secret': rec.client_secret,
                'grant_type': 'client_credentials',
                'audience': rec.audience or 'verx://migration-api',
            }
            kwargs = {'json': body}
        else:
            body = {
                'client_id': rec.client_id,
                'client_secret': rec.client_secret,
                'grant_type': 'client_credentials',
            }
            kwargs = {'data': body}
        start = time.time()
        try:
            resp = requests.post(rec.auth_url, timeout=rec.timeout,
                                 headers={'Accept': 'application/json'}, **kwargs)
        except requests.exceptions.RequestException as exc:
            rec._log('auth', 'POST', rec.auth_url, {'grant_type': 'client_credentials'},
                     None, 0, str(exc), start)
            raise VertexApiError(_("Could not reach the Vertex authorization server: %s", exc))
        payload = _safe_json(resp)
        if resp.status_code != 200 or not payload.get('access_token'):
            message = payload.get('error_description') or payload.get('error') or resp.text[:500]
            rec._log('auth', 'POST', rec.auth_url, {'grant_type': 'client_credentials'},
                     {'error': message}, resp.status_code, message, start)
            raise VertexApiError(_("Vertex authentication failed (HTTP %(code)s): %(msg)s",
                                   code=resp.status_code, msg=message))
        rec._log('auth', 'POST', rec.auth_url, {'grant_type': 'client_credentials'},
                 {'token_type': payload.get('token_type'), 'expires_in': payload.get('expires_in')},
                 resp.status_code, False, start)
        expires_in = int(payload.get('expires_in') or 1800)
        rec.with_context(tracking_disable=True).write({
            'access_token': payload['access_token'],
            'token_expiry': fields.Datetime.now() + timedelta(seconds=expires_in),
        })
        return payload['access_token']

    # ---- Generic request ---------------------------------------------------
    def _request(self, operation, method, endpoint, payload=None, res_model=None, res_id=None):
        """Call a Vertex REST v2 endpoint and return the decoded JSON body."""
        self.ensure_one()
        rec = self.sudo()
        url = '%s%s' % ((rec.base_url or '').rstrip('/'), endpoint)
        start = time.time()
        if rec.use_simulator:
            if endpoint == '/v2/supplies':
                result = vertex_simulator.simulate_supplies(payload or {})
            elif endpoint == '/v2/address-lookup':
                result = vertex_simulator.simulate_address_lookup(payload or {})
            else:
                result = {'data': {'status': 'OK'}, 'meta': {'app': 'ZivoIT Vertex Simulator'}}
            rec._log(operation, method, url, payload, result, 200,
                     False, start, res_model, res_id)
            return result

        for attempt in (1, 2):
            token = rec._get_token(force=attempt == 2)
            headers = {
                'Authorization': 'Bearer %s' % token,
                'Content-Type': 'application/json',
                'Accept': 'application/json',
            }
            try:
                resp = requests.request(method, url, headers=headers, timeout=rec.timeout,
                                        data=json.dumps(payload) if payload is not None else None)
            except requests.exceptions.RequestException as exc:
                rec._log(operation, method, url, payload, None, 0, str(exc), start, res_model, res_id)
                raise VertexApiError(_("Could not reach Vertex O Series: %s", exc))
            if resp.status_code == 401 and attempt == 1:
                continue
            break
        body = _safe_json(resp)
        if resp.status_code >= 400:
            message = _extract_error(body) or resp.text[:500] or resp.reason
            rec._log(operation, method, url, payload, body or resp.text, resp.status_code,
                     message, start, res_model, res_id)
            raise VertexApiError(_("Vertex returned an error (HTTP %(code)s): %(msg)s",
                                   code=resp.status_code, msg=message))
        rec._log(operation, method, url, payload, body, resp.status_code, False, start,
                 res_model, res_id)
        return body

    def _log(self, operation, method, url, request, response, status_code, error, start,
             res_model=None, res_id=None):
        self.ensure_one()
        if self.log_level == 'none' or (self.log_level == 'errors' and not error):
            return self.env['vertex.log']
        return self.env['vertex.log'].sudo().create({
            'config_id': self.id,
            'company_id': self.company_id.id,
            'operation': operation,
            'method': method,
            'url': url,
            'request_body': _dump(request),
            'response_body': _dump(response),
            'status_code': status_code,
            'state': 'error' if error else 'success',
            'error_message': error or False,
            'duration_ms': int((time.time() - start) * 1000),
            'res_model': res_model,
            'res_id': res_id,
            'simulated': self.use_simulator,
        })

    # ---- Public API helpers ------------------------------------------------
    def calculate_supplies(self, payload, res_model=None, res_id=None):
        return self._request('calculate', 'POST', '/v2/supplies', payload, res_model, res_id)

    def delete_transaction(self, transaction_id, res_model=None, res_id=None):
        return self._request('delete', 'DELETE', '/v2/transactions/%s' % transaction_id,
                             None, res_model, res_id)

    def address_lookup(self, address, res_model=None, res_id=None):
        return self._request('address', 'POST', '/v2/address-lookup',
                             {'postalAddress': address}, res_model, res_id)

    # ---- Buttons -------------------------------------------------------------
    def action_test_connection(self):
        self.ensure_one()
        try:
            self._get_token(force=True)
            company = self.company_id.partner_id
            payload = {
                'saleMessageType': 'QUOTATION',
                'documentDate': fields.Date.to_string(fields.Date.context_today(self)),
                'documentNumber': 'ODOO-CONNECTION-TEST',
                'seller': {'company': self.company_code or self.company_id.name},
                'customer': {
                    'customerCode': {'value': 'ODOO-TEST'},
                    'destination': {
                        'streetAddress1': company.street or '',
                        'city': company.city or '',
                        'mainDivision': company.state_id.code or '',
                        'postalCode': company.zip or '',
                        'country': company.country_id.code or 'US',
                    },
                },
                'lineItems': [{
                    'lineItemNumber': 1,
                    'quantity': {'value': 1},
                    'extendedPrice': 100.0,
                    'product': {'value': 'TEST'},
                }],
            }
            result = self.calculate_supplies(payload, self._name, self.id)
            total = (result.get('data') or {}).get('totalTax')
        except UserError as exc:
            self.write({'state': 'error', 'last_test_message': str(exc)})
            return self._notify(_("Connection failed"), str(exc), 'danger')
        currency = self.company_id.currency_id
        msg = _("Connection successful. A test quotation of %(base)s returned %(tax)s tax%(sim)s.",
                base=format_amount(self.env, 100.0, currency),
                tax=format_amount(self.env, float(total or 0.0), currency),
                sim=_(" (simulation mode)") if self.use_simulator else '')
        self.write({'state': 'connected', 'last_test_message': msg})
        return self._notify(_("Vertex O Series"), msg, 'success')

    def action_reset_token(self):
        self.sudo().write({'access_token': False, 'token_expiry': False})
        return self._notify(_("Vertex O Series"), _("Cached access token cleared."), 'info')

    def action_view_logs(self):
        self.ensure_one()
        action = self.env['ir.actions.act_window']._for_xml_id('zivoit_vertex_tax.action_vertex_log')
        action['domain'] = [('config_id', '=', self.id)]
        return action

    def _notify(self, title, message, kind):
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {'title': title, 'message': message, 'type': kind, 'sticky': False,
                       'next': {'type': 'ir.actions.client', 'tag': 'soft_reload'}},
        }

    # ---- Cron ------------------------------------------------------------------
    @api.model
    def _cron_purge_logs(self):
        for config in self.with_context(active_test=False).sudo().search([]):
            if config.log_retention_days:
                limit = fields.Datetime.now() - timedelta(days=config.log_retention_days)
                self.env['vertex.log'].sudo().search([
                    ('config_id', '=', config.id), ('create_date', '<', limit)]).unlink()


def _safe_json(resp):
    try:
        data = resp.json()
        return data if isinstance(data, dict) else {'data': data}
    except ValueError:
        return {}


def _extract_error(body):
    if not body:
        return ''
    errors = body.get('errors')
    if isinstance(errors, list) and errors:
        parts = []
        for err in errors:
            if isinstance(err, dict):
                parts.append(err.get('detail') or err.get('title') or err.get('message') or str(err))
            else:
                parts.append(str(err))
        return '; '.join(parts)
    return body.get('message') or body.get('error_description') or body.get('error') or ''


def _dump(value):
    if value is None or value is False:
        return False
    if isinstance(value, str):
        return value[:200000]
    try:
        return json.dumps(value, indent=2, default=str)[:200000]
    except (TypeError, ValueError):
        return str(value)[:200000]
