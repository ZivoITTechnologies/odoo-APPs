from odoo import _, fields, models
from odoo.exceptions import UserError

from ..api import ShipStationError


class ShipStationManifest(models.Model):
    _name = 'zivoit.shipstation.manifest'
    _description = 'ShipStation End-of-day Manifest'
    _order = 'id desc'

    name = fields.Char(required=True, readonly=True)
    account_id = fields.Many2one('zivoit.shipstation.account', required=True, readonly=True, ondelete='restrict')
    company_id = fields.Many2one(related='account_id.company_id', store=True)
    carrier_id = fields.Many2one('zivoit.shipstation.carrier', readonly=True)
    warehouse_id = fields.Many2one('zivoit.shipstation.warehouse', 'Ship-from Location', readonly=True)
    ship_date = fields.Date(readonly=True)
    submission_id = fields.Char('Submission Number', readonly=True)
    parcel_count = fields.Integer('Parcels', readonly=True)
    download_url = fields.Char(readonly=True)
    attachment_id = fields.Many2one('ir.attachment', readonly=True)
    label_ids = fields.One2many('zivoit.shipstation.label', 'manifest_id', 'Labels')

    def _fetch_document(self):
        for manifest in self:
            if manifest.attachment_id or not manifest.download_url:
                continue
            content = manifest.account_id._client().download(manifest.download_url)
            manifest.attachment_id = self.env['ir.attachment'].sudo().create({
                'name': f'{manifest.name.replace("/", "-")}.pdf', 'raw': content, 'mimetype': 'application/pdf',
                'res_model': self._name, 'res_id': manifest.id,
            })

    def action_print(self):
        self.ensure_one()
        if not self.attachment_id:
            try:
                self._fetch_document()
            except ShipStationError as err:
                raise UserError(_("ShipStation: %s", err.message)) from err
        if not self.attachment_id:
            raise UserError(_("ShipStation gave no document for this manifest."))
        return {
            'type': 'ir.actions.act_url', 'url': f'/web/content/{self.attachment_id.id}?download=true', 'target': 'new'}
