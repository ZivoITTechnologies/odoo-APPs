# -*- coding: utf-8 -*-
from datetime import timedelta

from odoo import _, api, fields, models
from odoo.exceptions import UserError

from ..models.meta_api import MetaApiError


class ZivoitMetaBackfillWizard(models.TransientModel):
    _name = 'zivoit.meta.backfill.wizard'
    _description = 'Import Historical Meta Leads'

    account_id = fields.Many2one('zivoit.meta.account', required=True)
    form_ids = fields.Many2many('zivoit.meta.form', string='Forms',
                                domain="[('account_id', '=', account_id)]",
                                help='Leave empty to import every enabled form.')
    date_from = fields.Date(required=True, default=lambda self: fields.Date.context_today(self) - timedelta(days=30))
    date_to = fields.Date(required=True, default=fields.Date.context_today)
    process_now = fields.Boolean('Create CRM Leads Now', default=True)

    @api.model
    def default_get(self, fields_list):
        res = super().default_get(fields_list)
        if not res.get('account_id') and self.env.context.get('active_model') == 'zivoit.meta.account':
            res['account_id'] = self.env.context.get('active_id')
        return res

    def action_import(self):
        self.ensure_one()
        if self.date_from > self.date_to:
            raise UserError(_('The start date must be before the end date.'))
        account = self.account_id
        Log = self.env['zivoit.meta.lead.log']
        forms = self.form_ids or account.form_ids.filtered(lambda f: f.sync_enabled and f.active)
        if not forms:
            raise UserError(_('No lead form to import. Synchronise the pages and forms first.'))
        since = int(fields.Datetime.to_datetime(self.date_from).timestamp()) - 1
        until = int((fields.Datetime.to_datetime(self.date_to) + timedelta(days=1)).timestamp())
        client = account._client()
        new_logs = Log
        errors = []
        for form in forms:
            token = form.page_id._get_token() if form.page_id else account.sudo().access_token
            try:
                for lead in client.list_form_leads(form.form_id, token, since_ts=since, until_ts=until, max_pages=200):
                    log, created = Log._ingest(account, lead, source='backfill', page=form.page_id, form=form)
                    if created:
                        new_logs |= log
            except MetaApiError as e:
                errors.append('%s: %s' % (form.name, e))
        if self.process_now:
            new_logs._process()
        message = _('%(n)s historical lead(s) imported from %(f)s form(s).', n=len(new_logs), f=len(forms))
        if errors:
            message += ' ' + _('Errors: %s', '; '.join(errors))
        return account._notify(_('Backfill finished'), message, 'warning' if errors else 'success',
                               sticky=bool(errors), reload=True)
