# -*- coding: utf-8 -*-
import logging
import secrets
from datetime import datetime, timedelta, timezone

from odoo import _, api, fields, models
from odoo.exceptions import UserError

from .meta_api import MetaApiError, MetaGraphClient

_logger = logging.getLogger(__name__)

WEBHOOK_ROUTE = '/zivoit/meta/webhook'


def _new_verify_token():
    return 'zivo_%s' % secrets.token_urlsafe(24)


class ZivoitMetaAccount(models.Model):
    _name = 'zivoit.meta.account'
    _description = 'Meta Lead Ads Connection'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _order = 'sequence, id'

    # ------------------------------------------------------------ identity
    name = fields.Char(required=True, tracking=True, default=lambda self: _('Meta Business'))
    sequence = fields.Integer(default=10)
    active = fields.Boolean(default=True, tracking=True)
    company_id = fields.Many2one('res.company', required=True, default=lambda self: self.env.company,
                                 tracking=True)
    color = fields.Integer()
    state = fields.Selection([
        ('draft', 'Not Connected'),
        ('connected', 'Connected'),
        ('error', 'Error'),
    ], default='draft', required=True, tracking=True, copy=False)
    status_message = fields.Char(readonly=True, copy=False)

    # ------------------------------------------------------- credentials
    app_id = fields.Char('Meta App ID', tracking=True, groups='zivoit_meta_leads.group_meta_manager')
    app_secret = fields.Char('App Secret', copy=False, groups='zivoit_meta_leads.group_meta_manager')
    access_token = fields.Char(
        'Access Token', copy=False, groups='zivoit_meta_leads.group_meta_manager',
        help='A long-lived User token or (recommended) a System User token with the permissions '
             'leads_retrieval, pages_show_list, pages_read_engagement, pages_manage_metadata '
             'and ads_read.')
    token_expires_at = fields.Datetime('Token Expires', readonly=True, copy=False)
    token_never_expires = fields.Boolean(readonly=True, copy=False)
    token_scopes = fields.Char('Granted Permissions', readonly=True, copy=False)
    token_owner = fields.Char('Connected As', readonly=True, copy=False)
    token_days_left = fields.Integer(compute='_compute_token_days_left')
    graph_version = fields.Char('Graph API Version', default='v24.0', required=True,
                                help='Graph API version used for every call, e.g. v24.0.')
    use_appsecret_proof = fields.Boolean(
        'Use appsecret_proof', default=True,
        help='Signs every API call with an HMAC of the token, as recommended by Meta.')
    verify_token = fields.Char(
        'Webhook Verify Token', default=lambda self: _new_verify_token(), copy=False, required=True,
        groups='zivoit_meta_leads.group_meta_manager')
    webhook_url = fields.Char('Callback URL', compute='_compute_webhook_url')

    # -------------------------------------------------------------- sync
    sync_mode = fields.Selection([
        ('webhook', 'Real-time Webhook'),
        ('polling', 'Scheduled Polling'),
        ('both', 'Webhook + Polling safety net'),
    ], default='both', required=True, tracking=True)
    process_instantly = fields.Boolean(
        'Process Instantly', default=True,
        help='Create the CRM lead inside the webhook request. When disabled, events are queued '
             'and processed by the scheduler within a minute.')
    first_poll_days = fields.Integer('Initial Poll Window (days)', default=1)
    last_poll_at = fields.Datetime(readonly=True, copy=False)
    max_attempts = fields.Integer('Max Retry Attempts', default=6)
    retention_days = fields.Integer(
        'Purge Raw Payload After (days)', default=90,
        help='Raw Meta payloads of processed leads are cleared after this many days (0 = keep).')

    # ------------------------------------------------------ CRM defaults
    lead_type = fields.Selection([('lead', 'Lead'), ('opportunity', 'Opportunity')],
                                 default='opportunity', required=True)
    lead_name_template = fields.Char(
        'Lead Title', default='{form} - {name}', required=True,
        help='Placeholders: {name} {email} {phone} {form} {campaign} {ad} {platform} {page}')
    team_id = fields.Many2one('crm.team', 'Default Sales Team', check_company=True)
    user_id = fields.Many2one('res.users', 'Default Salesperson',
                              domain="[('share', '=', False)]")
    tag_ids = fields.Many2many('crm.tag', 'zivoit_meta_account_tag_rel', string='Default Tags')
    medium_id = fields.Many2one('utm.medium', 'UTM Medium',
                                default=lambda self: self.env.ref('zivoit_meta_leads.utm_medium_paid_social',
                                                                  raise_if_not_found=False))
    create_partner = fields.Boolean('Create / Link Contact', default=True)
    duplicate_policy = fields.Selection([
        ('merge', 'Merge into existing lead'),
        ('create', 'Create new lead and tag it'),
        ('skip', 'Skip and log only'),
    ], default='merge', required=True,
        help='Merge: the new answers are posted on the open lead with the same email or phone, '
             'empty fields are completed and a follow-up activity is scheduled.')
    duplicate_window_days = fields.Integer(
        'Duplicate Window (days)', default=60,
        help='Only open leads created in this window are considered duplicates (0 = no limit).')
    duplicate_tag_id = fields.Many2one('crm.tag', 'Duplicate Tag')
    activity_type_id = fields.Many2one('mail.activity.type', 'Follow-up Activity',
                                       default=lambda self: self.env.ref('mail.mail_activity_data_call',
                                                                         raise_if_not_found=False))
    activity_summary = fields.Char(default='Call the new Meta lead')
    notify_salesperson = fields.Boolean('Notify Salesperson', default=True)

    # --------------------------------------------------- Conversions API
    capi_enabled = fields.Boolean('Conversions API for CRM', tracking=True)
    capi_dataset_id = fields.Char('Dataset (Pixel) ID')
    capi_access_token = fields.Char('CAPI Access Token', copy=False,
                                    groups='zivoit_meta_leads.group_meta_manager')
    capi_test_event_code = fields.Char('Test Event Code')
    capi_send_user_data = fields.Boolean(
        'Send Hashed Email / Phone', default=True,
        help='Adds SHA-256 hashed email and phone to improve match quality.')
    capi_mapping_ids = fields.One2many('zivoit.meta.capi.mapping', 'account_id', 'Stage Events')

    # ---------------------------------------------------------- relations
    page_ids = fields.One2many('zivoit.meta.page', 'account_id', 'Pages')
    form_ids = fields.One2many('zivoit.meta.form', 'account_id', 'Lead Forms')
    rule_ids = fields.One2many('zivoit.meta.routing.rule', 'account_id', 'Routing Rules')
    log_ids = fields.One2many('zivoit.meta.lead.log', 'account_id', 'Lead Events')

    page_count = fields.Integer(compute='_compute_counts')
    form_count = fields.Integer(compute='_compute_counts')
    lead_count = fields.Integer(compute='_compute_counts')
    failed_count = fields.Integer(compute='_compute_counts')
    log_count = fields.Integer(compute='_compute_counts')

    _verify_token_unique = models.Constraint('UNIQUE(verify_token)', 'The verify token must be unique.')

    # ============================================================ computes
    @api.depends_context('uid')
    def _compute_webhook_url(self):
        base = self.env['ir.config_parameter'].sudo().get_param('web.base.url', '')
        for rec in self:
            rec.webhook_url = '%s%s' % (base.rstrip('/'), WEBHOOK_ROUTE)

    @api.depends('token_expires_at', 'token_never_expires')
    def _compute_token_days_left(self):
        now = fields.Datetime.now()
        for rec in self:
            if rec.token_never_expires or not rec.token_expires_at:
                rec.token_days_left = 0
            else:
                rec.token_days_left = max((rec.token_expires_at - now).days, 0)

    def _compute_counts(self):
        Log = self.env['zivoit.meta.lead.log']
        data = {}
        if self.ids:
            for account, state, count in Log._read_group(
                    [('account_id', 'in', self.ids)], ['account_id', 'state'], ['__count']):
                data.setdefault(account.id, {})[state] = count
        for rec in self:
            states = data.get(rec.id, {})
            rec.page_count = len(rec.page_ids)
            rec.form_count = len(rec.form_ids)
            rec.lead_count = states.get('done', 0) + states.get('merged', 0)
            rec.failed_count = states.get('failed', 0)
            rec.log_count = sum(states.values())

    # ============================================================= helpers
    def _client(self):
        self.ensure_one()
        acc = self.sudo()
        return MetaGraphClient(version=acc.graph_version, app_id=acc.app_id, app_secret=acc.app_secret,
                               use_appsecret_proof=acc.use_appsecret_proof)

    def _require_credentials(self):
        for acc in self.sudo():
            if not (acc.app_id and acc.app_secret and acc.access_token):
                raise UserError(_('Please fill in the App ID, App Secret and Access Token of "%s".', acc.name))

    def _set_error(self, message):
        self.sudo().write({'state': 'error', 'status_message': message[:250]})

    def _notify(self, title, message, kind='success', sticky=False, reload=False):
        action = {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {'title': title, 'message': message, 'type': kind, 'sticky': sticky},
        }
        if reload:
            action['params']['next'] = {'type': 'ir.actions.client', 'tag': 'soft_reload'}
        return action

    # ============================================================= buttons
    def action_regenerate_verify_token(self):
        for rec in self:
            rec.verify_token = _new_verify_token()

    def action_test_connection(self):
        self.ensure_one()
        self._require_credentials()
        client = self._client()
        acc = self.sudo()
        try:
            me = client.me(acc.access_token)
            info = client.debug_token(acc.access_token)
        except MetaApiError as e:
            self._set_error(str(e))
            self.message_post(body=_('Connection test failed: %s', e))
            return self._notify(_('Connection failed'), str(e), 'danger', sticky=True)
        self._apply_token_info(info, owner=me.get('name'))
        if not info.get('is_valid', True):
            self._set_error(_('Meta reports this token as invalid.'))
            return self._notify(_('Invalid token'), self.status_message, 'danger', sticky=True)
        self.write({'state': 'connected', 'status_message': _('Connected as %s', me.get('name') or me.get('id'))})
        return self._notify(_('Connected'), self.status_message, reload=True)

    def _apply_token_info(self, info, owner=None):
        vals = {'token_scopes': ', '.join(info.get('scopes') or [])}
        expires = info.get('expires_at') or info.get('data_access_expires_at')
        if info.get('expires_at') == 0:
            vals.update(token_never_expires=True, token_expires_at=False)
        elif expires:
            vals.update(token_never_expires=False,
                        token_expires_at=datetime.fromtimestamp(int(expires), tz=timezone.utc).replace(tzinfo=None))
        if owner:
            vals['token_owner'] = owner
        self.sudo().write(vals)

    def action_exchange_token(self):
        """Swap a short-lived user token for a 60-day token."""
        self.ensure_one()
        self._require_credentials()
        try:
            res = self._client().exchange_long_lived(self.sudo().access_token)
        except MetaApiError as e:
            return self._notify(_('Exchange failed'), str(e), 'danger', sticky=True)
        vals = {'access_token': res.get('access_token')}
        if res.get('expires_in'):
            vals['token_expires_at'] = fields.Datetime.now() + timedelta(seconds=int(res['expires_in']))
            vals['token_never_expires'] = False
        self.sudo().write(vals)
        self.message_post(body=_('Access token exchanged for a long-lived token.'))
        return self._notify(_('Token extended'), _('A long-lived token is now stored.'), reload=True)

    def action_fetch_pages(self):
        """Discover every Page the token manages, store page tokens and fetch their forms."""
        self.ensure_one()
        self._require_credentials()
        client = self._client()
        Page = self.env['zivoit.meta.page'].sudo()
        try:
            pages = client.list_pages(self.sudo().access_token)
        except MetaApiError as e:
            self._set_error(str(e))
            return self._notify(_('Could not load Pages'), str(e), 'danger', sticky=True)
        created = 0
        for p in pages:
            page = Page.with_context(active_test=False).search(
                [('account_id', '=', self.id), ('page_id', '=', p['id'])], limit=1)
            vals = {'name': p.get('name') or p['id'], 'page_access_token': p.get('access_token'),
                    'category': p.get('category')}
            if page:
                page.write(vals)
            else:
                Page.create(dict(vals, account_id=self.id, page_id=p['id']))
                created += 1
        forms = self.page_ids.filtered('active')._fetch_forms(raise_on_error=False)
        self.write({'state': 'connected', 'status_message': _('%(p)s page(s), %(f)s form(s) synchronised',
                                                               p=len(pages), f=forms)})
        return self._notify(_('Pages synchronised'),
                            _('%(p)s page(s) found (%(n)s new), %(f)s lead form(s) loaded.',
                              p=len(pages), n=created, f=forms), reload=True)

    def action_fetch_forms(self):
        self.ensure_one()
        count = self.page_ids.filtered('active')._fetch_forms()
        return self._notify(_('Forms synchronised'), _('%s lead form(s) loaded.', count), reload=True)

    def action_subscribe_pages(self):
        self.ensure_one()
        done = self.page_ids.filtered('active').action_subscribe(notify=False)
        return self._notify(_('Webhook subscription'),
                            _('%s page(s) subscribed to the leadgen webhook.', done), reload=True)

    def action_poll_now(self):
        self.ensure_one()
        count = self._poll_leads()
        return self._notify(_('Polling finished'), _('%s new lead event(s) imported.', count), reload=True)

    def action_open_logs(self):
        self.ensure_one()
        action = self.env['ir.actions.act_window']._for_xml_id('zivoit_meta_leads.action_meta_lead_log')
        action['domain'] = [('account_id', '=', self.id)]
        action['context'] = {'default_account_id': self.id}
        return action

    def action_open_failed(self):
        action = self.action_open_logs()
        action['domain'] = [('account_id', '=', self.id), ('state', '=', 'failed')]
        return action

    def action_open_pages(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window', 'name': _('Pages'), 'res_model': 'zivoit.meta.page',
            'view_mode': 'list,form', 'domain': [('account_id', '=', self.id)],
            'context': {'default_account_id': self.id},
        }

    def action_open_forms(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window', 'name': _('Lead Forms'), 'res_model': 'zivoit.meta.form',
            'view_mode': 'list,form', 'domain': [('account_id', '=', self.id)],
        }

    def action_open_leads(self):
        self.ensure_one()
        action = self.env['ir.actions.act_window']._for_xml_id('crm.crm_lead_all_leads')
        action.update({'domain': [('meta_account_id', '=', self.id)], 'context': {},
                       'view_mode': 'list,kanban,form'})
        action.pop('views', None)
        return action

    # ============================================================= polling
    def _poll_leads(self):
        """Pull new leads of every active form. Returns number of new events."""
        Log = self.env['zivoit.meta.lead.log']
        total = 0
        for acc in self:
            client = acc._client()
            for form in acc.form_ids.filtered(lambda f: f.active and f.sync_enabled and f.page_id.active):
                token = form.page_id._get_token()
                since = form.last_poll_ts or int(
                    (fields.Datetime.now() - timedelta(days=max(acc.first_poll_days, 0))).timestamp())
                newest = since
                try:
                    for lead in client.list_form_leads(form.form_id, token, since_ts=since):
                        log, created = Log._ingest(acc, lead, source='poll', page=form.page_id, form=form)
                        total += int(created)
                        ts = Log._parse_meta_time(lead.get('created_time'))
                        if ts:
                            newest = max(newest, int(ts.timestamp()))
                except MetaApiError as e:
                    _logger.warning('Meta polling failed for form %s: %s', form.form_id, e)
                    form.sudo().last_error = str(e)[:250]
                    if not e.retryable:
                        acc._set_error(str(e))
                    continue
                form.sudo().write({'last_poll_ts': newest, 'last_error': False})
            acc.sudo().last_poll_at = fields.Datetime.now()
        return total

    # =============================================================== crons
    @api.model
    def _cron_poll_leads(self):
        accounts = self.sudo().search([('state', '=', 'connected'), ('sync_mode', 'in', ('polling', 'both'))])
        for acc in accounts:
            try:
                with self.env.cr.savepoint():
                    acc._poll_leads()
            except Exception:  # noqa: BLE001 - one account must not block the others
                _logger.exception('Meta polling crashed for account %s', acc.id)
        self.env['zivoit.meta.lead.log']._cron_process_queue()

    @api.model
    def _cron_check_tokens(self):
        for acc in self.sudo().search([('state', '!=', 'draft')]):
            if not (acc.app_id and acc.app_secret and acc.access_token):
                continue
            try:
                info = acc._client().debug_token(acc.access_token)
            except MetaApiError as e:
                acc._set_error(str(e))
                continue
            acc._apply_token_info(info)
            if not info.get('is_valid', True):
                acc._set_error(_('Access token is no longer valid. Generate a new token.'))
                acc._schedule_admin_activity(_('Meta token invalid'),
                                             _('The Meta access token of %s is invalid.', acc.name))
            elif acc.token_expires_at and acc.token_days_left <= 7:
                acc._schedule_admin_activity(
                    _('Meta token expires soon'),
                    _('The Meta access token of %(n)s expires in %(d)s day(s).', n=acc.name, d=acc.token_days_left))

    def _schedule_admin_activity(self, summary, note):
        self.ensure_one()
        todo = self.env.ref('mail.mail_activity_data_todo', raise_if_not_found=False)
        user = self.env.ref('base.user_admin', raise_if_not_found=False) or self.env.user
        if todo and not self.activity_ids.filtered(lambda a: a.summary == summary):
            self.activity_schedule(activity_type_id=todo.id, summary=summary, note=note, user_id=user.id)
        self.message_post(body=note)

    # ============================================================ dashboard
    @api.model
    def get_dashboard_data(self, days=30):
        days = int(days) if days else 30
        Log = self.env['zivoit.meta.lead.log']
        Lead = self.env['crm.lead'].with_context(active_test=False)
        now = fields.Datetime.now()
        start = now - timedelta(days=days)
        today = fields.Datetime.to_datetime(fields.Date.context_today(self))
        company_ids = self.env.companies.ids
        base = [('company_id', 'in', company_ids)]
        period = base + [('create_date', '>=', start)]

        counts = dict(Log._read_group(period, ['state'], ['__count']))
        received = sum(counts.values())
        done = counts.get('done', 0) + counts.get('merged', 0)
        failed = counts.get('failed', 0)
        handled = done + failed
        today_count = Log.search_count(base + [('create_date', '>=', today), ('state', 'in', ('done', 'merged'))])

        lead_domain = [('meta_leadgen_id', '!=', False), ('company_id', 'in', company_ids),
                       ('create_date', '>=', start)]
        leads = Lead.search(lead_domain)
        won = leads.filtered(lambda l: l.stage_id.is_won)
        delays = [l.meta_response_seconds for l in leads if l.meta_response_seconds]
        avg_delay = round(sum(delays) / len(delays)) if delays else 0

        # Leads per day (oldest -> newest)
        per_day = {}
        for day, count in Log._read_group(period + [('state', 'in', ('done', 'merged'))],
                                          ['create_date:day'], ['__count']):
            per_day[fields.Date.to_string(day)] = count
        series = []
        for i in range(min(days, 30) - 1, -1, -1):
            d = fields.Date.to_string((now - timedelta(days=i)).date())
            series.append({'date': d, 'label': d[5:], 'count': per_day.get(d, 0)})

        def top(groupby, limit=6):
            rows = Log._read_group(period + [('state', 'in', ('done', 'merged')), (groupby, '!=', False)],
                                   [groupby], ['__count'], order='__count desc', limit=limit)
            out = []
            for key, count in rows:
                label = key.display_name if hasattr(key, 'display_name') else key
                out.append({'name': label, 'count': count, 'id': key.id if hasattr(key, 'id') else False})
            return out

        platform = dict(Log._read_group(period + [('state', 'in', ('done', 'merged'))], ['platform'], ['__count']))
        accounts = self.search([('company_id', 'in', company_ids)])
        recent = Log.search(base, limit=6, order='create_date desc')
        return {
            'days': days,
            'kpi': {
                'received': received,
                'created': done,
                'today': today_count,
                'failed': failed,
                'duplicates': counts.get('duplicate', 0) + counts.get('merged', 0),
                'success_rate': round(done * 100.0 / handled, 1) if handled else 100.0,
                'avg_response': avg_delay,
                'won': len(won),
                'won_revenue': sum(won.mapped('expected_revenue')),
                'conversion': round(len(won) * 100.0 / len(leads), 1) if leads else 0.0,
                'currency': self.env.company.currency_id.symbol or '',
            },
            'series': series,
            'max_day': max([s['count'] for s in series] or [0]),
            'forms': top('form_id'),
            'campaigns': top('campaign_name'),
            'platforms': [
                {'key': 'fb', 'name': 'Facebook', 'count': platform.get('fb', 0)},
                {'key': 'ig', 'name': 'Instagram', 'count': platform.get('ig', 0)},
                {'key': 'other', 'name': 'Other', 'count': sum(v for k, v in platform.items() if k not in ('fb', 'ig'))},
            ],
            'accounts': [{
                'id': a.id, 'name': a.name, 'state': a.state, 'mode': dict(a._fields['sync_mode'].selection).get(a.sync_mode),
                'days_left': a.token_days_left, 'never': a.token_never_expires,
                'forms': a.form_count, 'leads': a.lead_count, 'failed': a.failed_count,
            } for a in accounts],
            'recent': [{
                'id': r.id, 'name': r.contact_display or r.leadgen_id, 'form': r.form_id.name or '',
                'state': r.state, 'platform': r.platform or '', 'source': r.source,
                'date': fields.Datetime.context_timestamp(self, r.create_date).strftime('%d %b %Y, %H:%M'), 'lead_id': r.lead_id.id,
            } for r in recent],
        }
