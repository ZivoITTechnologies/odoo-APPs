# -*- coding: utf-8 -*-
from odoo import _, fields, models
from odoo.exceptions import UserError

ADDRESS_FIELDS = ('street', 'street2', 'city', 'zip', 'state_id', 'country_id')


class ResPartner(models.Model):
    _inherit = 'res.partner'

    vertex_customer_code = fields.Char(
        'Vertex Customer Code',
        help="Customer code sent to Vertex. Used to match exemption certificates "
             "and customer-specific rules. Defaults to the partner reference or ID.")
    vertex_tax_exempt = fields.Boolean(
        'Tax Exempt (Vertex)',
        help="Send this customer to Vertex as tax exempt.")
    vertex_exemption_certificate = fields.Char('Exemption Certificate No.')
    vertex_exempt_reason = fields.Char('Exemption Reason Code')
    vertex_tax_area_id = fields.Char('Vertex Tax Area ID', copy=False)
    vertex_address_validated = fields.Boolean('Address Validated', copy=False, readonly=True)
    vertex_validation_date = fields.Datetime('Validated On', copy=False, readonly=True)

    def write(self, vals):
        if any(f in vals for f in ADDRESS_FIELDS) and not self.env.context.get('vertex_validating'):
            vals = dict(vals, vertex_address_validated=False, vertex_tax_area_id=False,
                        vertex_validation_date=False)
        return super().write(vals)

    def _vertex_customer_code_value(self):
        self.ensure_one()
        commercial = self.commercial_partner_id
        return (commercial.vertex_customer_code or commercial.ref
                or 'ODOO-%s' % commercial.id)

    def _vertex_address(self):
        self.ensure_one()
        address = {
            'streetAddress1': self.street or '',
            'streetAddress2': self.street2 or '',
            'city': self.city or '',
            'mainDivision': self.state_id.code or '',
            'postalCode': self.zip or '',
            'country': self.country_id.code or '',
        }
        address = {k: v for k, v in address.items() if v}
        if self.vertex_tax_area_id and self.vertex_tax_area_id.isdigit():
            address['taxAreaId'] = int(self.vertex_tax_area_id)
        return address

    def action_vertex_validate_address(self):
        Config = self.env['vertex.config']
        updated = 0
        for partner in self:
            config = Config._get_config(partner.company_id or self.env.company)
            if not config:
                raise UserError(_("No active Vertex connection is configured for this company."))
            if not (partner.zip or partner.city):
                raise UserError(_("Please fill at least the city or ZIP code of %s.",
                                  partner.display_name))
            lookup = dict(partner._vertex_address())
            lookup.pop('taxAreaId', None)
            result = config.address_lookup(lookup, partner._name, partner.id)
            results = (result.get('data') or {}).get('lookupResults') or []
            if not results or not results[0].get('postalAddresses'):
                raise UserError(_("Vertex could not find a matching address for %s.",
                                  partner.display_name))
            best = results[0]
            addr = best['postalAddresses'][0]
            vals = {
                'vertex_address_validated': True,
                'vertex_validation_date': fields.Datetime.now(),
                'vertex_tax_area_id': str(best.get('taxAreaId') or '') or False,
            }
            if addr.get('streetAddress1'):
                vals['street'] = addr['streetAddress1']
            if addr.get('streetAddress2'):
                vals['street2'] = addr['streetAddress2']
            if addr.get('city'):
                vals['city'] = addr['city']
            if addr.get('postalCode'):
                vals['zip'] = addr['postalCode']
            if addr.get('mainDivision'):
                country = partner.country_id or self.env.ref('base.us')
                state = self.env['res.country.state'].search([
                    ('country_id', '=', country.id), ('code', '=', addr['mainDivision'])], limit=1)
                if state:
                    vals['state_id'] = state.id
            partner.with_context(vertex_validating=True).write(vals)
            partner.message_post(body=_("Address cleansed by Vertex O Series (Tax Area ID %s).",
                                        vals['vertex_tax_area_id'] or '-'))
            updated += 1
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': _("Vertex Address Cleansing"),
                'message': _("%s address(es) validated.", updated),
                'type': 'success',
                'next': {'type': 'ir.actions.client', 'tag': 'soft_reload'},
            },
        }
