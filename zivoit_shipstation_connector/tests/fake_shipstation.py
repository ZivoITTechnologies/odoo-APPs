"""A small in-memory ShipStation, following the public V1 and V2 API contracts.

It validates what the connector sends (missing fields are refused, as ShipStation does),
so that the tests check the payloads and not only the happy path.
"""
import base64
import io
import json
import re
from urllib.parse import parse_qsl, urlparse

from PIL import Image

RATE_TABLE = [
    # carrier, code, carrier name, service, name, base, per oz, days
    ('se-101', 'stamps_com', 'USPS', 'usps_ground_advantage', 'USPS Ground Advantage', 5.40, 0.045, 4),
    ('se-101', 'stamps_com', 'USPS', 'usps_priority_mail', 'USPS Priority Mail', 8.10, 0.075, 2),
    ('se-102', 'ups', 'UPS', 'ups_ground', 'UPS Ground', 9.85, 0.040, 3),
    ('se-102', 'ups', 'UPS', 'ups_next_day_air', 'UPS Next Day Air', 38.20, 0.110, 1),
    ('se-103', 'fedex', 'FedEx', 'fedex_home_delivery', 'FedEx Home Delivery', 10.45, 0.041, 3),
    ('se-103', 'fedex', 'FedEx', 'fedex_2day', 'FedEx 2Day', 21.60, 0.085, 2),
]


def sample_pdf(text='SAMPLE'):
    image = Image.new('RGB', (400, 600), 'white')
    output = io.BytesIO()
    image.save(output, format='PDF')
    return output.getvalue()


class FakeShipStation:
    host = 'https://api.shipstation.com'

    def __init__(self, host=None):
        self.host = host or self.host
        self.calls = []
        self.shipments = {}
        self.rates = {}
        self.labels = {}
        self.orders = {}
        self.v1_shipments = {}
        self.webhooks = {}
        self.store_orders = []
        self.fulfillments = []
        self.jwks = {'keys': []}
        self.sequence = 1000
        self.fail_next = []       # list of (status, headers, body) or 'timeout' / 'lost'
        self.tracking = {}

    def next_id(self):
        self.sequence += 1
        return self.sequence

    def count(self, method, path):
        return sum(1 for m, p, _payload in self.calls if m == method and re.fullmatch(path, p))

    def last(self, method, path):
        return next(payload for m, p, payload in reversed(self.calls) if m == method and re.fullmatch(path, p))

    # -- entry point ---------------------------------------------------------

    def handle(self, method, url, params=None, payload=None, headers=None, auth=None):
        """Returns (status, headers, bytes)."""
        parsed = urlparse(url)
        path = parsed.path
        params = dict(parse_qsl(parsed.query), **{k: str(v) for k, v in (params or {}).items()})
        self.calls.append((method, path, payload if payload is not None else params))
        failure = None
        if self.fail_next and re.fullmatch(self.fail_next[0][0], path):
            failure = self.fail_next.pop(0)[1]
            if failure == 'timeout':
                return 'timeout'
            if failure != 'lost':
                status, extra, body = failure
                return status, extra, json.dumps(body).encode()
        if path == '/jwks':
            status, body = 200, self.jwks
        elif path.startswith('/files/'):
            return 200, {}, sample_pdf()
        elif path.startswith('/v2/'):
            if (headers or {}).get('api-key') != 'good-key':
                status, body = self.error('Invalid API key', 'unauthorized', 401)
            else:
                status, body = self.v2(method, path[3:], params, payload or {})
        elif auth != ('good-key', 'good-secret'):
            status, body = 401, {'message': 'Invalid API credentials'}
        else:
            status, body = self.v1(method, path, params, payload or {})
        if failure == 'lost':  # processed, but the answer never arrives
            return 'timeout'
        return status, {}, json.dumps(body).encode() if body is not None else b''

    @staticmethod
    def error(message, code='invalid_field_value', status=400, field=None):
        return status, {'request_id': 'x', 'errors': [{
            'error_source': 'ShipStation', 'error_type': 'validation', 'error_code': code, 'message': message,
            **({'field_name': field} if field else {})}]}

    # -- V2 ------------------------------------------------------------------

    def v2_carriers(self):
        carriers = {}
        for carrier_id, code, name, service, service_name, *_rest in RATE_TABLE:
            carrier = carriers.setdefault(carrier_id, {
                'carrier_id': carrier_id, 'carrier_code': code, 'account_number': f'{code}-1', 'nickname': name,
                'friendly_name': name, 'requires_funded_amount': code == 'stamps_com',
                'balance': 184.35 if code == 'stamps_com' else 0.0, 'send_rates': True, 'services': [], 'packages': [
                    {'package_code': 'package', 'name': 'Package'},
                    {'package_code': f'{code}_small_box', 'name': 'Small Box',
                     'dimensions': {'unit': 'inch', 'length': 9, 'width': 6, 'height': 2}}], 'options': []})
            carrier['services'].append({
                'carrier_id': carrier_id, 'carrier_code': code, 'service_code': service, 'name': service_name,
                'domestic': True, 'international': False, 'is_multi_package_supported': code != 'stamps_com'})
        return list(carriers.values())

    def check_v2_shipment(self, shipment):
        if bool(shipment.get('warehouse_id')) == bool(shipment.get('ship_from')):
            return 'One of warehouse_id or ship_from is required'
        for key in ('ship_to', 'return_to', 'ship_from'):
            address = shipment.get(key)
            if address is None and key == 'ship_from':
                continue
            for field in ('name', 'phone', 'address_line1', 'city_locality', 'state_province', 'postal_code',
                          'country_code', 'address_residential_indicator'):
                if not (address or {}).get(field):
                    return f'{key}.{field} is required'
        if not shipment.get('packages'):
            return 'packages is required'
        for package in shipment['packages']:
            weight = package.get('weight') or {}
            if not weight.get('value') or weight.get('unit') not in ('pound', 'ounce', 'gram', 'kilogram'):
                return 'packages.weight is required'
            if package.get('insured_value') and shipment.get('insurance_provider') in (None, 'none'):
                return 'insurance_provider is required with insured_value'
        if any(not isinstance(tag, dict) or not tag.get('name') for tag in shipment.get('tags', [])):
            return 'tags must be objects'
        return None

    def make_label(self, shipment_id, carrier_id, carrier_code, service, amount, test=False, external=None, is_return=False):
        label_id = f'se-{self.next_id()}'
        shipment = self.shipments.get(shipment_id) or {}
        tracking = {'stamps_com': '94001118992234', 'ups': '1Z999AA101234', 'fedex': '7946448'}[carrier_code] + str(self.sequence)
        packages = shipment.get('packages') or [{}]
        self.labels[label_id] = {
            'label_id': label_id, 'status': 'completed', 'shipment_id': shipment_id,
            'external_shipment_id': external or shipment.get('external_shipment_id'), 'external_order_id': None,
            'ship_date': (shipment.get('ship_date') or '2026-12-29')[:10] + 'T00:00:00Z', 'created_at': '2026-12-29T05:00:00Z',
            'shipment_cost': {'currency': 'usd', 'amount': round(amount, 2)}, 'insurance_cost': {'currency': 'usd', 'amount': 0.0},
            'tracking_number': tracking, 'is_return_label': is_return, 'rma_number': None, 'is_international': False,
            'batch_id': '', 'carrier_id': carrier_id, 'service_code': service, 'package_code': 'package', 'voided': False,
            'voided_at': None, 'label_format': 'pdf', 'label_layout': '4x6', 'trackable': True, 'carrier_code': carrier_code,
            'tracking_status': 'in_transit', 'tracking_url': f'https://track.example.com/{tracking}',
            'label_download': {ext: f'{self.host}/files/{label_id}.pdf' for ext in ('pdf', 'href')},
            'form_download': None, 'test_label': test,
            'packages': [{'package_id': i, 'tracking_number': tracking if not i else f'{tracking}-{i}'} for i in range(len(packages))],
        }
        return self.labels[label_id]

    def v2(self, method, path, params, payload):
        parts = path.strip('/').split('/')
        if path == '/carriers':
            return 200, {'carriers': self.v2_carriers(), 'request_id': 'x', 'errors': []}
        if path == '/warehouses':
            return 200, {'warehouses': [{'warehouse_id': 'se-501', 'is_default': True, 'name': 'Main Warehouse', 'origin_address': {
                'name': 'Main', 'phone': '5550100', 'address_line1': '250 Executive Park Blvd', 'city_locality': 'San Francisco',
                'state_province': 'CA', 'postal_code': '94134', 'country_code': 'US', 'address_residential_indicator': 'no'}}]}
        if path == '/products':
            return 200, {'products': [
                {'product_id': 'p-1', 'sku': 'SS-LAMP', 'name': 'Lamp', 'active': True},
                {'product_id': 'p-2', 'sku': 'SS-GHOST', 'name': 'Ghost', 'active': True}], 'page': 1, 'pages': 1, 'total': 2}
        if path == '/shipments' and method == 'POST':
            shipment = payload['shipments'][0]
            message = self.check_v2_shipment(shipment)
            external = shipment.get('external_shipment_id')
            if not message and any(s.get('external_shipment_id') == external for s in self.shipments.values()):
                message = 'external_shipment_id already exists'
            if message:
                return 200, {'has_errors': True, 'shipments': [{'errors': [message]}]}
            shipment_id = f'se-{self.next_id()}'
            self.shipments[shipment_id] = dict(shipment, status='pending')
            return 200, {'has_errors': False, 'shipments': [{'shipment_id': shipment_id, 'errors': []}]}
        if parts[0] == 'shipments' and parts[-1] == 'cancel':
            self.shipments[parts[1]]['status'] = 'cancelled'
            return 200, None
        if path == '/rates':
            shipment_id = payload.get('shipment_id')
            if shipment_id:
                shipment = self.shipments[shipment_id]
            else:
                shipment = payload.get('shipment') or {}
                message = self.check_v2_shipment(shipment)
                if message:
                    return self.error(message)
                shipment_id = f'se-{self.next_id()}'
                self.shipments[shipment_id] = dict(shipment, status='rated')
            options = payload.get('rate_options') or {}
            if not options.get('carrier_ids'):
                return self.error('carrier_ids is required')
            ounces = sum(p['weight']['value'] for p in shipment['packages'])
            rates = []
            for carrier_id, code, name, service, service_name, base, per_ounce, days in RATE_TABLE:
                if carrier_id not in options['carrier_ids'] or service not in options.get('service_codes', [service]):
                    continue
                rate_id = f'se-{self.next_id()}'
                amount = round(base + per_ounce * ounces, 2)
                refused = code == 'stamps_com' and ounces > 1120
                self.rates[rate_id] = (shipment_id, carrier_id, code, service, amount)
                zero = {'currency': 'usd', 'amount': 0.0}
                rates.append({
                    'rate_id': rate_id, 'rate_type': 'shipment', 'carrier_id': carrier_id,
                    'shipping_amount': {'currency': 'usd', 'amount': amount}, 'insurance_amount': zero,
                    'confirmation_amount': zero, 'other_amount': zero, 'zone': 5, 'package_type': 'package',
                    'delivery_days': days, 'guaranteed_service': service == 'ups_next_day_air',
                    'estimated_delivery_date': f'2027-01-{days:02d}T00:00:00Z', 'negotiated_rate': False,
                    'service_type': service_name, 'service_code': service, 'trackable': True, 'carrier_code': code,
                    'carrier_nickname': name, 'carrier_friendly_name': name, 'warning_messages': [],
                    'validation_status': 'invalid' if refused else 'valid',
                    'error_messages': ['Weight exceeds the 70 lb limit'] if refused else [],
                })
            return 200, {'shipment_id': shipment_id, 'rate_response': {
                'rates': rates, 'invalid_rates': [], 'shipment_id': shipment_id, 'status': 'completed', 'errors': []}}
        if parts[0] == 'labels':
            return self.v2_labels(method, parts, params, payload)
        if path == '/fulfillments':
            return 200, {'fulfillments': self.fulfillments, 'page': 1, 'pages': 1}
        if path == '/manifests':
            if not all(payload.get(k) for k in ('carrier_id', 'warehouse_id', 'ship_date')):
                return self.error('warehouse_id is required')
            return 200, {'manifests': [{
                'manifest_id': f'se-{self.next_id()}', 'shipments': len(payload['label_ids']), 'submission_id': '9475711899564878915476',
                'manifest_download': {'href': f'{self.host}/files/manifest.pdf'}}], 'errors': [], 'request_id': 'x'}
        if parts[:2] == ['environment', 'webhooks']:
            if method == 'GET':
                return 200, [dict(hook, webhook_id=key) for key, hook in self.webhooks.items()]
            if method == 'POST':
                if not (payload.get('name') and payload.get('event') and payload.get('url')):
                    return self.error('name is required')
                key = f'se-{self.next_id()}'
                self.webhooks[key] = payload
                return 200, dict(payload, webhook_id=key)
            self.webhooks.pop(parts[2], None)
            return 204, None
        return self.error('Not found', 'not_found', 404)

    def v2_labels(self, method, parts, params, payload):
        if len(parts) == 1 and method == 'GET':
            return 200, {'labels': list(self.labels.values()), 'page': 1, 'pages': 1, 'total': len(self.labels)}
        if len(parts) == 1:
            shipment = payload.get('shipment') or {}
            message = self.check_v2_shipment(shipment)
            if message or not shipment.get('service_code'):
                return self.error(message or 'service_code is required')
            row = next(r for r in RATE_TABLE if r[3] == shipment['service_code'])
            shipment_id = f'se-{self.next_id()}'
            self.shipments[shipment_id] = dict(shipment, status='label_purchased')
            ounces = sum(p['weight']['value'] for p in shipment['packages'])
            test = payload.get('test_label')
            return 200, self.make_label(shipment_id, row[0], row[1], row[3], 0 if test else row[5] + row[6] * ounces, test)
        if parts[1] == 'rates':
            rate = self.rates.get(parts[2])
            if not rate:
                return self.error('Rate not found', 'not_found', 404)
            return 200, self.make_label(*rate)
        label = self.labels.get(parts[1])
        if not label:
            return self.error('Label not found', 'not_found', 404)
        if len(parts) == 2:
            return 200, label
        if parts[2] == 'void':
            if label['voided']:
                return 200, {'approved': False, 'message': 'Already voided', 'reason_code': 'label_already_voided'}
            label.update(voided=True, status='voided')
            return 200, {'approved': True, 'message': 'This label has been voided.'}
        if parts[2] == 'return':
            return 200, self.make_label(
                label['shipment_id'], label['carrier_id'], label['carrier_code'], label['service_code'],
                label['shipment_cost']['amount'], is_return=True, external='')
        return 200, self.tracking.get(label['label_id']) or {
            'tracking_number': label['tracking_number'], 'status_code': 'UN', 'carrier_status_code': '',
            'estimated_delivery_date': None, 'events': []}

    # -- V1 ------------------------------------------------------------------

    def v1(self, method, path, params, payload):
        if path == '/carriers':
            return 200, [{'name': c['friendly_name'], 'code': c['carrier_code'], 'accountNumber': c['account_number'],
                          'requiresFundedAccount': c['requires_funded_amount'], 'balance': c['balance'], 'nickname': c['nickname']}
                         for c in self.v2_carriers()]
        if path == '/carriers/listservices':
            return 200, [{'carrierCode': r[1], 'code': r[3], 'name': r[4], 'domestic': True, 'international': False}
                         for r in RATE_TABLE if r[1] == params['carrierCode']]
        if path == '/carriers/listpackages':
            return 200, [{'carrierCode': params['carrierCode'], 'code': 'package', 'name': 'Package'}]
        if path == '/warehouses':
            return 200, [{'warehouseId': 501, 'warehouseName': 'Main', 'isDefault': True, 'originAddress': {
                'street1': '250 Executive Park Blvd', 'city': 'San Francisco', 'state': 'CA', 'postalCode': '94134', 'country': 'US'}}]
        if path == '/stores':
            return 200, [{'storeId': 77, 'storeName': 'Amazon US', 'marketplaceName': 'Amazon', 'active': True},
                         {'storeId': 78, 'storeName': 'Manual Orders', 'marketplaceName': 'ShipStation', 'active': True}]
        if path == '/products':
            return 200, {'products': [{'productId': 9, 'sku': 'SS-LAMP', 'name': 'Lamp', 'active': True}], 'pages': 1}
        if path == '/shipments/getrates':
            for key in ('carrierCode', 'fromPostalCode', 'toCountry', 'toPostalCode', 'weight'):
                if not payload.get(key):
                    return 400, {'message': f'{key} is required'}
            ounces = payload['weight']['value']
            return 200, [{'serviceName': r[4], 'serviceCode': r[3], 'shipmentCost': round(r[5] + r[6] * ounces, 2), 'otherCost': 0.0}
                         for r in RATE_TABLE if r[1] == payload['carrierCode']]
        if path == '/orders/createorder':
            for key in ('orderNumber', 'orderDate', 'orderStatus', 'billTo', 'shipTo'):
                if not payload.get(key):
                    return 400, {'message': f'{key} is required'}
            order_id = next((k for k, o in self.orders.items() if o['orderKey'] == payload['orderKey']), None) or self.next_id()
            self.orders[order_id] = dict(payload, orderId=order_id)
            return 200, self.orders[order_id]
        if path == '/orders' and method == 'GET':
            return 200, {'orders': self.store_orders, 'page': 1, 'pages': 1, 'total': len(self.store_orders)}
        if path == '/orders/markasshipped':
            return 200, {'orderId': payload['orderId']}
        if path.startswith('/orders/') and method == 'DELETE':
            self.orders.pop(int(path.rsplit('/', 1)[1]), None)
            return 200, {'success': True}
        if path in ('/orders/createlabelfororder', '/shipments/createlabel'):
            needed = ['carrierCode', 'serviceCode', 'weight', 'shipDate']
            needed += ['orderId'] if 'order' in path.rsplit('/', 1)[1] else ['shipFrom', 'shipTo']
            for key in needed:
                if not payload.get(key):
                    return 400, {'message': f'{key} is required'}
            row = next(r for r in RATE_TABLE if r[3] == payload['serviceCode'])
            shipment_id = self.next_id()
            shipment = {
                'shipmentId': shipment_id, 'orderId': payload.get('orderId'), 'trackingNumber': f'1Z999AA1{shipment_id}',
                'shipmentCost': round(row[5] + row[6] * payload['weight']['value'], 2), 'insuranceCost': 0.0,
                'carrierCode': row[1], 'serviceCode': row[3], 'shipDate': payload['shipDate'], 'voided': False,
                'advancedOptions': payload.get('advancedOptions'), 'labelData': base64.b64encode(sample_pdf()).decode(), 'formData': None}
            self.v1_shipments[shipment_id] = shipment
            keep = ('shipmentId', 'shipmentCost', 'insuranceCost', 'trackingNumber', 'labelData', 'formData')
            return 200, {key: shipment[key] for key in keep}
        if path == '/shipments':
            found = [s for s in self.v1_shipments.values() if not params.get('orderId') or str(s['orderId']) == params['orderId']]
            return 200, {'shipments': [dict(s, labelData=None) for s in found], 'page': 1, 'pages': 1}
        if path == '/shipments/voidlabel':
            self.v1_shipments[payload['shipmentId']]['voided'] = True
            return 200, {'approved': True, 'message': 'Label voided successfully'}
        if path == '/webhooks':
            return 200, {'webhooks': [{'WebHookID': key, 'HookType': h['event'], 'Url': h['target_url']} for key, h in self.webhooks.items()]}
        if path == '/webhooks/subscribe':
            key = self.next_id()
            self.webhooks[key] = payload
            return 201, {'id': key}
        if path.startswith('/webhooks/') and method == 'DELETE':
            self.webhooks.pop(int(path.rsplit('/', 1)[1]), None)
            return 200, None
        return 404, {'message': 'Not found'}
