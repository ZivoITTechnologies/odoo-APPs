# -*- coding: utf-8 -*-
import logging

from odoo import _, api, fields, models
from odoo.exceptions import UserError

from .meta_api import MetaApiError

_logger = logging.getLogger(__name__)


class ZivoitMetaPage(models.Model):
    _name = 'zivoit.meta.page'
    _description = 'Meta Page'
    _order = 'name'

    name = fields.Char(required=True)
    page_id = fields.Char('Page ID', required=True, index=True)
    account_id = fields.Many2one('zivoit.meta.account', required=True, ondelete='cascade', index=True)
    company_id = fields.Many2one(related='account_id.company_id', store=True)
    active = fields.Boolean(default=True)
    category = fields.Char()
    page_access_token = fields.Char('Page Token', copy=False, groups='zivoit_meta_leads.group_meta_manager')
    subscribed = fields.Boolean('Webhook Subscribed', readonly=True, copy=False)
    form_ids = fields.One2many('zivoit.meta.form', 'page_id', 'Lead Forms')
    form_count = fields.Integer(compute='_compute_form_count')
    last_error = fields.Char(readonly=True)

    _page_account_unique = models.Constraint('UNIQUE(account_id, page_id)',
                                             'This Page is already linked to the connection.')

    @api.depends('form_ids')
    def _compute_form_count(self):
        for rec in self:
            rec.form_count = len(rec.form_ids)

    def _get_token(self):
        """Page token when available, else the connection token."""
        self.ensure_one()
        page = self.sudo()
        token = page.page_access_token or page.account_id.access_token
        if not token:
            raise UserError(_('No access token available for page %s.', self.name))
        return token

    def _fetch_forms(self, raise_on_error=True):
        Form = self.env['zivoit.meta.form'].sudo()
        total = 0
        for page in self:
            client = page.account_id._client()
            try:
                forms = client.list_forms(page.page_id, page._get_token())
            except MetaApiError as e:
                page.sudo().last_error = str(e)[:250]
                if raise_on_error:
                    raise UserError(_('Could not load forms of %(p)s: %(e)s', p=page.name, e=e))
                continue
            for f in forms:
                form = Form.with_context(active_test=False).search(
                    [('account_id', '=', page.account_id.id), ('form_id', '=', f['id'])], limit=1)
                vals = {
                    'name': f.get('name') or f['id'], 'page_id': page.id,
                    'status': (f.get('status') or 'ACTIVE').upper(), 'locale': f.get('locale'),
                    'meta_leads_count': f.get('leads_count') or 0,
                }
                if form:
                    form.write(vals)
                else:
                    form = Form.create(dict(vals, form_id=f['id'], account_id=page.account_id.id))
                form._sync_questions(f.get('questions') or [])
                total += 1
            page.sudo().last_error = False
        return total

    def action_fetch_forms(self):
        count = self._fetch_forms()
        return self.account_id[:1]._notify(_('Forms synchronised'), _('%s lead form(s) loaded.', count),
                                           reload=True)

    def action_subscribe(self, notify=True):
        done = 0
        for page in self:
            try:
                res = page.account_id._client().subscribe_page(page.page_id, page._get_token())
            except MetaApiError as e:
                page.sudo().write({'last_error': str(e)[:250], 'subscribed': False})
                if notify:
                    raise UserError(_('Subscription of %(p)s failed: %(e)s', p=page.name, e=e))
                continue
            if res.get('success', True):
                page.sudo().write({'subscribed': True, 'last_error': False})
                done += 1
        if notify:
            return self.account_id[:1]._notify(_('Webhook subscription'),
                                               _('%s page(s) subscribed.', done), reload=True)
        return done

    def action_unsubscribe(self):
        for page in self:
            try:
                page.account_id._client().unsubscribe_page(page.page_id, page._get_token())
            except MetaApiError as e:
                raise UserError(str(e))
            page.sudo().subscribed = False
