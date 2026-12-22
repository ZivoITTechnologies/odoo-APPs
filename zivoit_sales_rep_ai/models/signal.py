import ipaddress
import logging
import socket
from email.utils import parsedate_to_datetime
from urllib.parse import urljoin, urlparse

import requests
from lxml import etree

from odoo import api, fields, models, _
from odoo.exceptions import UserError, ValidationError
from odoo.tools import html2plaintext

from .knowledge import has_phrase

_logger = logging.getLogger(__name__)
MAX_BYTES = 3 * 1024 * 1024


class SalesRepFeed(models.Model):
    _name = 'sales.rep.feed'
    _description = 'Buying signal source'

    name = fields.Char(required=True)
    active = fields.Boolean(default=True)
    company_id = fields.Many2one('res.company', required=True, default=lambda s: s.env.company)
    url = fields.Char('RSS or Atom address', required=True)
    kind = fields.Selection([('tender', 'Tenders'), ('job', 'Job posts'), ('project', 'Project posts'), ('news', 'News')],
                            default='tender', required=True)
    include_words = fields.Char('Must mention one of', help="Separate with commas. Leave empty to use your services' keywords.")
    exclude_words = fields.Char('Skip if it mentions')
    last_run = fields.Datetime(readonly=True)
    last_error = fields.Char(readonly=True)

    @api.constrains('url')
    def _check_url(self):
        for feed in self:
            if urlparse(feed.url or '').scheme not in ('http', 'https'):
                raise ValidationError(_("The address must start with https:// or http://"))

    @api.model
    def _fetch(self, url):
        """Download a public feed. Internal addresses are refused, also after a redirect."""
        for _hop in range(4):
            parts = urlparse(url)
            if parts.scheme not in ('http', 'https') or not parts.hostname:
                raise UserError(_("The address is not valid."))
            try:
                found = socket.getaddrinfo(parts.hostname, parts.port or (443 if parts.scheme == 'https' else 80))
            except (socket.gaierror, UnicodeError) as error:
                raise UserError(_("The address could not be found.")) from error
            if any(not ipaddress.ip_address(item[4][0].split('%')[0]).is_global for item in found):
                raise UserError(_("Internal network addresses are not allowed."))
            with requests.get(url, timeout=15, stream=True, allow_redirects=False,
                              headers={'User-Agent': 'ZivoIT-SalesRepAI/1.0 (feed reader)'}) as response:
                if response.is_redirect:
                    url = urljoin(url, response.headers.get('Location', ''))
                    continue
                response.raise_for_status()
                content = b''
                for chunk in response.iter_content(65536):
                    content += chunk
                    if len(content) > MAX_BYTES:
                        raise UserError(_("The feed is too large."))
                return content
        raise UserError(_("The address redirects too many times."))

    @api.model
    def _parse(self, content):
        parser = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False, recover=True)
        root = etree.fromstring(content, parser)
        if root is None:
            return []
        items = []
        for node in root.iter('{*}item', '{*}entry'):
            get = lambda tag, n=node: next((c for c in n if isinstance(c.tag, str) and etree.QName(c).localname == tag), None)
            text = lambda tag: (''.join(get(tag).itertext()).strip() if get(tag) is not None else '')
            link = get('link')
            href = (link.get('href') or (link.text or '').strip()) if link is not None else ''
            if text('title') and urlparse(href).scheme in ('http', 'https'):
                items.append({'title': text('title')[:250], 'link': href[:1000],
                              'summary': html2plaintext(text('description') or text('summary') or text('content'))[:2000],
                              'date': text('pubDate') or text('published') or text('updated')})
        return items[:200]

    def _run(self):
        Signal = self.env['sales.rep.signal'].sudo()
        added = 0
        for feed in self:
            try:
                items = self._parse(self._fetch(feed.url))
                feed.write({'last_run': fields.Datetime.now(), 'last_error': False if items else _("No entries were found.")})
            except (UserError, requests.RequestException, etree.XMLSyntaxError, ValueError) as error:
                message = error.args[0] if isinstance(error, UserError) else type(error).__name__
                feed.write({'last_run': fields.Datetime.now(), 'last_error': str(message)[:250]})
                continue
            split = lambda words: [w.strip() for w in (words or '').split(',') if w.strip()]
            for item in items:
                text = f"{item['title']} {item['summary']}"
                service = self.env['sales.rep.service']._match(text, feed.company_id)
                wanted = any(has_phrase(w, text) for w in split(feed.include_words)) if feed.include_words else bool(service)
                if not wanted or any(has_phrase(w, text) for w in split(feed.exclude_words)):
                    continue
                if Signal.with_context(active_test=False).search_count([('link', '=', item['link']), ('company_id', '=', feed.company_id.id)]):
                    continue
                Signal.create({'name': item['title'], 'link': item['link'], 'summary': item['summary'], 'feed_id': feed.id,
                               'company_id': feed.company_id.id, 'kind': feed.kind, 'service_id': service.id,
                               'published': self._date(item['date'])})
                added += 1
        return added

    @api.model
    def _date(self, text):
        try:
            return parsedate_to_datetime(text).date()
        except (TypeError, ValueError, IndexError):
            try:
                return fields.Date.to_date(text[:10]) if text else False
            except ValueError:
                return False

    def action_run(self):
        added = self._run()
        errors = [f"{f.name}: {f.last_error}" for f in self if f.last_error]
        return {'type': 'ir.actions.client', 'tag': 'display_notification', 'params': {
            'type': 'warning' if errors else 'success',
            'message': '\n'.join(errors) or _("%s new signals found.", added)}}

    @api.model
    def _cron_run(self):
        self.search([])._run()


class SalesRepSignal(models.Model):
    _name = 'sales.rep.signal'
    _description = 'Buying signal'
    _order = 'published desc, id desc'

    name = fields.Char('What happened', required=True)
    company_id = fields.Many2one('res.company', required=True, default=lambda s: s.env.company)
    link = fields.Char()
    summary = fields.Text()
    kind = fields.Selection([('tender', 'Tender'), ('job', 'Job post'), ('project', 'Project post'), ('news', 'News')], default='tender')
    feed_id = fields.Many2one('sales.rep.feed', ondelete='set null')
    service_id = fields.Many2one('sales.rep.service')
    published = fields.Date()
    lead_id = fields.Many2one('crm.lead', ondelete='set null', readonly=True)
    state = fields.Selection([('new', 'New'), ('lead', 'Lead created'), ('dismissed', 'Dismissed')], default='new', required=True)

    def action_create_lead(self):
        for signal in self.filtered(lambda s: not s.lead_id):
            lead = self.env['crm.lead'].create({
                'name': signal.name, 'type': 'lead', 'company_id': signal.company_id.id, 'user_id': self.env.uid,
                'sr_service_id': signal.service_id.id, 'sr_signal': signal.name[:200],
                'description': f"{signal.summary or ''}", 'website': signal.link or False})
            lead._sr_score_now()
            signal.write({'lead_id': lead.id, 'state': 'lead'})
        if len(self) == 1:
            return {'type': 'ir.actions.act_window', 'res_model': 'crm.lead', 'res_id': self.lead_id.id, 'view_mode': 'form'}

    def action_dismiss(self):
        self.write({'state': 'dismissed'})
