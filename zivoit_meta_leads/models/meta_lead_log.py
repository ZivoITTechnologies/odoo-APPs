# -*- coding: utf-8 -*-
import json
import logging
from datetime import datetime, timedelta, timezone

from markupsafe import Markup, escape

from odoo import _, api, fields, models, tools
from odoo.fields import Domain

from .meta_api import MetaApiError

_logger = logging.getLogger(__name__)

PLATFORM_MAP = {'fb': 'fb', 'facebook': 'fb', 'ig': 'ig', 'instagram': 'ig'}
MERGE_FIELDS = ('contact_name', 'partner_name', 'email_from', 'phone', 'function', 'street', 'city',
                'zip', 'country_id', 'state_id', 'website')


class ZivoitMetaLeadLog(models.Model):
    _name = 'zivoit.meta.lead.log'
    _description = 'Meta Lead Event'
    _order = 'create_date desc, id desc'
    _rec_name = 'leadgen_id'

    account_id = fields.Many2one('zivoit.meta.account', 'Connection', required=True, ondelete='cascade',
                                 index=True)
    company_id = fields.Many2one(related='account_id.company_id', store=True, index=True)
    leadgen_id = fields.Char('Meta Lead ID', required=True, index=True)
    source = fields.Selection([
        ('webhook', 'Webhook'), ('poll', 'Polling'), ('backfill', 'Backfill'),
        ('simulate', 'Test Lead'), ('manual', 'Manual'),
    ], required=True, default='webhook', index=True)
    state = fields.Selection([
        ('pending', 'Queued'),
        ('done', 'Lead Created'),
        ('merged', 'Merged'),
        ('duplicate', 'Duplicate Skipped'),
        ('skipped', 'Ignored'),
        ('failed', 'Failed'),
    ], default='pending', required=True, index=True)

    page_ref = fields.Char('Page ID')
    page_id = fields.Many2one('zivoit.meta.page', 'Page', ondelete='set null')
    form_ref = fields.Char('Form ID')
    form_id = fields.Many2one('zivoit.meta.form', 'Form', ondelete='set null', index=True)
    ad_id = fields.Char('Ad ID')
    ad_name = fields.Char('Ad')
    adset_id = fields.Char('Ad Set ID')
    adset_name = fields.Char('Ad Set')
    campaign_ref = fields.Char('Campaign ID')
    campaign_name = fields.Char('Campaign', index=True)
    platform = fields.Selection([('fb', 'Facebook'), ('ig', 'Instagram'), ('other', 'Other')])
    is_organic = fields.Boolean('Organic')
    is_test = fields.Boolean('Test Lead')
    meta_created_time = fields.Datetime('Submitted on Meta')

    contact_display = fields.Char('Contact')
    email = fields.Char()
    phone = fields.Char()
    lead_data = fields.Text('Lead Data (JSON)')
    raw_payload = fields.Text('Webhook Payload (JSON)')

    lead_id = fields.Many2one('crm.lead', 'CRM Lead', ondelete='set null', index=True)
    rule_id = fields.Many2one('zivoit.meta.routing.rule', 'Routing Rule', ondelete='set null')
    attempts = fields.Integer(readonly=True)
    next_retry_at = fields.Datetime('Next Retry', readonly=True)
    error = fields.Text(readonly=True)
    processed_at = fields.Datetime(readonly=True)
    response_seconds = fields.Integer('Speed to Lead (s)', readonly=True)
    answers_html = fields.Html(compute='_compute_answers_html', sanitize=True)

    _account_leadgen_unique = models.Constraint('UNIQUE(account_id, leadgen_id)',
                                                'This Meta lead was already received.')

    # ================================================================ utils
    @api.model
    def _parse_meta_time(self, value):
        if not value:
            return False
        try:
            if isinstance(value, (int, float)) or str(value).isdigit():
                return datetime.fromtimestamp(int(value), tz=timezone.utc).replace(tzinfo=None)
            value = str(value).replace('Z', '+0000')
            if len(value) > 6 and value[-3] == ':':  # +00:00 -> +0000
                value = value[:-3] + value[-2:]
            return datetime.strptime(value, '%Y-%m-%dT%H:%M:%S%z').astimezone(timezone.utc).replace(tzinfo=None)
        except (ValueError, TypeError, OverflowError):
            return False

    @api.model
    def _parse_answers(self, lead_data):
        answers = {}
        for item in lead_data.get('field_data') or []:
            values = item.get('values') or []
            answers[item.get('name')] = ', '.join(str(v) for v in values if v not in (None, ''))
        return answers

    def _get_answers(self):
        self.ensure_one()
        try:
            return self._parse_answers(json.loads(self.lead_data or '{}'))
        except ValueError:
            return {}

    @api.depends('lead_data', 'form_id.mapping_ids')
    def _compute_answers_html(self):
        for log in self:
            log.answers_html = log._answers_table(log._get_answers(), log.form_id)

    @api.model
    def _answers_table(self, answers, form=None, only_keys=None):
        if not answers:
            return False
        labels = {}
        if form:
            labels = {m.meta_key: m.meta_label or m.meta_key for m in form.mapping_ids}
        rows = Markup('')
        for key, value in answers.items():
            if only_keys is not None and key not in only_keys:
                continue
            label = labels.get(key) or key.replace('_', ' ').capitalize()
            rows += Markup('<tr><td style="padding:4px 10px;font-weight:600;color:#1e3a5f;">%s</td>'
                           '<td style="padding:4px 10px;">%s</td></tr>') % (label, value)
        if not rows:
            return False
        return Markup('<table class="table table-sm table-bordered o_meta_answers" style="margin:0">'
                      '<tbody>%s</tbody></table>') % rows

    # ============================================================== ingest
    @api.model
    def _ingest(self, account, data, source='webhook', page=None, form=None, raw=None, is_test=False):
        """Store an event (webhook change value or full lead). Returns (log, created)."""
        leadgen_id = str(data.get('leadgen_id') or data.get('id') or '')
        if not leadgen_id:
            return self.browse(), False
        has_full = bool(data.get('field_data'))
        existing = self.sudo().search([('account_id', '=', account.id), ('leadgen_id', '=', leadgen_id)], limit=1)
        if existing:
            if has_full and not existing.lead_data:
                existing.lead_data = json.dumps(data)
            return existing, False
        page_ref = str(data.get('page_id') or (page.page_id if page else '') or '')
        form_ref = str(data.get('form_id') or (form.form_id if form else '') or '')
        if not page and page_ref:
            page = self.env['zivoit.meta.page'].sudo().search(
                [('account_id', '=', account.id), ('page_id', '=', page_ref)], limit=1)
        if not form and form_ref:
            form = self.env['zivoit.meta.form'].sudo().search(
                [('account_id', '=', account.id), ('form_id', '=', form_ref)], limit=1)
        vals = {
            'account_id': account.id, 'leadgen_id': leadgen_id, 'source': source,
            'page_ref': page_ref or False, 'page_id': page.id if page else False,
            'form_ref': form_ref or False, 'form_id': form.id if form else False,
            'ad_id': data.get('ad_id') or data.get('adgroup_id') or False,
            'meta_created_time': self._parse_meta_time(data.get('created_time')),
            'raw_payload': json.dumps(raw) if raw else False,
            'lead_data': json.dumps(data) if has_full else False,
            'is_test': is_test,
        }
        try:
            with self.env.cr.savepoint():
                log = self.sudo().create(vals)
        except Exception:  # noqa: BLE001 - concurrent insert of the same lead
            log = self.sudo().search([('account_id', '=', account.id), ('leadgen_id', '=', leadgen_id)], limit=1)
            return log, False
        return log, True

    @api.model
    def _ingest_webhook_entries(self, accounts, payload):
        """Turn a webhook payload into queued events. ``accounts`` are the signature-validated accounts."""
        logs = self.browse()
        Page = self.env['zivoit.meta.page'].sudo()
        for entry in payload.get('entry') or []:
            for change in entry.get('changes') or []:
                if change.get('field') != 'leadgen':
                    continue
                value = dict(change.get('value') or {})
                value.setdefault('page_id', entry.get('id'))
                page = Page.search([('account_id', 'in', accounts.ids), ('page_id', '=', str(value.get('page_id')))],
                                   limit=1)
                account = page.account_id or accounts[:1]
                log, created = self._ingest(account, value, source='webhook', page=page, raw=change)
                if log and created:
                    logs |= log
        return logs

    # ============================================================= process
    def _process(self):
        """Process events one by one; a failure never blocks the others."""
        for log in self.filtered(lambda l: l.state in ('pending', 'failed')):
            try:
                with self.env.cr.savepoint():
                    log._process_one()
            except Exception as e:  # noqa: BLE001
                _logger.warning('Meta lead %s failed: %s', log.leadgen_id, e, exc_info=not isinstance(e, MetaApiError))
                log._register_failure(e)
        return True

    def _register_failure(self, error):
        self.ensure_one()
        attempts = self.attempts + 1
        retryable = getattr(error, 'retryable', True)
        final = attempts >= max(self.account_id.max_attempts, 1) or not retryable
        self.sudo().write({
            'attempts': attempts,
            'error': str(error) or error.__class__.__name__,
            'state': 'failed' if final else 'pending',
            'next_retry_at': False if final else fields.Datetime.now() + timedelta(minutes=2 ** attempts),
        })

    def _fetch_lead_data(self):
        self.ensure_one()
        account = self.account_id.sudo()
        token = self.page_id._get_token() if self.page_id else account.access_token
        data = account._client().get_lead(self.leadgen_id, token)
        self.sudo().lead_data = json.dumps(data)
        return data

    def _resolve_form(self, data):
        self.ensure_one()
        Form = self.env['zivoit.meta.form'].sudo()
        form_ref = str(data.get('form_id') or self.form_ref or '')
        form = self.form_id
        if not form and form_ref:
            form = Form.with_context(active_test=False).search(
                [('account_id', '=', self.account_id.id), ('form_id', '=', form_ref)], limit=1)
            if not form:
                form = Form.create({'account_id': self.account_id.id, 'form_id': form_ref,
                                    'name': _('Form %s', form_ref), 'page_id': self.page_id.id})
        return form

    def _process_one(self):
        self.ensure_one()
        log = self.sudo()
        account = log.account_id.with_company(log.account_id.company_id)
        data = json.loads(log.lead_data) if log.lead_data else log._fetch_lead_data()
        answers = log._parse_answers(data)
        form = log._resolve_form(data)
        platform = PLATFORM_MAP.get((data.get('platform') or '').lower(), 'other' if data.get('platform') else False)
        name = answers.get('full_name') or ' '.join(
            filter(None, [answers.get('first_name'), answers.get('last_name')])) or False
        log.write({
            'form_id': form.id, 'form_ref': form.form_id,
            'ad_id': data.get('ad_id') or log.ad_id, 'ad_name': data.get('ad_name'),
            'adset_id': data.get('adset_id'), 'adset_name': data.get('adset_name'),
            'campaign_ref': data.get('campaign_id'), 'campaign_name': data.get('campaign_name'),
            'platform': platform or ('fb' if log.source != 'simulate' else False),
            'is_organic': bool(data.get('is_organic')),
            'meta_created_time': log._parse_meta_time(data.get('created_time')) or log.meta_created_time,
            'contact_display': name or answers.get('email') or answers.get('phone_number'),
            'email': answers.get('email') or answers.get('work_email'),
            'phone': answers.get('phone_number') or answers.get('phone'),
        })
        if form and (not form.sync_enabled or not form.active):
            log.write({'state': 'skipped', 'error': _('Import is disabled for form "%s".', form.name),
                       'processed_at': fields.Datetime.now()})
            return
        form._ensure_mapping_from_answers(answers)
        vals, note_keys = log._prepare_lead_vals(account, form, answers, data)
        ctx = {'form': form, 'platform': log.platform, 'campaign': log.campaign_name, 'answers': answers}
        rule, user = self.env['zivoit.meta.routing.rule'].sudo()._route(account, ctx)
        if rule:
            log.rule_id = rule.id
            if rule.team_id:
                vals['team_id'] = rule.team_id.id
                if not user:
                    vals.pop('user_id', None)
            if user:
                vals['user_id'] = user.id
            if rule.tag_ids:
                vals['tag_ids'] = [(4, t.id) for t in rule.tag_ids]
            if rule.priority:
                vals['priority'] = rule.priority

        duplicate = log._find_duplicate(account, vals)
        Lead = self.env['crm.lead'].sudo().with_company(account.company_id)
        if not account.notify_salesperson:
            Lead = Lead.with_context(mail_auto_subscribe_no_notify=True)
        answers_html = log._answers_table(answers, form)
        now = fields.Datetime.now()
        response = int((now - log.meta_created_time).total_seconds()) if (
            log.meta_created_time and log.source in ('webhook', 'poll', 'simulate')) else 0

        if duplicate and account.duplicate_policy in ('merge', 'skip'):
            update = {k: v for k, v in vals.items() if k in MERGE_FIELDS and v and not duplicate[k]}
            if account.duplicate_policy == 'merge' and update:
                duplicate.write(update)
            body = Markup('<p><b>%s</b> %s</p>%s') % (
                _('New Meta form submission'),
                _('(%(form)s, lead %(id)s)', form=form.name or '-', id=log.leadgen_id),
                answers_html or '')
            duplicate.message_post(body=body, message_type='comment', subtype_xmlid='mail.mt_note')
            if account.duplicate_policy == 'merge':
                log._schedule_followup(account, duplicate, _('Returning Meta lead - follow up'))
            log.write({'state': 'merged' if account.duplicate_policy == 'merge' else 'duplicate',
                       'lead_id': duplicate.id, 'processed_at': now, 'error': False})
            form.sudo().last_lead_at = now
            return

        vals.update({
            'meta_leadgen_id': log.leadgen_id, 'meta_account_id': account.id, 'meta_log_id': log.id,
            'meta_form_id': form.id, 'meta_page_id': log.page_id.id or form.page_id.id,
            'meta_platform': log.platform, 'meta_is_organic': log.is_organic,
            'meta_campaign_name': log.campaign_name, 'meta_adset_name': log.adset_name,
            'meta_ad_name': log.ad_name, 'meta_ad_id': log.ad_id, 'meta_created_time': log.meta_created_time,
            'meta_answers_html': answers_html, 'meta_response_seconds': response,
        })
        if note_keys:
            extra = log._answers_table(answers, form, only_keys=set(note_keys))
            if extra:
                vals['description'] = Markup('<p><b>%s</b></p>%s') % (_('Meta form answers'), extra)
        if duplicate:  # policy == create
            tag = account.duplicate_tag_id or self.env.ref('zivoit_meta_leads.crm_tag_meta_duplicate',
                                                           raise_if_not_found=False)
            if tag:
                vals.setdefault('tag_ids', []).append((4, tag.id))
        lead = Lead.create(vals)
        if account.create_partner and not lead.partner_id and (lead.email_from or lead.phone):
            lead._handle_partner_assignment(create_missing=True)
        intro = _('Lead received from Meta Lead Ads%(test)s via %(src)s.',
                  test=_(' (test lead)') if log.is_test else '',
                  src=dict(self._fields['source'].selection)[log.source])
        details = [(_('Form'), form.name), (_('Campaign'), log.campaign_name), (_('Ad set'), log.adset_name),
                   (_('Ad'), log.ad_name),
                   (_('Platform'), dict(self._fields['platform'].selection).get(log.platform)),
                   (_('Rule'), rule.name if rule else False),
                   (_('Duplicate of'), duplicate.display_name if duplicate else False)]
        items = Markup('').join(Markup('<li>%s: <b>%s</b></li>') % (k, v) for k, v in details if v)
        lead.message_post(body=Markup('<p>%s</p><ul>%s</ul>') % (intro, items),
                          message_type='comment', subtype_xmlid='mail.mt_note')
        log._schedule_followup(account, lead, account.activity_summary)
        log.write({'state': 'done', 'lead_id': lead.id, 'processed_at': now, 'error': False,
                   'response_seconds': response})
        form.sudo().last_lead_at = now

    def _schedule_followup(self, account, lead, summary):
        if not account.activity_type_id:
            return
        user = lead.user_id or lead.team_id.user_id
        if not user:
            return
        lead.activity_schedule(activity_type_id=account.activity_type_id.id, summary=summary or '',
                               user_id=user.id, date_deadline=fields.Date.context_today(lead))

    def _prepare_lead_vals(self, account, form, answers, data):
        self.ensure_one()
        Mapping = self.env['zivoit.meta.field.mapping']
        vals, first, last, note_keys = {}, '', '', []
        mapped_keys = set()
        for line in form.mapping_ids:
            mapped_keys.add(line.meta_key)
            raw = answers.get(line.meta_key)
            if raw in (None, ''):
                continue
            if line.target == 'ignore':
                continue
            if line.target == 'first_name':
                first = raw
            elif line.target == 'last_name':
                last = raw
            elif line.target == 'field' and line.field_id:
                value = Mapping._convert_value(line.field_id, raw, vals)
                if value is None:
                    note_keys.append(line.meta_key)
                    continue
                fname = line.field_id.name
                if fname in vals and line.field_id.ttype in ('char', 'text') and vals[fname]:
                    vals[fname] = '%s %s' % (vals[fname], value)
                else:
                    vals[fname] = value
            else:
                note_keys.append(line.meta_key)
        note_keys += [k for k in answers if k not in mapped_keys]
        if (first or last) and not vals.get('contact_name'):
            vals['contact_name'] = ('%s %s' % (first, last)).strip()
        if vals.get('email_from'):
            vals['email_from'] = vals['email_from'].strip().lower()

        source = self.env.ref('utm.utm_source_facebook', raise_if_not_found=False)
        if self.platform == 'ig':
            source = self.env.ref('zivoit_meta_leads.utm_source_instagram', raise_if_not_found=False) or source
        team = form.team_id or account.team_id
        user = form.user_id or account.user_id
        tags = form.tag_ids | account.tag_ids
        consents = ['%s: %s' % (c.get('checkbox_key'), _('yes') if c.get('is_checked') in (True, '1', 1) else _('no'))
                    for c in data.get('custom_disclaimer_responses') or []]
        fmt = {
            'name': vals.get('contact_name') or vals.get('email_from') or vals.get('phone') or self.leadgen_id,
            'email': vals.get('email_from') or '', 'phone': vals.get('phone') or '',
            'form': form.name or 'Meta', 'campaign': self.campaign_name or '', 'ad': self.ad_name or '',
            'platform': dict(self._fields['platform'].selection).get(self.platform) or 'Meta',
            'page': (self.page_id or form.page_id).name or '',
        }
        try:
            title = (account.lead_name_template or '{form} - {name}').format_map(_SafeDict(fmt))
        except (ValueError, IndexError):
            title = '%s - %s' % (fmt['form'], fmt['name'])
        vals.update({
            'name': title.strip(' -') or fmt['name'],
            'type': form.lead_type or account.lead_type,
            'company_id': account.company_id.id,
            'source_id': source.id if source else False,
            'medium_id': account.medium_id.id or False,
        })
        if team:
            vals['team_id'] = team.id
        if user:
            vals['user_id'] = user.id
        elif team:
            vals['user_id'] = False  # let the team assignment decide
        if tags:
            vals['tag_ids'] = [(4, t.id) for t in tags]
        if self.campaign_name:
            vals['campaign_id'] = self.env['utm.mixin'].sudo()._find_or_create_record(
                'utm.campaign', self.campaign_name).id
        if consents:
            vals['meta_consents'] = ', '.join(consents)
        return vals, note_keys

    def _find_duplicate(self, account, vals):
        """Open lead of the same company with the same email, or the same phone number.

        Phones are compared on their last 10 digits so that "+91 90000 12345", "090000 12345"
        and "9000012345" match, whether or not the phonenumbers library is installed."""
        self.ensure_one()
        Lead = self.env['crm.lead'].sudo().with_context(active_test=True)
        base = Domain([('company_id', 'in', [account.company_id.id, False]), ('stage_id.is_won', '=', False)])
        if account.duplicate_window_days:
            base &= Domain('create_date', '>=',
                           fields.Datetime.now() - timedelta(days=account.duplicate_window_days))
        email = tools.email_normalize(vals.get('email_from') or '')
        if email:
            lead = Lead.search(base & Domain('email_normalized', '=', email), order='create_date desc', limit=1)
            if lead:
                return lead
        digits = ''.join(c for c in (vals.get('phone') or '') if c.isdigit())
        if len(digits) >= 7:
            key = digits[-10:]
            candidates = Lead.search(base & Domain('phone_sanitized', 'like', '%' + key[-4:]),
                                     order='create_date desc', limit=50)
            for lead in candidates:
                other = ''.join(c for c in (lead.phone_sanitized or lead.phone or '') if c.isdigit())[-10:]
                size = min(len(key), len(other))
                if size >= 7 and key[-size:] == other[-size:]:
                    return lead
        return Lead.browse()

    # ============================================================= actions
    def action_retry(self):
        self.filtered(lambda l: l.state in ('failed', 'pending')).write(
            {'state': 'pending', 'attempts': 0, 'next_retry_at': False})
        self._process()
        return True

    def action_reprocess(self):
        """Re-download the lead from Meta and process again (lead must not exist anymore)."""
        for log in self:
            if log.lead_id and log.state == 'done':
                continue
            log.write({'state': 'pending', 'attempts': 0, 'lead_data': False if log.source != 'simulate'
                       else log.lead_data, 'next_retry_at': False})
        self._process()
        return True

    def action_open_lead(self):
        self.ensure_one()
        return {'type': 'ir.actions.act_window', 'res_model': 'crm.lead', 'res_id': self.lead_id.id,
                'view_mode': 'form', 'target': 'current'}

    # =============================================================== crons
    @api.model
    def _cron_process_queue(self, limit=200):
        now = fields.Datetime.now()
        logs = self.sudo().search([
            ('state', '=', 'pending'),
            '|', ('next_retry_at', '=', False), ('next_retry_at', '<=', now),
        ], limit=limit, order='id')
        logs._process()

    @api.model
    def _cron_purge_payloads(self):
        for account in self.env['zivoit.meta.account'].sudo().with_context(active_test=False).search(
                [('retention_days', '>', 0)]):
            limit_date = fields.Datetime.now() - timedelta(days=account.retention_days)
            self.sudo().search([
                ('account_id', '=', account.id), ('state', 'in', ('done', 'merged', 'duplicate', 'skipped')),
                ('create_date', '<', limit_date), '|', ('raw_payload', '!=', False), ('lead_data', '!=', False),
            ]).write({'raw_payload': False, 'lead_data': False})


class _SafeDict(dict):
    def __missing__(self, key):
        return '{%s}' % key
