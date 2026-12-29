from odoo import _, api, fields, models
from odoo.exceptions import UserError

from ..api import ShipStationError


class ShipStationManifestWizard(models.TransientModel):
    _name = 'zivoit.shipstation.manifest.wizard'
    _description = 'Create ShipStation Manifest'

    account_id = fields.Many2one(
        'zivoit.shipstation.account', required=True, domain="[('api_version', '=', 'v2'), ('state', '=', 'connected')]",
        default=lambda self: self.env['zivoit.shipstation.account'].search([
            ('api_version', '=', 'v2'), ('state', '=', 'connected')], limit=1))
    location_id = fields.Many2one(
        'zivoit.shipstation.warehouse', 'Ship-from Location', required=True, domain="[('account_id', '=', account_id)]",
        compute='_compute_location', store=True, readonly=False, precompute=True)
    ship_date = fields.Date(required=True, default=fields.Date.context_today)
    label_ids = fields.Many2many('zivoit.shipstation.label', compute='_compute_labels', string='Parcels')
    label_count = fields.Integer(compute='_compute_labels')

    @api.depends('account_id')
    def _compute_location(self):
        for wizard in self:
            wizard.location_id = wizard.account_id.warehouse_ids[:1]

    @api.depends('account_id', 'location_id', 'ship_date')
    def _compute_labels(self):
        for wizard in self:
            labels = self.env['zivoit.shipstation.label'].search([
                ('account_id', '=', wizard.account_id.id), ('state', '=', 'done'), ('manifest_id', '=', False),
                ('is_return', '=', False), ('is_test', '=', False), ('ship_date', '=', wizard.ship_date),
                ('picking_id.picking_type_id.warehouse_id', '=', wizard.location_id.warehouse_id.id),
            ])
            wizard.label_ids = labels
            wizard.label_count = len(labels)

    def action_create(self):
        """One manifest per carrier. A carrier without manifest support does not block the others."""
        self.ensure_one()
        if not self.location_id.warehouse_id:
            raise UserError(_("Map the location %s to an Odoo warehouse first.", self.location_id.name))
        if not self.label_ids:
            raise UserError(_("No label is waiting for a manifest on this date."))
        Manifest = self.env['zivoit.shipstation.manifest'].sudo()
        manifests, errors = Manifest, []
        for carrier, labels in self.label_ids.grouped('carrier_id').items():
            try:
                created = self.account_id._client().create_manifest(
                    carrier.external_id, self.location_id.external_id, self.ship_date, labels.mapped('external_id'))
            except ShipStationError as err:
                errors.append(f'{carrier.name}: {err.message}')
                continue
            for data in created:
                manifests |= Manifest.create({
                    'name': data['external_id'], 'account_id': self.account_id.id, 'carrier_id': carrier.id,
                    'warehouse_id': self.location_id.id, 'ship_date': self.ship_date,
                    'submission_id': data['submission_id'], 'parcel_count': data['count'] or len(labels),
                    'download_url': data['url'],
                })
            labels.sudo().manifest_id = manifests[-1:]
        if not manifests:
            raise UserError('\n'.join(errors))
        if errors:
            self.account_id.message_post(body=_("Manifests not created: %s", ' | '.join(errors)))
        action = {
            'type': 'ir.actions.act_window', 'name': _("Manifests"), 'res_model': 'zivoit.shipstation.manifest',
            'view_mode': 'list,form', 'domain': [('id', 'in', manifests.ids)],
        }
        if len(manifests) == 1:
            action.update(view_mode='form', res_id=manifests.id)
        return action
