# -*- coding: utf-8 -*-
import base64

from odoo import fields, http
from odoo.exceptions import AccessError, MissingError
from odoo.http import request

from odoo.addons.portal.controllers.portal import CustomerPortal, pager as portal_pager

from ..models.zivo_ds_shipment import CARRIERS


class ZivoDropshipPortal(CustomerPortal):

    def _zivo_ds_domain(self):
        partner = request.env.user.partner_id.commercial_partner_id
        return [('zivo_ds_is_dropship', '=', True), ('state', 'in', ('purchase', 'done')),
                ('partner_id', 'child_of', partner.id)]

    def _prepare_home_portal_values(self, counters):
        values = super()._prepare_home_portal_values(counters)
        if 'zivo_ds_count' in counters:
            PO = request.env['purchase.order']
            values['zivo_ds_count'] = PO.sudo().search_count(self._zivo_ds_domain()) \
                if PO.has_access('read') else 0
        return values

    def _zivo_ds_get_po(self, po_id, access_token=None):
        try:
            po_sudo = self._document_check_access('purchase.order', po_id, access_token=access_token)
        except (AccessError, MissingError):
            return False
        if not po_sudo.zivo_ds_is_dropship:
            return False
        return po_sudo

    @http.route(['/my/dropship', '/my/dropship/page/<int:page>'], type='http', auth='user', website=True)
    def portal_my_dropship(self, page=1, filterby='open', **kw):
        PO = request.env['purchase.order'].sudo()
        filters = {
            'open': {'label': 'To Ship', 'domain': [('zivo_ds_dispatch_date', '=', False)]},
            'pending': {'label': 'To Acknowledge', 'domain': [('zivo_ds_ack_state', '=', 'pending')]},
            'shipped': {'label': 'Shipped', 'domain': [('zivo_ds_dispatch_date', '!=', False)]},
            'all': {'label': 'All', 'domain': []},
        }
        filterby = filterby if filterby in filters else 'open'
        domain = self._zivo_ds_domain() + filters[filterby]['domain']
        count = PO.search_count(domain)
        pager = portal_pager(url='/my/dropship', url_args={'filterby': filterby}, total=count, page=page, step=20)
        orders = PO.search(domain, order='zivo_ds_dispatch_deadline asc, id desc', limit=20, offset=pager['offset'])
        values = self._prepare_portal_layout_values()
        values.update({
            'orders': orders, 'pager': pager, 'page_name': 'zivo_dropship', 'filterby': filterby,
            'searchbar_filters': filters, 'default_url': '/my/dropship',
        })
        return request.render('zivoit_dropship_ai.portal_my_dropship', values)

    @http.route(['/my/dropship/<int:po_id>'], type='http', auth='public', website=True)
    def portal_dropship_order(self, po_id, access_token=None, message=None, **kw):
        po = self._zivo_ds_get_po(po_id, access_token)
        if not po:
            return request.redirect('/my')
        picking = po._zivo_ds_dropship_picking()
        values = self._prepare_portal_layout_values()
        values.update({
            'ds_order': po, 'picking': picking, 'carriers': CARRIERS, 'page_name': 'zivo_dropship',
            'message': message, 'access_token': access_token,
        })
        return request.render('zivoit_dropship_ai.portal_dropship_order', values)

    @http.route(['/my/dropship/<int:po_id>/ack'], type='http', auth='public', methods=['POST'], website=True)
    def portal_dropship_ack(self, po_id, access_token=None, decision='accept', reason='', **kw):
        po = self._zivo_ds_get_po(po_id, access_token)
        if not po:
            return request.redirect('/my')
        if decision == 'reject':
            po.action_zivo_ds_reject(reason[:200])
            msg = 'rejected'
        else:
            po.action_zivo_ds_acknowledge()
            msg = 'acknowledged'
        po.message_post(body='Supplier %s the order in the portal.' % msg, author_id=request.env.user.partner_id.id)
        return request.redirect('/my/dropship/%s?message=%s%s' % (po.id, msg, '&access_token=%s' % access_token if access_token else ''))

    @http.route(['/my/dropship/<int:po_id>/tracking'], type='http', auth='public', methods=['POST'], website=True)
    def portal_dropship_tracking(self, po_id, access_token=None, carrier='other', tracking_ref='', eta=None, **kw):
        po = self._zivo_ds_get_po(po_id, access_token)
        if not po:
            return request.redirect('/my')
        carrier = carrier if carrier in dict(CARRIERS) else 'other'
        refs = [r.strip() for r in (tracking_ref or '').replace(';', ',').split(',') if r.strip()][:20]
        eta_date = False
        if eta:
            try:
                eta_date = fields.Date.to_date(eta)
            except ValueError:
                eta_date = False
        for ref in refs:
            po._zivo_ds_add_tracking(carrier, ref, eta_date, source='portal')
        invoice = request.httprequest.files.get('invoice')
        if invoice and invoice.filename:
            data = invoice.read(10 * 1024 * 1024 + 1)
            if len(data) <= 10 * 1024 * 1024:
                request.env['ir.attachment'].sudo().create({
                    'name': invoice.filename, 'datas': base64.b64encode(data),
                    'res_model': 'purchase.order', 'res_id': po.id})
                po.message_post(body='Supplier uploaded invoice %s in the portal.' % invoice.filename)
        return request.redirect('/my/dropship/%s?message=tracking%s' % (po.id, '&access_token=%s' % access_token if access_token else ''))
