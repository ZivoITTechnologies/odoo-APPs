import base64
import io
import uuid
from datetime import datetime, timedelta, timezone

from odoo import _, api, fields, models
from odoo.exceptions import UserError
from odoo.tools.pdf import merge_pdf

from ..api import ShipStationError

TRACKING_STATUS = [
    ('unknown', 'Label Created'),
    ('accepted', 'Accepted'),
    ('in_transit', 'In Transit'),
    ('out_for_delivery', 'Out for Delivery'),
    ('delivered', 'Delivered'),
    ('attempted', 'Delivery Attempted'),
    ('exception', 'Exception'),
]
STATUS_CODES = {
    'UN': 'unknown', 'NY': 'unknown', 'AC': 'accepted', 'IT': 'in_transit',
    'DE': 'delivered', 'SP': 'delivered', 'AT': 'attempted', 'EX': 'exception',
}
# Public tracking pages, used when the API gives none (API V1)
TRACKING_URLS = {
    'ups': 'https://www.ups.com/track?tracknum=%s',
    'fedex': 'https://www.fedex.com/fedextrack/?trknbr=%s',
    'dhl_express': 'https://www.dhl.com/en/express/tracking.html?AWB=%s',
    'stamps_com': 'https://tools.usps.com/go/TrackConfirmAction?tLabels=%s',
    'usps': 'https://tools.usps.com/go/TrackConfirmAction?tLabels=%s',
    'endicia': 'https://tools.usps.com/go/TrackConfirmAction?tLabels=%s',
    'canada_post': 'https://www.canadapost-postescanada.ca/track-reperage/en#/search?searchFor=%s',
    'royal_mail': 'https://www.royalmail.com/track-your-item#/tracking-results/%s',
    'ontrac': 'https://www.ontrac.com/tracking/?number=%s',
}


def parse_datetime(value):
    """Naive UTC datetime from an ISO string, or False."""
    try:
        parsed = datetime.fromisoformat((value or '').replace('Z', '+00:00'))
    except ValueError:
        return False
    if parsed.tzinfo:
        parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)
    return parsed.replace(microsecond=0)


class ShipStationLabel(models.Model):
    _name = 'zivoit.shipstation.label'
    _description = 'ShipStation Label'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _order = 'id desc'
    _rec_name = 'tracking_number'

    account_id = fields.Many2one('zivoit.shipstation.account', required=True, readonly=True, index=True)
    company_id = fields.Many2one(related='account_id.company_id', store=True)
    picking_id = fields.Many2one('stock.picking', 'Delivery', readonly=True, index=True, ondelete='set null')
    sale_id = fields.Many2one('sale.order', 'Sales Order', readonly=True, index='btree_not_null')
    partner_id = fields.Many2one('res.partner', 'Recipient', readonly=True)
    country_id = fields.Many2one(related='partner_id.country_id', store=True, string='Destination')
    carrier_id = fields.Many2one('zivoit.shipstation.carrier', readonly=True)
    service_id = fields.Many2one('zivoit.shipstation.service', readonly=True)
    carrier_label = fields.Char('Carrier Name', readonly=True)
    external_id = fields.Char('ShipStation Label ID', readonly=True, index=True)
    shipment_ref = fields.Char('ShipStation Shipment ID', readonly=True)
    state = fields.Selection([
        ('processing', 'Processing'), ('done', 'Active'), ('voided', 'Voided')], default='done', readonly=True, tracking=True)
    origin = fields.Selection([('odoo', 'Odoo'), ('shipstation', 'ShipStation')], default='odoo', readonly=True, string='Created In')
    is_return = fields.Boolean('Return Label', readonly=True)
    is_test = fields.Boolean('Test Label', readonly=True)
    outbound_id = fields.Many2one('zivoit.shipstation.label', 'Outbound Label', readonly=True)
    return_ids = fields.One2many('zivoit.shipstation.label', 'outbound_id', 'Return Labels')
    ship_date = fields.Date(readonly=True)
    weight = fields.Float('Weight (oz)', readonly=True, aggregator='sum')

    # Money
    currency_id = fields.Many2one('res.currency', required=True, readonly=True)
    cost = fields.Monetary('Postage', readonly=True)
    insurance_cost = fields.Monetary('Insurance', readonly=True)
    total_cost = fields.Monetary(compute='_compute_total_cost', store=True)
    quoted_cost = fields.Monetary('Quoted Cost', readonly=True, help="Rate shown when the shipping was quoted.")
    difference = fields.Monetary('Cost - Quote', compute='_compute_total_cost', store=True)

    # Documents
    label_format = fields.Char(readonly=True)
    label_url = fields.Char(readonly=True)
    form_url = fields.Char(readonly=True)
    attachment_id = fields.Many2one('ir.attachment', 'Label Document', readonly=True)
    form_attachment_id = fields.Many2one('ir.attachment', 'Customs Form', readonly=True)
    manifest_id = fields.Many2one('zivoit.shipstation.manifest', readonly=True)

    # Tracking
    tracking_number = fields.Char(readonly=True, index=True)
    tracking_url = fields.Char(readonly=True)
    tracking_status = fields.Selection(TRACKING_STATUS, default='unknown', readonly=True, tracking=True)
    tracking_message = fields.Char(readonly=True)
    estimated_date = fields.Date('Estimated Delivery', readonly=True)
    delivered_at = fields.Datetime('Delivered On', readonly=True)
    transit_days = fields.Float(
        'Transit Days', compute='_compute_transit_days', store=True, aggregator='avg',
        help="Days between shipping and delivery. Combine it with the Delivered filter to compare carriers.")
    last_refresh = fields.Datetime(readonly=True)
    is_late = fields.Boolean('Late', readonly=True)
    event_ids = fields.One2many('zivoit.shipstation.tracking', 'label_id', 'Tracking Events')
    access_token = fields.Char(default=lambda self: str(uuid.uuid4()), copy=False, groups='base.group_user')
    portal_url = fields.Char('Customer Tracking Page', compute='_compute_portal_url')

    @api.depends('cost', 'insurance_cost', 'quoted_cost')
    def _compute_total_cost(self):
        for label in self:
            label.total_cost = label.cost + label.insurance_cost
            label.difference = label.total_cost - label.quoted_cost if label.quoted_cost else 0.0

    @api.depends('delivered_at', 'ship_date')
    def _compute_transit_days(self):
        for label in self:
            label.transit_days = (
                max(0, (label.delivered_at.date() - label.ship_date).days) if label.delivered_at and label.ship_date else 0)

    @api.depends('access_token')
    def _compute_portal_url(self):
        for label in self:
            label.portal_url = f'{label.get_base_url()}/shipstation/track/{label.access_token}'

    @api.depends('tracking_number', 'picking_id.name')
    def _compute_display_name(self):
        for label in self:
            label.display_name = label.tracking_number or label.picking_id.name or label.external_id or _("Label")

    # -- Creation ------------------------------------------------------------

    @api.model
    def _create_from_data(self, account, data, picking=None, **extra):
        """Create the label record of a normalised API answer. Idempotent on the ShipStation id."""
        existing = self.sudo().search([
            ('account_id', '=', account.id), ('external_id', '=', data['external_id'])], limit=1)
        if existing:
            return existing
        account = account.sudo()
        carriers = account.with_context(active_test=False).carrier_ids
        carrier = carriers.filtered(lambda c: c.external_id == data['carrier_external_id'])[:1] or carriers.filtered(
            lambda c: c.code == data['carrier_code'])[:1]
        service = carrier.with_context(active_test=False).service_ids.filtered(lambda s: s.code == data['service_code'])[:1]
        currency = self.env['res.currency']
        if data['currency']:
            currency = currency.with_context(active_test=False).search([('name', '=', data['currency'])], limit=1)
        url = data['tracking_url']
        if not url and data['tracking_number'] and data['carrier_code']:
            prefix = next((key for key in TRACKING_URLS if data['carrier_code'].startswith(key)), None)
            url = TRACKING_URLS[prefix] % data['tracking_number'] if prefix else False
        values = {
            'account_id': account.id,
            'picking_id': picking.id if picking else False,
            'sale_id': picking.sale_id.id if picking else False,
            'partner_id': picking.partner_id.id if picking else False,
            'carrier_id': carrier.id,
            'service_id': service.id,
            'carrier_label': service.display_name or carrier.name or data['carrier_code'],
            'external_id': data['external_id'],
            'shipment_ref': data['shipment_id'],
            'state': 'voided' if data['voided'] else 'processing' if data['processing'] else 'done',
            'is_return': data['is_return'],
            'ship_date': data['ship_date'] or fields.Date.context_today(self),
            'currency_id': (currency or account.currency_id).id,
            'cost': data['cost'],
            'insurance_cost': data['insurance_cost'],
            'tracking_number': ', '.join(data['tracking_numbers']) or data['tracking_number'],
            'tracking_url': url,
            'label_format': data['format'],
            'label_url': data['label_url'],
            'form_url': data['form_url'],
        }
        values.update(extra)
        label = self.sudo().create(values)
        label._store_documents(data)
        if label.state == 'processing':
            self.env['zivoit.shipstation.job']._enqueue(account, 'document', label)
        return label

    def _store_documents(self, data=None):
        """Attach the label and customs form. A failed download never cancels a paid label."""
        for label in self:
            data = data or {}
            client = None
            for kind, field in (('label', 'attachment_id'), ('form', 'form_attachment_id')):
                if label[field]:
                    continue
                content = data.get(f'{kind}_data')
                url = label[f'{kind}_url']
                try:
                    if content:
                        content = base64.b64decode(content)
                    elif url:
                        client = client or label.account_id._client()
                        content = client.download(url)
                    else:
                        continue
                except ShipStationError as err:
                    if self.env.context.get('ss_document_job'):
                        raise
                    label.message_post(body=_("The document could not be downloaded yet: %s", err.message))
                    self.env['zivoit.shipstation.job']._enqueue(label.account_id, 'document', label)
                    continue
                label[field] = self.env['ir.attachment'].sudo().create(label._document_values(kind, content))

    def _finish_document(self):
        """Background job: complete a label that was still processing, then fetch its document."""
        self.ensure_one()
        label = self.sudo().with_context(ss_document_job=True)
        if label.state == 'processing' and label.account_id.api_version == 'v2':
            data = label.account_id._client().get_label(label.external_id)
            if data['processing']:
                raise ShipStationError(_("ShipStation is still processing this label."), retryable=True)
            label.write({
                'state': 'voided' if data['voided'] else 'done', 'label_url': data['label_url'], 'form_url': data['form_url'],
                'tracking_number': ', '.join(data['tracking_numbers']), 'cost': data['cost'],
                'insurance_cost': data['insurance_cost'],
            })
        label._store_documents()

    def _document_values(self, kind, content):
        self.ensure_one()
        method = self.picking_id.carrier_id
        if kind == 'form':
            prefix = method._get_delivery_doc_prefix() if method else 'ShippingDoc'
        elif self.is_return:
            prefix = method.get_return_label_prefix() if method else 'LabelReturn'
        else:
            prefix = method._get_delivery_label_prefix() if method else 'LabelShipping'
        extension = 'pdf' if kind == 'form' else (self.label_format or 'pdf')
        reference = (self.tracking_number or self.external_id or '').replace(', ', '_')
        record = self.picking_id or self
        return {
            'name': f'{prefix}-{reference}.{extension}',
            'raw': content,
            'mimetype': {'pdf': 'application/pdf', 'png': 'image/png', 'zpl': 'text/plain'}.get(extension),
            'res_model': record._name,
            'res_id': record.id,
        }

    # -- Buttons -------------------------------------------------------------

    def action_print(self):
        self._check_printable()
        if len(self) == 1:
            attachment_id = self.attachment_id.id
        else:
            attachment_id = self._merge_documents().id
        return {'type': 'ir.actions.act_url', 'url': f'/web/content/{attachment_id}?download=true', 'target': 'new'}

    def action_print_form(self):
        self.ensure_one()
        if not self.form_attachment_id:
            raise UserError(_("This shipment has no customs form."))
        return {
            'type': 'ir.actions.act_url', 'url': f'/web/content/{self.form_attachment_id.id}?download=true', 'target': 'new'}

    def _check_printable(self):
        for label in self.filtered(lambda l: not l.attachment_id):
            label._store_documents()
        missing = self.filtered(lambda l: not l.attachment_id)
        if missing:
            raise UserError(_("These labels have no document yet: %s", ', '.join(missing.mapped('display_name'))))

    def _merge_documents(self):
        """One file for many labels: PDFs are merged, ZPL is concatenated."""
        formats = set(self.mapped('label_format'))
        labels = self.sorted('id')
        contents = [bytes(label.attachment_id.sudo().raw) for label in labels]
        if formats == {'zpl'}:
            content, extension, mimetype = b'\n'.join(contents), 'zpl', 'text/plain'
        elif formats == {'pdf'}:
            content, extension, mimetype = merge_pdf(contents), 'pdf', 'application/pdf'
        else:
            content, extension, mimetype = merge_pdf([
                raw if label.label_format == 'pdf' else self._image_to_pdf(raw)
                for label, raw in zip(labels, contents) if label.label_format in ('pdf', 'png')]), 'pdf', 'application/pdf'
        return self.env['ir.attachment'].create({
            'name': f'Labels-{fields.Date.context_today(self)}-{len(labels)}.{extension}',
            'raw': content, 'mimetype': mimetype,
            'res_model': 'res.users', 'res_id': self.env.uid,
        })

    @staticmethod
    def _image_to_pdf(raw):
        from PIL import Image  # noqa: PLC0415
        output = io.BytesIO()
        Image.open(io.BytesIO(raw)).convert('RGB').save(output, format='PDF', resolution=203)
        return output.getvalue()

    def action_void(self):
        for label in self:
            label._void()
        return True

    def _void(self):
        self.ensure_one()
        if self.state == 'voided':
            return
        if self.tracking_status in ('in_transit', 'out_for_delivery', 'delivered'):
            raise UserError(_("Label %s is already used by the carrier and cannot be voided.", self.display_name))
        self.account_id._call('void_label', self.external_id)
        self.sudo().state = 'voided'
        picking = self.picking_id.sudo()
        if picking and not self.is_return:
            picking._ss_after_void(self)

    def action_create_return(self):
        """Prepaid return label, addressed from the customer to the warehouse."""
        self.ensure_one()
        self.account_id._require_v2(_("Return labels"))
        if self.is_return or self.state != 'done':
            raise UserError(_("Return labels are created from an active outbound label."))
        current = self.return_ids.filtered(lambda l: l.state == 'done')[:1]
        if current:
            return current._open_form()
        data = self.account_id._call(
            'return_label', self.external_id, label_format=self.account_id.label_format, layout=self.account_id.label_layout)
        data['is_return'] = True
        label = self._create_from_data(
            self.account_id, data, picking=self.picking_id, outbound_id=self.id, is_test=self.is_test)
        if self.picking_id:
            self.picking_id.message_post(
                body=_("Return label %s created.", label.tracking_number or ''), attachment_ids=label.attachment_id.ids)
        return label._open_form()

    def _open_form(self):
        return {
            'type': 'ir.actions.act_window', 'res_model': self._name, 'res_id': self.id, 'view_mode': 'form',
            'name': self.display_name,
        }

    def action_track(self):
        for label in self:
            label.account_id._require_v2(_("Live tracking"))
            label._apply_tracking(label.account_id._call('track', label.external_id))
        return True

    def action_open_tracking(self):
        self.ensure_one()
        if not self.tracking_url:
            raise UserError(_("The carrier gives no tracking page for this parcel."))
        return {'type': 'ir.actions.act_url', 'url': self.tracking_url, 'target': 'new'}

    def action_open_portal(self):
        self.ensure_one()
        return {'type': 'ir.actions.act_url', 'url': self.portal_url, 'target': 'new'}

    # -- Tracking ------------------------------------------------------------

    def _to_refresh(self, account):
        """Parcels to poll. With webhooks on, polling is only a daily safety net."""
        now = fields.Datetime.now()
        delay = timedelta(hours=24) if account.webhook_active else timedelta(hours=4)
        return self.search([
            ('account_id', '=', account.id), ('state', '=', 'done'), ('is_test', '=', False),
            ('tracking_status', '!=', 'delivered'), ('tracking_number', '!=', False),
            ('create_date', '>', now - timedelta(days=60)),
            '|', ('last_refresh', '=', False), ('last_refresh', '<', now - delay),
        ], limit=300)

    def _apply_tracking(self, data):
        self.ensure_one()
        label = self.sudo()
        previous = label.tracking_status
        status = STATUS_CODES.get(data['status'], 'unknown')
        events = sorted(data['events'], key=lambda e: e['date'] or '', reverse=True)
        if status == 'in_transit' and events and events[0]['detail'] == 'OUT_FOR_DELIVERY':
            status = 'out_for_delivery'
        known = {(event.date, event.description) for event in label.event_ids}
        new_events = []
        for event in events:
            date = parse_datetime(event['date'])
            key = (date, event['description'])
            if not date or key in known:
                continue
            known.add(key)
            new_events.append({
                'label_id': label.id, 'date': date, 'status': STATUS_CODES.get(event['status'], 'unknown'),
                'description': event['description'], 'location': event['location'], 'signer': event['signer'],
            })
        self.env['zivoit.shipstation.tracking'].sudo().create(new_events)
        values = {
            'tracking_status': status,
            'tracking_message': data['exception'] or data['description'],
            'last_refresh': fields.Datetime.now(),
        }
        if data['url'] and not label.tracking_url:
            values['tracking_url'] = data['url']
        if data['estimated_date']:
            values['estimated_date'] = data['estimated_date']
        if status == 'delivered':
            values['delivered_at'] = parse_datetime(data['delivered_at']) or (
                label.event_ids[:1].date or fields.Datetime.now())
            values['is_late'] = False
        label.write(values)
        if status != previous:
            label._on_status_change()

    def _on_status_change(self):
        self.ensure_one()
        status = dict(self._fields['tracking_status']._description_selection(self.env)).get(self.tracking_status)
        if self.picking_id:
            self.picking_id.message_post(body=_(
                "Parcel %(number)s: %(status)s. %(message)s", number=self.tracking_number, status=status,
                message=self.tracking_message or ''))
        if self.tracking_status in ('exception', 'attempted'):
            self.account_id._schedule_alert(
                self.picking_id or self, _("Delivery problem: %s", self.tracking_number),
                self.tracking_message or status)
        if self.tracking_status in ('accepted', 'in_transit', 'out_for_delivery', 'delivered', 'attempted', 'exception'):
            self._email_customer()

    def _email_customer(self):
        self.ensure_one()
        if not self.account_id.notify_customer or self.is_return or self.is_test or not self.partner_id.email:
            return
        template = self.env.ref('zivoit_shipstation_connector.mail_template_tracking', raise_if_not_found=False)
        if template:
            template.sudo().send_mail(self.id)

    @api.model
    def _flag_late_parcels(self):
        today = fields.Date.today()
        for label in self.search([
            ('state', '=', 'done'), ('is_late', '=', False), ('is_return', '=', False), ('is_test', '=', False),
            ('tracking_status', '!=', 'delivered'), ('estimated_date', '!=', False), ('estimated_date', '<', today),
        ]):
            if (today - label.estimated_date).days >= max(1, label.account_id.late_days):
                label.is_late = True
                label.account_id._schedule_alert(
                    label.picking_id or label, _("Late parcel: %s", label.tracking_number),
                    _("Expected on %s and still not delivered.", label.estimated_date))

    def _get_progress(self):
        """Steps of the customer tracking page: (name, reached)."""
        self.ensure_one()
        order = ['unknown', 'accepted', 'in_transit', 'out_for_delivery', 'delivered']
        current = {'attempted': 'out_for_delivery', 'exception': 'in_transit'}.get(self.tracking_status, self.tracking_status)
        rank = order.index(current)
        names = [_("Label created"), _("Accepted"), _("In transit"), _("Out for delivery"), _("Delivered")]
        return [(name, index <= rank) for index, name in enumerate(names)]


class ShipStationTracking(models.Model):
    _name = 'zivoit.shipstation.tracking'
    _description = 'ShipStation Tracking Event'
    _order = 'date desc, id desc'
    _rec_name = 'description'

    label_id = fields.Many2one('zivoit.shipstation.label', required=True, ondelete='cascade', index=True)
    company_id = fields.Many2one(related='label_id.company_id', store=True)
    date = fields.Datetime(required=True)
    status = fields.Selection(TRACKING_STATUS)
    description = fields.Char()
    location = fields.Char()
    signer = fields.Char('Signed By')
