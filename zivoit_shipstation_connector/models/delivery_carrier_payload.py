"""Translation of Odoo data into ShipStation payloads (API V1 and V2)."""
import re

from odoo import models


class DeliveryCarrier(models.Model):
    _inherit = 'delivery.carrier'

    # -- Shared pieces -------------------------------------------------------

    def _ss_ounces(self, weight):
        """Database weight unit to ounces. Carriers refuse zero: 0.1 oz minimum."""
        unit = self.env['product.template']._get_weight_uom_id_from_ir_config_parameter()
        return max(0.1, round(unit._compute_quantity(weight or 0.0, self.env.ref('uom.product_uom_oz'), round=False), 2))

    def _ss_parcel(self, parcel, package_type, options):
        """Version-neutral description of one parcel."""
        dimensions = package_type._ss_dimensions()
        package = options['package']
        if not dimensions and package.length and package.width and package.height:
            dimensions = (package.length, package.width, package.height)
        customs = [{
            'description': line.product_id.name[:100],
            'sku': line.product_id.default_code or '',
            'quantity': int(line.qty),
            'value': round(line.monetary_value, 2),
            'hs_code': line.product_id.hs_code or '',
            'origin': line.country_of_origin or '',
            'weight': self._ss_ounces(line.product_id.weight),
        } for line in parcel.commodities]
        declared = sum(line['quantity'] * line['value'] for line in customs) or parcel.total_cost
        return {
            'name': parcel.name or '',
            'weight': self._ss_ounces(parcel.weight),
            'dimensions': dimensions,
            'code': (package_type.package_carrier_type == 'zivoit_shipstation' and package_type.shipper_package_code)
                    or package.code or 'package',
            'insured': round(declared * (self.shipping_insurance or 100) / 100, 2) if options['insurance'] != 'none' else 0.0,
            'customs': customs,
        }

    @staticmethod
    def _ss_clean_phone(phone):
        return re.sub(r'[^0-9+x ]', '', phone or '').strip()

    def _ss_address(self, partner, account):
        commercial = partner.commercial_partner_id
        company = commercial.name if commercial.is_company else ''
        name = partner.name or commercial.name or ''
        return {
            'name': name,
            'company': company or '',
            'phone': self._ss_clean_phone(
                partner.phone or commercial.phone or account.fallback_phone or '0000000000'),
            'email': partner.email or '',
            'street1': partner.street or '',
            'street2': partner.street2 or '',
            'city': partner.city or '',
            'state': partner.state_id.code or '',
            'zip': partner.zip or '',
            'country': partner.country_id.code or '',
        }

    # -- API V2 --------------------------------------------------------------

    def _ss_v2_address(self, partner, account):
        data = self._ss_address(partner, account)
        address = {
            'name': data['name'], 'phone': data['phone'],
            'address_line1': data['street1'], 'city_locality': data['city'],
            'state_province': data['state'] or data['city'], 'postal_code': data['zip'],
            'country_code': data['country'], 'address_residential_indicator': 'unknown',
        }
        optional = {'company_name': data['company'], 'address_line2': data['street2'], 'email': data['email']}
        address.update({key: value for key, value in optional.items() if value})
        return address

    def _ss_v2_shipment(self, context):
        """Shipment object used to rate, export and label."""
        account, options, currency = context['account'], context['options'], context['currency'].lower()
        shipment = {
            'ship_to': self._ss_v2_address(context['ship_to'], account),
            'return_to': self._ss_v2_address(context['origin'], account),
            'ship_date': f"{context['date']}T00:00:00Z",
            'confirmation': options['confirmation'],
            'insurance_provider': options['insurance'],
            'tags': [{'name': 'Odoo'}],
            'packages': [],
        }
        if context['location']:
            shipment['warehouse_id'] = context['location'].external_id
        else:
            shipment['ship_from'] = shipment['return_to']
        if self.ss_saturday:
            shipment['advanced_options'] = {'saturday_delivery': True}
        for index, parcel in enumerate(context['parcels'], start=1):
            package = {
                'package_code': parcel['code'],
                'weight': {'value': parcel['weight'], 'unit': 'ounce'},
                'label_messages': {
                    'reference1': str(context['number'])[:35], 'reference2': str(context['reference'])[:35],
                    'reference3': f"{index}/{len(context['parcels'])}"},
            }
            if parcel['dimensions']:
                length, width, height = parcel['dimensions']
                package['dimensions'] = {'unit': 'inch', 'length': length, 'width': width, 'height': height}
            if parcel['insured']:
                package['insured_value'] = {'currency': currency, 'amount': parcel['insured']}
            if context['international']:
                package['products'] = [{key: value for key, value in {
                    'description': line['description'], 'quantity': line['quantity'], 'sku': line['sku'],
                    'value': {'currency': currency, 'amount': line['value']},
                    'weight': {'value': line['weight'], 'unit': 'ounce'},
                    'harmonized_tariff_code': line['hs_code'], 'country_of_origin': line['origin'],
                }.items() if value} for line in parcel['customs']]
            shipment['packages'].append(package)
        if context['international']:
            shipment['customs'] = {
                'contents': self.ss_customs_contents or 'merchandise',
                'non_delivery': self.ss_customs_non_delivery or 'return_to_sender',
            }
        return shipment

    def _ss_v2_order_part(self, context, lines, sale):
        """Extra keys which make the shipment readable as an order in ShipStation."""
        currency = context['currency'].lower()
        options = context['options']
        part = {
            'create_sales_order': True,
            'shipment_status': 'pending',
            'shipment_number': str(context['number'])[:50],
            'items': [{key: value for key, value in {
                'name': line['product'].display_name[:200], 'sku': line['product'].default_code,
                'quantity': line['quantity'], 'unit_price': line['price'],
                'product_id': line['product'].ss_product_ref, 'upc': line['product'].barcode,
                'weight': {'value': self._ss_ounces(line['product'].weight), 'unit': 'ounce'},
            }.items() if value} for line in lines],
        }
        if options['strategy'] == 'service' and options['service']:
            part.update(carrier_id=options['service'].carrier_id.external_id, service_code=options['service'].code)
        if sale:
            part.update(
                external_order_id=sale.name,
                amount_paid={'currency': currency, 'amount': sale.amount_total},
                tax_paid={'currency': currency, 'amount': sale.amount_tax},
                shipping_paid={'currency': currency, 'amount': sum(
                    line.price_subtotal for line in sale.order_line if line.is_delivery)})
        return part

    # -- API V1 --------------------------------------------------------------

    def _ss_v1_address(self, partner, account):
        data = self._ss_address(partner, account)
        return {
            'name': data['name'], 'company': data['company'], 'street1': data['street1'], 'street2': data['street2'],
            'city': data['city'], 'state': data['state'], 'postalCode': data['zip'], 'country': data['country'],
            'phone': data['phone'],
        }

    def _ss_v1_parcel(self, context, parcel):
        """Weight, size, insurance and customs, common to orders and labels."""
        options = context['options']
        values = {
            'packageCode': parcel['code'],
            'confirmation': options['confirmation'],
            'weight': {'value': parcel['weight'], 'units': 'ounces'},
        }
        if parcel['dimensions']:
            length, width, height = parcel['dimensions']
            values['dimensions'] = {'units': 'inches', 'length': length, 'width': width, 'height': height}
        if parcel['insured']:
            values['insuranceOptions'] = {
                'provider': {'x_cover': 'xcover'}.get(options['insurance'], options['insurance']),
                'insureShipment': True, 'insuredValue': parcel['insured']}
        if context['international']:
            values['internationalOptions'] = {
                'contents': self.ss_customs_contents or 'merchandise',
                'nonDelivery': self.ss_customs_non_delivery or 'return_to_sender',
                'customsItems': [{
                    'description': line['description'], 'quantity': line['quantity'],
                    'value': round(line['value'] * line['quantity'], 2),
                    'harmonizedTariffCode': line['hs_code'], 'countryOfOrigin': line['origin'],
                } for line in parcel['customs']]}
        return values

    def _ss_v1_advanced(self, context, reference):
        advanced = {'customField1': reference, 'customField2': context['reference']}
        if context['location']:
            advanced['warehouseId'] = int(context['location'].external_id)
        if self.ss_saturday:
            advanced['saturdayDelivery'] = True
        return advanced

    def _ss_v1_order(self, context, lines, sale, key):
        """Full order for ``/orders/createorder`` (V1 replaces the whole resource on update)."""
        account, options = context['account'], context['options']
        parcels = context['parcels']
        whole = dict(parcels[0])
        if len(parcels) > 1:
            whole.update(
                weight=round(sum(p['weight'] for p in parcels), 2), dimensions=None,
                insured=round(sum(p['insured'] for p in parcels), 2),
                customs=[line for p in parcels for line in p['customs']])
        order = {
            'orderNumber': str(context['number'])[:50],
            'orderKey': key,
            'orderDate': str(sale.date_order if sale else context['date']),
            'orderStatus': 'awaiting_shipment',
            'customerEmail': context['ship_to'].email or '',
            'billTo': self._ss_v1_address(sale.partner_invoice_id if sale else context['ship_to'], account),
            'shipTo': self._ss_v1_address(context['ship_to'], account),
            'items': [{
                'lineItemKey': line['key'], 'sku': line['product'].default_code or '',
                'name': line['product'].display_name[:200], 'quantity': line['quantity'], 'unitPrice': line['price'],
                'upc': line['product'].barcode or None,
                'weight': {'value': self._ss_ounces(line['product'].weight), 'units': 'ounces'},
            } for line in lines],
            'amountPaid': sale.amount_total if sale else 0,
            'taxAmount': sale.amount_tax if sale else 0,
            'shippingAmount': sum(l.price_subtotal for l in sale.order_line if l.is_delivery) if sale else 0,
            'advancedOptions': dict(self._ss_v1_advanced(context, context['reference']), source='Odoo'),
        }
        store = account.store_ids.filtered('export_store')[:1]
        if store:
            order['advancedOptions']['storeId'] = int(store.external_id)
        order.update(self._ss_v1_parcel(context, whole))
        if options['strategy'] == 'service' and options['service']:
            order.update(carrierCode=options['service'].carrier_id.code, serviceCode=options['service'].code)
        return order

    def _ss_v1_label(self, context, parcel, rate, reference):
        account = context['account']
        payload = {
            'carrierCode': rate['carrier_code'], 'serviceCode': rate['service_code'],
            'shipDate': str(context['date']),
            'shipFrom': self._ss_v1_address(context['origin'], account),
            'shipTo': self._ss_v1_address(context['ship_to'], account),
            'advancedOptions': self._ss_v1_advanced(context, reference),
        }
        payload.update(self._ss_v1_parcel(context, parcel))
        return payload

    # -- Rates ---------------------------------------------------------------

    def _ss_request_rates(self, context, shipment_id=False):
        """Ask every allowed carrier. Returns (rates sorted by price, messages)."""
        account, options = context['account'], context['options']
        carriers = options['carriers'].filtered(lambda c: c.send_rates and c.active)
        if not carriers:
            return [], []
        codes = [options['service'].code] if options['strategy'] == 'service' and options['service'] else None
        if account.api_version == 'v2':
            rates, errors = account._call(
                'rates', carriers.mapped('external_id'), shipment=None if shipment_id else self._ss_v2_shipment(context),
                shipment_id=shipment_id or None, service_codes=codes, currency=account.currency_id.name)
        else:
            rates, errors = self._ss_v1_rates(context, carriers, codes)
        return sorted(rates, key=lambda r: (not r['valid'], r['amount'])), errors

    def _ss_v1_rates(self, context, carriers, codes):
        """V1 rates one parcel at a time: add up the parcels per service."""
        ship_to, origin = context['ship_to'], context['origin']
        totals, errors = {}, []
        for parcel in context['parcels']:
            request = {
                'packageCode': parcel['code'],
                'fromPostalCode': origin.zip or '', 'toCountry': ship_to.country_id.code or '',
                'toPostalCode': ship_to.zip or '', 'toState': ship_to.state_id.code or '', 'toCity': ship_to.city or '',
                'weight': {'value': parcel['weight'], 'units': 'ounces'},
                'confirmation': context['options']['confirmation'],
                'residential': not ship_to.commercial_partner_id.is_company,
            }
            if parcel['dimensions']:
                length, width, height = parcel['dimensions']
                request['dimensions'] = {'units': 'inches', 'length': length, 'width': width, 'height': height}
            rates, messages = context['account']._call('rates', carriers.mapped('code'), request, service_codes=codes)
            errors += messages
            for rate in rates:
                totals.setdefault((rate['carrier_code'], rate['service_code']), []).append(rate)
        result = []
        for group in totals.values():
            if len(group) == len(context['parcels']):  # the service accepts every parcel
                result.append(dict(group[0], amount=sum(rate['amount'] for rate in group)))
        return result, list(dict.fromkeys(errors))
