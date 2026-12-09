# -*- coding: utf-8 -*-
import logging
import secrets
from datetime import timedelta

from odoo import _, api, fields, models, modules
from odoo.exceptions import UserError

from ..services import myob_client
from ..services.myob_client import MyobApiError, MyobClient

_logger = logging.getLogger(__name__)


def _in_test():
    return bool(modules.module.current_test)

CALLBACK_PATH = '/myob/oauth/callback'


class MyobToken(models.Model):
    """OAuth tokens, kept apart from the backend so that a token refresh can be
    committed in its own transaction without locking the backend row."""
    _name = 'myob.token'
    _description = 'MYOB OAuth Token'

    backend_id = fields.Many2one('myob.backend', required=True, ondelete='cascade', index=True)
    access_token = fields.Char()
    refresh_token = fields.Char()
    expires_at = fields.Datetime()
    myob_username = fields.Char()

    _uniq_backend = models.Constraint('UNIQUE(backend_id)', 'One token per connection.')


class MyobBackend(models.Model):
    _name = 'myob.backend'
    _description = 'MYOB Connection'
    _inherit = ['mail.thread']
    _order = 'sequence, id'

    name = fields.Char(required=True, default='MYOB Business', tracking=True)
    sequence = fields.Integer(default=10)
    active = fields.Boolean(default=True)
    company_id = fields.Many2one(
        'res.company', required=True, default=lambda self: self.env.company, tracking=True)
    currency_id = fields.Many2one(related='company_id.currency_id')
    state = fields.Selection(
        [('draft', 'Not Connected'), ('connected', 'Connected'), ('error', 'Error')],
        default='draft', tracking=True, copy=False)
    color = fields.Integer()

    # ------------------------------------------------------------ connection
    client_id = fields.Char('API Key (Client ID)', groups='zivoit_myob_connector.group_myob_manager')
    client_secret = fields.Char('API Secret', groups='zivoit_myob_connector.group_myob_manager')
    redirect_uri = fields.Char(
        'Redirect URI', compute='_compute_redirect_uri', store=True, readonly=False,
        help='Register exactly this URL as the Redirect URI of your app on my.myob.com.')
    scope = fields.Char(
        'OAuth Scopes', default=lambda self: myob_client.DEFAULT_SCOPES,
        help='MYOB granular data scopes requested during authorisation.')
    oauth_state = fields.Char(copy=False, groups='zivoit_myob_connector.group_myob_manager')
    cf_username = fields.Char(
        'Company File User', groups='zivoit_myob_connector.group_myob_manager',
        help='Only for company files that still use a company-file login. Leave empty when '
             'the file uses MYOB account (OAuth) sign-in.')
    cf_password = fields.Char('Company File Password', groups='zivoit_myob_connector.group_myob_manager')
    company_file_id = fields.Many2one('myob.company.file', domain="[('backend_id', '=', id)]", tracking=True)
    company_file_ids = fields.One2many('myob.company.file', 'backend_id', string='Available Company Files')
    connected_user = fields.Char('Connected MYOB User', readonly=True, copy=False)
    token_expiry = fields.Datetime('Token Expires', compute='_compute_token_info')
    is_authorised = fields.Boolean(compute='_compute_token_info')
    last_error = fields.Text(readonly=True, copy=False)

    # ------------------------------------------------------- sync directions
    import_customers = fields.Boolean('Import Customers', default=True)
    export_customers = fields.Boolean('Export Customers', default=True)
    import_suppliers = fields.Boolean('Import Suppliers', default=True)
    export_suppliers = fields.Boolean('Export Suppliers', default=True)
    import_items = fields.Boolean('Import Items', default=True)
    export_items = fields.Boolean('Export Items', default=True)
    import_invoices = fields.Boolean('Import Sale Invoices', default=False)
    export_invoices = fields.Boolean('Export Customer Invoices', default=True)
    import_bills = fields.Boolean('Import Purchase Bills', default=False)
    export_bills = fields.Boolean('Export Vendor Bills', default=True)
    import_payments = fields.Boolean('Import Payments', default=False)
    export_payments = fields.Boolean('Export Payments', default=True)

    # --------------------------------------------------------------- options
    auto_post_imported = fields.Boolean(
        'Post Imported Invoices/Bills', default=True,
        help='Confirm invoices and bills imported from MYOB. Leave unchecked to review drafts.')
    invoice_layout = fields.Selection(
        [('auto', 'Automatic (Item when every line has a product)'), ('service', 'Always Service')],
        default='auto', string='MYOB Invoice Layout')
    send_invoice_number = fields.Boolean(
        'Send Odoo Invoice Number', default=True,
        help='Send a compact form of the Odoo number (max. 13 characters) as MYOB invoice number. '
             'When unchecked MYOB numbers the invoice automatically.')
    import_from_date = fields.Date(
        'Import Changes Since', help='First import only fetches MYOB records changed after this date.')
    export_from_date = fields.Date(
        'Export Documents Since', default=lambda self: fields.Date.today() - timedelta(days=30),
        help='Invoices, bills and payments dated before this date are never exported.')
    batch_size = fields.Integer('Records per Run', default=200)
    log_retention_days = fields.Integer('Keep Logs (days)', default=30)
    auto_sync = fields.Boolean('Scheduled Sync', default=False, tracking=True)

    # -------------------------------------------------------------- defaults
    myob_account_ids = fields.One2many('myob.account', 'backend_id')
    myob_tax_code_ids = fields.One2many('myob.tax.code', 'backend_id')
    default_income_account_id = fields.Many2one(
        'myob.account', 'Default Income Account', domain="[('backend_id', '=', id), ('is_header', '=', False)]")
    default_expense_account_id = fields.Many2one(
        'myob.account', 'Default Expense Account', domain="[('backend_id', '=', id), ('is_header', '=', False)]")
    deposit_account_id = fields.Many2one(
        'myob.account', 'Bank Account for Payments', domain="[('backend_id', '=', id), ('is_header', '=', False)]",
        help='MYOB bank account used for exported customer and supplier payments.')
    default_sale_tax_code_id = fields.Many2one(
        'myob.tax.code', 'Default Sales Tax Code', domain="[('backend_id', '=', id)]")
    default_purchase_tax_code_id = fields.Many2one(
        'myob.tax.code', 'Default Purchase Tax Code', domain="[('backend_id', '=', id)]")
    no_tax_code_id = fields.Many2one(
        'myob.tax.code', 'Tax Code for Untaxed Lines', domain="[('backend_id', '=', id)]",
        help='Used for lines without tax, e.g. MYOB code N-T or FRE.')
    freight_tax_code_id = fields.Many2one(
        'myob.tax.code', 'Freight Tax Code', domain="[('backend_id', '=', id)]")
    sale_journal_id = fields.Many2one(
        'account.journal', 'Sales Journal', check_company=True, domain="[('type', '=', 'sale')]")
    purchase_journal_id = fields.Many2one(
        'account.journal', 'Purchase Journal', check_company=True, domain="[('type', '=', 'purchase')]")
    payment_journal_id = fields.Many2one(
        'account.journal', 'Payment Journal', check_company=True,
        domain="[('type', 'in', ('bank', 'cash'))]", help='Journal for payments imported from MYOB.')

    # ----------------------------------------------------------- sync marks
    last_import_customer = fields.Datetime(copy=False)
    last_import_supplier = fields.Datetime(copy=False)
    last_import_item = fields.Datetime(copy=False)
    last_import_invoice = fields.Datetime(copy=False)
    last_import_bill = fields.Datetime(copy=False)
    last_import_payment = fields.Datetime(copy=False)
    last_sync_date = fields.Datetime('Last Sync', readonly=True, copy=False)

    # ------------------------------------------------------------ statistics
    mapping_count = fields.Integer(compute='_compute_stats')
    customer_count = fields.Integer(compute='_compute_stats')
    supplier_count = fields.Integer(compute='_compute_stats')
    item_count = fields.Integer(compute='_compute_stats')
    invoice_count = fields.Integer(compute='_compute_stats')
    bill_count = fields.Integer(compute='_compute_stats')
    payment_count = fields.Integer(compute='_compute_stats')
    log_count = fields.Integer(compute='_compute_stats')
    error_log_count = fields.Integer(compute='_compute_stats')
    account_count = fields.Integer(compute='_compute_stats')
    tax_code_count = fields.Integer(compute='_compute_stats')
    last_log_state = fields.Char(compute='_compute_stats')

    # ================================================================ computes
    @api.depends('company_id')
    def _compute_redirect_uri(self):
        base = self.env['ir.config_parameter'].sudo().get_param('web.base.url') or ''
        for backend in self:
            if not backend.redirect_uri:
                backend.redirect_uri = base.rstrip('/') + CALLBACK_PATH

    def _compute_token_info(self):
        tokens = self.env['myob.token'].sudo().search([('backend_id', 'in', self.ids)])
        by_backend = {t.backend_id.id: t for t in tokens}
        for backend in self:
            token = by_backend.get(backend.id)
            backend.token_expiry = token.expires_at if token else False
            backend.is_authorised = bool(token and token.refresh_token)

    def _compute_stats(self):
        Mapping = self.env['myob.mapping']
        Log = self.env['myob.sync.log']
        for backend in self:
            groups = dict(
                (myob_type, count) for myob_type, count in Mapping._read_group(
                    [('backend_id', '=', backend.id)], ['myob_type'], ['__count']))
            backend.mapping_count = sum(groups.values())
            backend.customer_count = groups.get('customer', 0)
            backend.supplier_count = groups.get('supplier', 0)
            backend.item_count = groups.get('item', 0)
            backend.invoice_count = groups.get('invoice', 0)
            backend.bill_count = groups.get('bill', 0)
            backend.payment_count = groups.get('customer_payment', 0) + groups.get('supplier_payment', 0)
            backend.log_count = Log.search_count([('backend_id', '=', backend.id)])
            backend.error_log_count = Log.search_count(
                [('backend_id', '=', backend.id), ('state', 'in', ('warning', 'failed'))])
            backend.account_count = len(backend.myob_account_ids)
            backend.tax_code_count = len(backend.myob_tax_code_ids)
            last = Log.search([('backend_id', '=', backend.id)], limit=1)
            backend.last_log_state = last.state or False

    # =================================================================== OAuth
    def _get_redirect_uri(self):
        self.ensure_one()
        return self.redirect_uri or (
            self.env['ir.config_parameter'].sudo().get_param('web.base.url', '').rstrip('/') + CALLBACK_PATH)

    def action_connect(self):
        self.ensure_one()
        backend = self.sudo()
        if not backend.client_id or not backend.client_secret:
            raise UserError(_('Enter the MYOB API Key and API Secret first.'))
        state = '%s-%s' % (self.id, secrets.token_urlsafe(24))
        backend.oauth_state = state
        url = myob_client.build_authorize_url(
            backend.client_id, self._get_redirect_uri(), scope=self.scope, state=state)
        return {'type': 'ir.actions.act_url', 'url': url, 'target': 'self'}

    def _oauth_callback(self, code, state, business_id=None):
        """Called by the controller after MYOB redirects back to Odoo."""
        self.ensure_one()
        backend = self.sudo()
        if not state or not backend.oauth_state or not secrets.compare_digest(state, backend.oauth_state):
            raise UserError(_('Invalid OAuth state. Please start the connection again.'))
        data = myob_client.exchange_code(
            backend.client_id, backend.client_secret, code, self._get_redirect_uri(), scope=self.scope)
        self._store_token(data)
        user = data.get('user') or {}
        vals = {'oauth_state': False, 'state': 'connected', 'last_error': False,
                'connected_user': user.get('username') or False}
        backend.write(vals)
        if business_id:
            cf = self._register_company_file({
                'Id': business_id, 'Name': business_id,
                'Uri': myob_client.API_ROOT + business_id})
            backend.company_file_id = cf
            try:
                info = self._get_client().get('')
                if info.get('Name'):
                    cf.name = info['Name']
                cf.country = info.get('Country') or cf.country
                cf.product_version = info.get('ProductVersion') or cf.product_version
            except MyobApiError as exc:
                _logger.info('MYOB: could not read company file details: %s', exc)
        self.message_post(body=_('Connected to MYOB as %s.', vals['connected_user'] or _('authorised user')))
        return True

    def _store_token(self, data, env=None):
        env = env or self.env
        expires = fields.Datetime.now() + timedelta(seconds=int(data.get('expires_in') or 1200))
        Token = env['myob.token'].sudo()
        token = Token.search([('backend_id', '=', self.id)], limit=1)
        vals = {
            'access_token': data.get('access_token'),
            'refresh_token': data.get('refresh_token') or (token.refresh_token if token else False),
            'expires_at': expires,
        }
        user = data.get('user') or {}
        if user.get('username'):
            vals['myob_username'] = user['username']
        if token:
            token.write(vals)
        else:
            Token.create(dict(vals, backend_id=self.id))

    def _persist_token(self, data):
        """Save refreshed tokens in an independent transaction (so a rollback of
        the sync cannot lose them); fall back to the current transaction when
        that is not possible (tests, or the token row is locked)."""
        if _in_test():
            self._store_token(data)
            return
        try:
            with self.env.registry.cursor() as cr:
                cr.execute("SET LOCAL lock_timeout = '5s'")
                env = api.Environment(cr, self.env.uid, self.env.context)
                self.with_env(env)._store_token(data, env=env)
        except Exception as exc:  # pylint: disable=broad-except
            _logger.warning('MYOB: storing token in a separate transaction failed (%s); '
                            'using the current transaction.', exc)
            self._store_token(data)

    def action_disconnect(self):
        self.env['myob.token'].sudo().search([('backend_id', 'in', self.ids)]).unlink()
        self.write({'state': 'draft', 'connected_user': False})

    # ================================================================== client
    def _get_client(self):
        """Return a :class:`MyobClient` with automatic token refresh.

        Refreshed tokens are committed through a separate cursor so they survive
        a rollback of the current synchronisation transaction."""
        self.ensure_one()
        backend = self.sudo()
        token = self.env['myob.token'].sudo().search([('backend_id', '=', self.id)], limit=1)
        if not token or not token.refresh_token:
            raise UserError(_('The connection "%s" is not authorised. Click "Connect to MYOB".', self.name))
        cache = {
            'access': token.access_token,
            'refresh': token.refresh_token,
            'expires': token.expires_at,
        }
        client_id, client_secret = backend.client_id, backend.client_secret
        backend_id = self.id

        def do_refresh():
            try:
                data = myob_client.refresh_access_token(client_id, client_secret, cache['refresh'])
            except MyobApiError as exc:
                raise UserError(_('MYOB token refresh failed, please reconnect: %s', exc)) from exc
            cache['access'] = data.get('access_token')
            cache['refresh'] = data.get('refresh_token') or cache['refresh']
            cache['expires'] = fields.Datetime.now() + timedelta(seconds=int(data.get('expires_in') or 1200))
            self.browse(backend_id)._persist_token(dict(data, refresh_token=cache['refresh']))
            return cache['access']

        def get_token():
            if not cache['access'] or not cache['expires'] or \
                    cache['expires'] <= fields.Datetime.now() + timedelta(seconds=60):
                return do_refresh()
            return cache['access']

        return MyobClient(
            client_id, get_token, do_refresh,
            company_file_uri=self.company_file_id.uri if self.company_file_id else None,
            cf_username=backend.cf_username, cf_password=backend.cf_password)

    def _register_company_file(self, data):
        CompanyFile = self.env['myob.company.file'].sudo()
        myob_id = data.get('Id')
        cf = CompanyFile.search([('backend_id', '=', self.id), ('myob_id', '=', myob_id)], limit=1)
        vals = {
            'name': data.get('Name') or myob_id,
            'uri': data.get('Uri') or myob_client.API_ROOT + myob_id,
            'country': data.get('Country'),
            'product_version': data.get('ProductVersion'),
            'serial_number': data.get('SerialNumber'),
        }
        if cf:
            cf.write({k: v for k, v in vals.items() if v})
        else:
            cf = CompanyFile.create(dict(vals, backend_id=self.id, myob_id=myob_id))
        return cf

    def action_load_company_files(self):
        self.ensure_one()
        try:
            files = self._get_client().list_company_files()
        except MyobApiError as exc:
            raise UserError(_('Could not list company files: %s', exc)) from exc
        for data in files:
            cf = self._register_company_file(data)
            if not self.company_file_id:
                self.company_file_id = cf
        if not files:
            raise UserError(_(
                'MYOB returned no company files. With granular scopes the company file is chosen '
                'during authorisation: click "Connect to MYOB" again and pick the business.'))
        return self._notify(_('%s company file(s) loaded.', len(files)))

    def action_test_connection(self):
        self.ensure_one()
        if not self.company_file_id:
            raise UserError(_('Select a MYOB company file first.'))
        try:
            info = self._get_client().get('')
        except MyobApiError as exc:
            self.write({'state': 'error', 'last_error': str(exc)})
            raise UserError(_('Connection failed: %s', exc)) from exc
        self.write({'state': 'connected', 'last_error': False})
        return self._notify(_('Connection OK — company file "%s".', info.get('Name') or self.company_file_id.name))

    def _notify(self, message, kind='success'):
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {'title': _('MYOB'), 'message': message, 'type': kind, 'sticky': False,
                       'next': {'type': 'ir.actions.act_window_close'}},
        }

    # ================================================================ mappings
    def _get_mapping(self, myob_type, record):
        return self.env['myob.mapping'].sudo().search([
            ('backend_id', '=', self.id), ('myob_type', '=', myob_type),
            ('res_model', '=', record._name), ('res_id', '=', record.id)], limit=1)

    def _find_record(self, myob_type, muid):
        mapping = self.env['myob.mapping'].sudo().search([
            ('backend_id', '=', self.id), ('myob_type', '=', myob_type), ('myob_uid', '=', muid)], limit=1)
        if not mapping:
            return None, mapping
        record = self.env[mapping.res_model].sudo().with_context(active_test=False).browse(mapping.res_id).exists()
        if not record:
            mapping.unlink()
            return None, self.env['myob.mapping']
        return record, mapping

    def _set_mapping(self, myob_type, record, muid, row_version=None, number=None, layout=None, direction=None):
        Mapping = self.env['myob.mapping'].sudo()
        mapping = Mapping.search([
            ('backend_id', '=', self.id), ('myob_type', '=', myob_type),
            '|', ('myob_uid', '=', muid), '&', ('res_model', '=', record._name), ('res_id', '=', record.id)],
            limit=1)
        vals = {
            'res_model': record._name, 'res_id': record.id, 'myob_uid': muid,
            'last_sync': fields.Datetime.now(),
        }
        if row_version:
            vals['row_version'] = row_version
        if number:
            vals['myob_number'] = number
        if layout:
            vals['myob_layout'] = layout
        if direction:
            vals['direction'] = direction
        if mapping:
            mapping.write(vals)
        else:
            mapping = Mapping.create(dict(vals, backend_id=self.id, myob_type=myob_type))
        return mapping

    # ============================================================ smart buttons
    def _action_view(self, model, name, domain, view_mode='list,form', context=None):
        return {
            'type': 'ir.actions.act_window', 'name': name, 'res_model': model,
            'view_mode': view_mode, 'domain': domain, 'context': context or {},
        }

    def action_view_mappings(self):
        myob_type = self.env.context.get('myob_type')
        domain = [('backend_id', '=', self.id)]
        if myob_type:
            domain.append(('myob_type', 'in', myob_type.split(',')))
        return self._action_view('myob.mapping', _('MYOB Mappings'), domain)

    def action_view_logs(self):
        return self._action_view('myob.sync.log', _('Sync Logs'), [('backend_id', '=', self.id)])

    def action_view_accounts(self):
        return self._action_view('myob.account', _('MYOB Accounts'), [('backend_id', '=', self.id)],
                                 view_mode='list', context={'default_backend_id': self.id})

    def action_view_tax_codes(self):
        return self._action_view('myob.tax.code', _('MYOB Tax Codes'), [('backend_id', '=', self.id)],
                                 view_mode='list', context={'default_backend_id': self.id})

    def action_open_sync_wizard(self):
        return {
            'type': 'ir.actions.act_window', 'name': _('Synchronise with MYOB'),
            'res_model': 'myob.sync.wizard', 'view_mode': 'form', 'target': 'new',
            'context': {'default_backend_id': self.id},
        }

    @api.model
    def _get_default_backend(self, company=None):
        company = company or self.env.company
        return self.sudo().search([('company_id', '=', company.id), ('state', '=', 'connected')], limit=1)
