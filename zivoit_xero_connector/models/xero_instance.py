# -*- coding: utf-8 -*-
import logging
import secrets
import time
from datetime import timedelta

from odoo import _, api, fields, models
from odoo.exceptions import UserError

from . import xero_client as xc

_logger = logging.getLogger(__name__)

SYNC_OBJECTS = [
    ('account', 'Chart of Accounts'),
    ('tax', 'Tax Rates'),
    ('contact', 'Contacts'),
    ('item', 'Products / Items'),
    ('invoice', 'Customer Invoices'),
    ('bill', 'Vendor Bills'),
    ('credit_note', 'Credit Notes'),
    ('payment', 'Payments'),
]

DIRECTION = [
    ('none', 'Disabled'),
    ('import', 'Xero to Odoo'),
    ('export', 'Odoo to Xero'),
    ('both', 'Two-way'),
]


class _TokenStore:
    """Adapter so the pure-python client can persist rotated tokens in Odoo."""

    def __init__(self, instance):
        self.instance = instance

    def get_tokens(self):
        inst = self.instance.sudo()
        return {
            'access_token': inst.access_token,
            'refresh_token': inst.refresh_token,
            'expires_at': inst.token_expires_at or 0,
        }

    def save_tokens(self, tokens):
        self.instance.sudo().write({
            'access_token': tokens['access_token'],
            'refresh_token': tokens['refresh_token'],
            'token_expires_at': tokens['expires_at'],
        })
        # Xero rotates refresh tokens but keeps the previous one valid for a
        # 30-minute grace period, so a rolled back transaction is recoverable.


class XeroInstance(models.Model):
    _name = 'xero.instance'
    _description = 'Xero Connection'
    _inherit = ['mail.thread']
    _order = 'sequence, id'

    name = fields.Char(required=True, tracking=True, default='My Xero Organisation')
    sequence = fields.Integer(default=10)
    active = fields.Boolean(default=True)
    company_id = fields.Many2one('res.company', required=True, default=lambda s: s.env.company,
                                 tracking=True)
    currency_id = fields.Many2one(related='company_id.currency_id')
    color = fields.Integer()

    # --- Xero app credentials --------------------------------------------
    client_id = fields.Char('Client ID', groups='zivoit_xero_connector.group_xero_manager', tracking=True)
    client_secret = fields.Char('Client Secret', groups='zivoit_xero_connector.group_xero_manager')
    redirect_uri = fields.Char('Redirect URI', compute='_compute_urls',
                               help='Paste this exact URL in your Xero app "Redirect URIs".')
    webhook_url = fields.Char('Webhook URL', compute='_compute_urls')
    webhook_key = fields.Char('Webhook Key', groups='zivoit_xero_connector.group_xero_manager',
                              help='"Webhooks key" from the Xero developer portal.')
    use_legacy_scopes = fields.Boolean(
        'Use legacy broad scopes',
        help='Only for Xero apps created BEFORE 2 March 2026 that still use '
             'accounting.transactions. New apps must use granular scopes (default).')

    # --- Tokens (never shown in UI) ---------------------------------------
    access_token = fields.Char(groups='base.group_system', copy=False)
    refresh_token = fields.Char(groups='base.group_system', copy=False)
    token_expires_at = fields.Float(groups='base.group_system', copy=False)
    oauth_state = fields.Char(groups='base.group_system', copy=False)

    # --- Organisation -------------------------------------------------------
    tenant_id = fields.Char('Xero Tenant ID', copy=False, tracking=True)
    tenant_name = fields.Char('Xero Organisation', copy=False, tracking=True)
    tenant_ids = fields.One2many('xero.tenant', 'instance_id', string='Available Organisations')
    xero_base_currency = fields.Char('Xero Base Currency', copy=False)
    state = fields.Selection([
        ('draft', 'Not Connected'),
        ('select_tenant', 'Select Organisation'),
        ('connected', 'Connected'),
        ('error', 'Error'),
    ], default='draft', required=True, copy=False, tracking=True)
    last_error = fields.Text(copy=False)
    connected_on = fields.Datetime(copy=False)

    # --- Sync options --------------------------------------------------------
    contact_direction = fields.Selection(DIRECTION, default='both', required=True)
    item_direction = fields.Selection(DIRECTION, default='both', required=True)
    invoice_direction = fields.Selection(DIRECTION, default='both', required=True)
    bill_direction = fields.Selection(DIRECTION, default='both', required=True)
    credit_note_direction = fields.Selection(DIRECTION, default='both', required=True)
    payment_direction = fields.Selection(DIRECTION, default='both', required=True)
    import_accounts = fields.Boolean('Import Chart of Accounts', default=True)
    import_taxes = fields.Boolean('Import Tax Rates', default=True)

    export_invoice_status = fields.Selection([
        ('DRAFT', 'Draft'), ('SUBMITTED', 'Awaiting Approval'), ('AUTHORISED', 'Approved (Authorised)'),
    ], default='AUTHORISED', required=True, string='Status in Xero for exported documents')
    import_post_moves = fields.Boolean('Post imported invoices/bills', default=True,
                                       help='Confirm imported Xero documents. If unchecked they stay in draft.')
    import_draft_documents = fields.Boolean('Also import Xero drafts',
                                            help='Import DRAFT and SUBMITTED documents (as Odoo drafts).')
    import_from_date = fields.Date('Import documents dated from',
                                   default=lambda s: fields.Date.today().replace(month=1, day=1))
    create_missing_products = fields.Boolean(default=True,
                                             help='Create Odoo products for unknown Xero item codes.')
    auto_match_partner = fields.Selection([
        ('email', 'Email, then name'), ('name', 'Name only'), ('none', 'Never (always create)'),
    ], default='email', required=True, string='Match existing contacts by')
    sync_on_post = fields.Boolean('Push invoices to Xero when posted',
                                  help='Automatically export customer invoices / bills / credit notes '
                                       'when they are confirmed in Odoo.')

    # --- Defaults --------------------------------------------------------------
    sale_journal_id = fields.Many2one('account.journal', 'Sales Journal',
                                      domain="[('type', '=', 'sale'), ('company_id', '=', company_id)]")
    purchase_journal_id = fields.Many2one('account.journal', 'Purchase Journal',
                                          domain="[('type', '=', 'purchase'), ('company_id', '=', company_id)]")
    payment_journal_id = fields.Many2one('account.journal', 'Payment Journal',
                                         domain="[('type', 'in', ('bank', 'cash')), ('company_id', '=', company_id)]",
                                         help='Journal used to register payments imported from Xero.')
    default_sale_account_code = fields.Char('Default Xero Sales Account Code', default='200')
    default_purchase_account_code = fields.Char('Default Xero Purchase Account Code', default='400')
    default_bank_account_code = fields.Char('Default Xero Bank Account Code', default='090',
                                            help='Xero bank account code used for exported payments '
                                                 'when the Odoo journal has no specific mapping.')
    default_income_account_id = fields.Many2one('account.account', 'Fallback Income Account',
                                                domain="[('account_type', 'in', ('income', 'income_other'))]")
    default_expense_account_id = fields.Many2one('account.account', 'Fallback Expense Account',
                                                 domain="[('account_type', 'in', ('expense', 'expense_direct_cost'))]")

    # --- Automation -------------------------------------------------------------
    auto_sync = fields.Boolean('Scheduled Sync', default=False)
    sync_interval = fields.Integer('Every (minutes)', default=60)
    next_sync_at = fields.Datetime(copy=False)
    last_sync_at = fields.Datetime('Last Sync', copy=False)
    last_import_contact = fields.Datetime(copy=False)
    last_import_item = fields.Datetime(copy=False)
    last_import_invoice = fields.Datetime(copy=False)
    last_import_credit_note = fields.Datetime(copy=False)
    last_import_payment = fields.Datetime(copy=False)

    # --- Mappings ----------------------------------------------------------------
    account_map_ids = fields.One2many('xero.account.map', 'instance_id', string='Accounts')
    tax_map_ids = fields.One2many('xero.tax.map', 'instance_id', string='Tax Rates')
    journal_map_ids = fields.One2many('xero.journal.map', 'instance_id', string='Bank Accounts')

    # --- Stats -----------------------------------------------------------------
    partner_count = fields.Integer(compute='_compute_counts')
    product_count = fields.Integer(compute='_compute_counts')
    invoice_count = fields.Integer(compute='_compute_counts')
    payment_count = fields.Integer(compute='_compute_counts')
    log_count = fields.Integer(compute='_compute_counts')
    error_count = fields.Integer(compute='_compute_counts')

    _tenant_company_uniq = models.Constraint(
        'unique(tenant_id, company_id)',
        'This Xero organisation is already connected to this company.',
    )

    # ------------------------------------------------------------ computes
    def _base_url(self):
        return self.env['ir.config_parameter'].sudo().get_param('web.base.url', '').rstrip('/')

    @api.depends('company_id')
    def _compute_urls(self):
        base = self._base_url()
        for rec in self:
            rec.redirect_uri = '%s/xero/oauth/callback' % base
            rec.webhook_url = '%s/xero/webhook/%s' % (base, rec.id or 0) if rec.id else False

    def _compute_counts(self):
        Map = self.env['xero.record.map'].sudo()
        Log = self.env['xero.sync.log'].sudo()
        for rec in self:
            if not rec.id:
                rec.partner_count = rec.product_count = rec.invoice_count = 0
                rec.payment_count = rec.log_count = rec.error_count = 0
                continue
            groups = dict(
                (g[0], g[1]) for g in Map._read_group(
                    [('instance_id', '=', rec.id)], ['res_model'], ['__count']))
            rec.partner_count = groups.get('res.partner', 0)
            rec.product_count = groups.get('product.product', 0)
            rec.invoice_count = groups.get('account.move', 0)
            rec.payment_count = groups.get('account.payment', 0)
            rec.log_count = Log.search_count([('instance_id', '=', rec.id)])
            rec.error_count = Log.search_count([('instance_id', '=', rec.id), ('status', '=', 'error')])

    @api.constrains('sync_interval')
    def _check_interval(self):
        for rec in self:
            if rec.sync_interval < 5:
                raise UserError(_('The sync interval must be at least 5 minutes '
                                  '(Xero allows 60 API calls per minute).'))

    # ------------------------------------------------------------- client
    def _get_client(self):
        self.ensure_one()
        inst = self.sudo()
        if not inst.client_id or not inst.client_secret:
            raise UserError(_('Please enter the Client ID and Client Secret of your Xero app.'))
        return xc.XeroClient(inst.client_id, inst.client_secret, _TokenStore(self),
                             tenant_id=inst.tenant_id)

    # ------------------------------------------------------------- OAuth
    def action_connect(self):
        self.ensure_one()
        inst = self.sudo()
        if not inst.client_id or not inst.client_secret:
            raise UserError(_('Please enter the Client ID and Client Secret of your Xero app first.'))
        state = '%s-%s' % (self.id, secrets.token_urlsafe(24))
        inst.oauth_state = state
        url = xc.build_authorize_url(inst.client_id, self.redirect_uri, state,
                                     legacy_scopes=inst.use_legacy_scopes)
        return {'type': 'ir.actions.act_url', 'url': url, 'target': 'self'}

    def _oauth_finish(self, code):
        """Called by the OAuth controller after Xero redirects back."""
        self.ensure_one()
        inst = self.sudo()
        payload = xc.exchange_code(inst.client_id, inst.client_secret, code, self.redirect_uri)
        inst.write({
            'access_token': payload['access_token'],
            'refresh_token': payload.get('refresh_token'),
            'token_expires_at': time.time() + int(payload.get('expires_in', 1800)),
            'oauth_state': False,
        })
        return self._load_tenants()

    def _load_tenants(self):
        self.ensure_one()
        connections = self._get_client().get_connections() or []
        orgs = [c for c in connections if c.get('tenantType', 'ORGANISATION') == 'ORGANISATION']
        self.tenant_ids.unlink()
        self.env['xero.tenant'].create([{
            'instance_id': self.id,
            'tenant_id': c['tenantId'],
            'name': c.get('tenantName') or c['tenantId'],
            'connection_id': c.get('id'),
        } for c in orgs])
        if not orgs:
            self.write({'state': 'error', 'last_error': _('No Xero organisation was authorised.')})
        elif len(orgs) == 1 or any(o['tenantId'] == self.tenant_id for o in orgs):
            chosen = next((o for o in orgs if o['tenantId'] == self.tenant_id), orgs[0])
            self.tenant_ids.filtered(lambda t: t.tenant_id == chosen['tenantId']).action_select()
        else:
            self.write({'state': 'select_tenant', 'last_error': False})
        return True

    def _after_tenant_selected(self):
        """Read organisation details and pre-load settings."""
        self.ensure_one()
        client = self._get_client()
        try:
            orgs = client.get('Organisation').get('Organisations') or []
            if orgs:
                self.xero_base_currency = orgs[0].get('BaseCurrency')
        except xc.XeroApiError as exc:
            _logger.warning('Could not read Xero organisation: %s', exc)

    def action_test_connection(self):
        self.ensure_one()
        try:
            data = self._get_client().get('Organisation')
            org = (data.get('Organisations') or [{}])[0]
        except xc.XeroApiError as exc:
            self.write({'state': 'error', 'last_error': str(exc)})
            raise UserError(_('Connection failed: %s', exc)) from exc
        self.write({'state': 'connected', 'last_error': False,
                    'xero_base_currency': org.get('BaseCurrency')})
        return self._notify(_('Connected to "%(org)s" (%(cur)s, %(country)s).',
                              org=org.get('Name'), cur=org.get('BaseCurrency'),
                              country=org.get('CountryCode')))

    def action_disconnect(self):
        for rec in self:
            inst = rec.sudo()
            if inst.refresh_token and inst.client_id:
                xc.revoke_token(inst.client_id, inst.client_secret, inst.refresh_token)
            inst.write({'access_token': False, 'refresh_token': False, 'token_expires_at': 0,
                        'state': 'draft', 'tenant_id': False, 'tenant_name': False})
            inst.tenant_ids.unlink()
        return True

    def action_reload_tenants(self):
        self.ensure_one()
        self._load_tenants()
        return True

    # ------------------------------------------------------------- helpers
    def _notify(self, message, title=None, kind='success', sticky=False):
        return {
            'type': 'ir.actions.client', 'tag': 'display_notification',
            'params': {'title': title or _('Xero'), 'message': message, 'type': kind,
                       'sticky': sticky, 'next': {'type': 'ir.actions.client', 'tag': 'soft_reload'}},
        }

    def _check_connected(self):
        for rec in self:
            if rec.state != 'connected' or not rec.tenant_id:
                raise UserError(_('Xero connection "%s" is not connected.', rec.name))

    def _action_open(self, model, name, domain=None, view_mode='list,form'):
        return {'type': 'ir.actions.act_window', 'name': name, 'res_model': model,
                'view_mode': view_mode, 'domain': domain or [], 'context': {'create': False}}

    def action_view_partners(self):
        ids = self.env['xero.record.map'].search([('instance_id', '=', self.id), ('res_model', '=', 'res.partner')]).mapped('res_id')
        return self._action_open('res.partner', _('Xero Contacts'), [('id', 'in', ids)])

    def action_view_products(self):
        ids = self.env['xero.record.map'].search([('instance_id', '=', self.id), ('res_model', '=', 'product.product')]).mapped('res_id')
        return self._action_open('product.product', _('Xero Items'), [('id', 'in', ids)])

    def action_view_invoices(self):
        ids = self.env['xero.record.map'].search([('instance_id', '=', self.id), ('res_model', '=', 'account.move')]).mapped('res_id')
        return self._action_open('account.move', _('Xero Documents'), [('id', 'in', ids)])

    def action_view_payments(self):
        ids = self.env['xero.record.map'].search([('instance_id', '=', self.id), ('res_model', '=', 'account.payment')]).mapped('res_id')
        return self._action_open('account.payment', _('Xero Payments'), [('id', 'in', ids)])

    def action_view_logs(self):
        action = self._action_open('xero.sync.log', _('Sync Logs'), [('instance_id', '=', self.id)])
        action['view_mode'] = 'list,form'
        return action

    def action_view_errors(self):
        action = self.action_view_logs()
        action['domain'] = [('instance_id', '=', self.id), ('status', '=', 'error')]
        return action

    def action_open_sync_wizard(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window', 'name': _('Synchronise with Xero'),
            'res_model': 'xero.sync.wizard', 'view_mode': 'form', 'target': 'new',
            'context': {'default_instance_id': self.id},
        }

    # ------------------------------------------------------------- cron
    @api.model
    def _cron_auto_sync(self):
        now = fields.Datetime.now()
        instances = self.search([('auto_sync', '=', True), ('state', '=', 'connected'),
                                 '|', ('next_sync_at', '=', False), ('next_sync_at', '<=', now)])
        for inst in instances:
            inst.next_sync_at = now + timedelta(minutes=max(inst.sync_interval, 5))
            try:
                with self.env.cr.savepoint():
                    inst.with_company(inst.company_id).action_sync_all()
            except Exception as exc:  # keep the cron alive for other instances
                _logger.exception('Xero auto-sync failed for %s', inst.name)
                inst.write({'last_error': str(exc)})
                self.env['xero.sync.log'].create({
                    'instance_id': inst.id, 'operation': 'Scheduled sync',
                    'direction': 'import', 'status': 'error', 'message': str(exc)})
            if not self.env.context.get('xero_no_commit'):
                self.env.cr.commit()

    @api.model
    def _cron_refresh_tokens(self):
        """Refresh tokens weekly so a connection never reaches Xero's
        60-day refresh-token expiry when nothing is being synced."""
        for inst in self.search([('state', '=', 'connected')]):
            try:
                inst._get_client()._access_token(force_refresh=True)
            except xc.XeroAuthError as exc:
                # Authorisation revoked or expired: the user has to reconnect
                inst.write({'state': 'error', 'last_error': str(exc)})
            except xc.XeroApiError as exc:
                # Temporary problem (network, Xero outage): retry next run
                _logger.warning('Xero token refresh for %s failed: %s', inst.name, exc)
                inst.write({'last_error': str(exc)})


class XeroTenant(models.Model):
    _name = 'xero.tenant'
    _description = 'Authorised Xero Organisation'

    instance_id = fields.Many2one('xero.instance', required=True, ondelete='cascade')
    tenant_id = fields.Char(required=True)
    connection_id = fields.Char()
    name = fields.Char(required=True)
    is_selected = fields.Boolean(compute='_compute_is_selected')

    @api.depends('instance_id.tenant_id')
    def _compute_is_selected(self):
        for rec in self:
            rec.is_selected = rec.tenant_id == rec.instance_id.tenant_id

    def action_select(self):
        self.ensure_one()
        inst = self.instance_id
        inst.write({'tenant_id': self.tenant_id, 'tenant_name': self.name, 'state': 'connected',
                    'last_error': False, 'connected_on': fields.Datetime.now()})
        inst._after_tenant_selected()
        return True
