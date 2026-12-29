from odoo import api, fields, models


class ShipStationCarrier(models.Model):
    _name = 'zivoit.shipstation.carrier'
    _description = 'ShipStation Carrier'
    _order = 'name, id'

    account_id = fields.Many2one('zivoit.shipstation.account', required=True, ondelete='cascade', index=True)
    company_id = fields.Many2one(related='account_id.company_id', store=True)
    currency_id = fields.Many2one(related='account_id.currency_id')
    external_id = fields.Char('ShipStation ID', required=True, readonly=True)
    code = fields.Char(readonly=True)
    name = fields.Char(required=True)
    nickname = fields.Char(readonly=True)
    account_number = fields.Char(readonly=True)
    requires_funds = fields.Boolean('Prepaid', readonly=True)
    balance = fields.Monetary(readonly=True)
    send_rates = fields.Boolean('Gives Rates', default=True, readonly=True)
    active = fields.Boolean(default=True)
    service_ids = fields.One2many('zivoit.shipstation.service', 'carrier_id', 'Services')
    service_count = fields.Integer(compute='_compute_service_count')

    _external_uniq = models.Constraint('UNIQUE(account_id, external_id)', 'This carrier already exists.')

    @api.depends('service_ids')
    def _compute_service_count(self):
        for carrier in self:
            carrier.service_count = len(carrier.service_ids)

    @api.depends('name', 'nickname')
    def _compute_display_name(self):
        for carrier in self:
            nickname = carrier.nickname
            carrier.display_name = (
                f'{carrier.name} ({nickname})' if nickname and nickname != carrier.name else carrier.name)


class ShipStationService(models.Model):
    _name = 'zivoit.shipstation.service'
    _description = 'ShipStation Service'
    _order = 'carrier_id, name, id'

    carrier_id = fields.Many2one('zivoit.shipstation.carrier', required=True, ondelete='cascade', index=True)
    account_id = fields.Many2one(related='carrier_id.account_id', store=True, index=True)
    company_id = fields.Many2one(related='carrier_id.company_id', store=True)
    code = fields.Char(required=True, readonly=True)
    name = fields.Char(required=True)
    domestic = fields.Boolean(readonly=True)
    international = fields.Boolean(readonly=True)
    multi_package = fields.Boolean('Multi-package', readonly=True)
    active = fields.Boolean(default=True)

    _code_uniq = models.Constraint('UNIQUE(carrier_id, code)', 'This service already exists.')

    @api.depends('name', 'carrier_id.name')
    def _compute_display_name(self):
        for service in self:
            carrier = service.carrier_id.name or ''
            service.display_name = service.name if service.name.lower().startswith(carrier.lower()) else f'{carrier} {service.name}'


class ShipStationPackage(models.Model):
    _name = 'zivoit.shipstation.package'
    _description = 'ShipStation Package Type'
    _order = 'carrier_id, name, id'

    account_id = fields.Many2one('zivoit.shipstation.account', required=True, ondelete='cascade', index=True)
    company_id = fields.Many2one(related='account_id.company_id', store=True)
    carrier_id = fields.Many2one('zivoit.shipstation.carrier', ondelete='cascade')
    code = fields.Char(required=True)
    name = fields.Char(required=True)
    length = fields.Float('Length (in)')
    width = fields.Float('Width (in)')
    height = fields.Float('Height (in)')
    active = fields.Boolean(default=True)

    @api.depends('name', 'carrier_id.name')
    def _compute_display_name(self):
        for package in self:
            package.display_name = f'{package.carrier_id.name} - {package.name}' if package.carrier_id else package.name


class ShipStationWarehouse(models.Model):
    _name = 'zivoit.shipstation.warehouse'
    _description = 'ShipStation Ship-from Location'
    _order = 'is_default desc, name, id'

    account_id = fields.Many2one('zivoit.shipstation.account', required=True, ondelete='cascade', index=True)
    company_id = fields.Many2one(related='account_id.company_id', store=True)
    external_id = fields.Char('ShipStation ID', required=True, readonly=True)
    name = fields.Char(required=True, readonly=True)
    address = fields.Char(readonly=True)
    is_default = fields.Boolean('Default', readonly=True)
    warehouse_id = fields.Many2one(
        'stock.warehouse', 'Odoo Warehouse', domain="[('company_id', '=', company_id)]",
        help="Deliveries of this warehouse ship from this location. "
             "Without a mapping, the address of the Odoo warehouse is sent instead.")
    active = fields.Boolean(default=True)

    _external_uniq = models.Constraint('UNIQUE(account_id, external_id)', 'This location already exists.')
