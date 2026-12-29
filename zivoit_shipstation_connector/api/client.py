"""Thin HTTP clients for the two public ShipStation APIs.

They know nothing about Odoo records: they receive plain dictionaries and return
plain dictionaries, always in the same normalised shape whatever the API version.
"""
import base64
import json
import logging
import time
from urllib.parse import urlparse

import requests

_logger = logging.getLogger(__name__)

V1_URL = 'https://ssapi.shipstation.com'
V2_URL = 'https://api.shipstation.com'
JWKS_URL = 'https://api.shipengine.com/jwks'
TRUSTED_DOMAINS = ('shipstation.com', 'shipengine.com')

TIMEOUT = (10, 45)
PAGE_SIZE = 100
MAX_PAGES = 200


class ShipStationError(Exception):
    """ShipStation answered with an error."""

    def __init__(self, message, status=None, code=None, retryable=False):
        super().__init__(message)
        self.message = message
        self.status = status
        self.code = code
        self.retryable = retryable


class ShipStationRateLimit(ShipStationError):
    """Too many requests: ``retry_after`` tells how many seconds to wait."""

    def __init__(self, message, retry_after=60):
        super().__init__(message, status=429, code='rate_limit_exceeded', retryable=True)
        self.retry_after = retry_after


class ShipStationTimeout(ShipStationError):
    """No answer: we cannot know whether ShipStation processed the request."""

    def __init__(self, message):
        super().__init__(message, code='timeout', retryable=True)


def get_client(version, **kwargs):
    return (ShipStationV1 if version == 'v1' else ShipStationV2)(**kwargs)


def _number(value):
    if isinstance(value, dict):
        value = value.get('amount')
    try:
        return float(value or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _currency(value):
    return (value.get('currency') or '').upper() if isinstance(value, dict) else ''


class BaseClient:
    version = None
    default_url = None

    def __init__(self, api_key, api_secret=None, base_url=None, max_wait=5, logger=None):
        """
        :param max_wait: how long (seconds) we accept to sleep on a rate limit
        :param logger: callable receiving one dict per HTTP call
        """
        self.api_key = api_key or ''
        self.api_secret = api_secret or ''
        self.base_url = (base_url or self.default_url).rstrip('/')
        self.max_wait = max_wait
        self.logger = logger

    # -- transport -----------------------------------------------------------

    def _auth(self):
        raise NotImplementedError

    def _parse_error(self, response):
        raise NotImplementedError

    def request(self, method, path, params=None, payload=None):
        url = path if path.startswith('http') else f'{self.base_url}{path}'
        if not self.is_trusted(url):
            raise ShipStationError(f"Refused to call an untrusted address: {urlparse(url).hostname}")
        waited = 0
        while True:
            started = time.monotonic()
            log = {'method': method, 'url': url, 'request': payload or params, 'status': 0, 'response': ''}
            try:
                response = requests.request(
                    method, url, params=params, json=payload, timeout=TIMEOUT,
                    allow_redirects=False, **self._auth(),
                )
            except requests.exceptions.ConnectTimeout as err:
                log.update(response=str(err), duration=time.monotonic() - started)
                self._log(log)
                raise ShipStationError("ShipStation could not be reached.", retryable=True) from err
            except requests.exceptions.Timeout as err:
                log.update(response=str(err), duration=time.monotonic() - started)
                self._log(log)
                raise ShipStationTimeout("ShipStation did not answer in time.") from err
            except requests.exceptions.RequestException as err:
                log.update(response=str(err), duration=time.monotonic() - started)
                self._log(log)
                raise ShipStationTimeout("The connection to ShipStation was interrupted.") from err
            log.update(
                status=response.status_code, response=response.text,
                duration=time.monotonic() - started,
            )
            self._log(log)
            if response.status_code == 429:
                retry_after = self._retry_after(response)
                if waited + retry_after <= self.max_wait:
                    time.sleep(retry_after)
                    waited += retry_after
                    continue
                raise ShipStationRateLimit(
                    "ShipStation rate limit reached. The operation will be possible again shortly.", retry_after)
            if response.status_code >= 400:
                raise self._parse_error(response)
            if response.status_code >= 300:
                raise ShipStationError("Unexpected redirection from ShipStation.", status=response.status_code)
            if not response.content:
                return {}
            try:
                return response.json()
            except ValueError as err:
                raise ShipStationError("ShipStation sent an unreadable answer.") from err

    @staticmethod
    def _retry_after(response):
        for header in ('X-Rate-Limit-Reset', 'Retry-After'):
            try:
                return max(1, int(float(response.headers.get(header))))
            except (TypeError, ValueError):
                continue
        return 60

    def _log(self, values):
        if self.logger:
            self.logger(values)

    def is_trusted(self, url):
        """Credentials are only ever sent to ShipStation hosts over HTTPS (or the configured URL)."""
        parsed, own = urlparse(url), urlparse(self.base_url)
        if (parsed.scheme, parsed.netloc) == (own.scheme, own.netloc):
            return True
        host = (parsed.hostname or '').lower()
        return parsed.scheme == 'https' and any(
            host == domain or host.endswith('.' + domain) for domain in TRUSTED_DOMAINS)

    def download(self, url):
        """Return the bytes behind a label/form link (also accepts inline data URIs)."""
        if url.startswith('data:'):
            return base64.b64decode(url.split(',', 1)[1])
        if not self.is_trusted(url):
            raise ShipStationError(f"Refused to download from an untrusted address: {urlparse(url).hostname}")
        try:
            response = requests.get(url, timeout=TIMEOUT, allow_redirects=False, **self._auth())
        except requests.exceptions.RequestException as err:
            raise ShipStationError("The document could not be downloaded from ShipStation.", retryable=True) from err
        if response.status_code != 200:
            raise ShipStationError(
                "The document could not be downloaded from ShipStation.", status=response.status_code, retryable=True)
        return response.content

    def _paginate(self, path, key, params=None, size_param='page_size', size=PAGE_SIZE):
        page = 1
        while page <= MAX_PAGES:
            data = self.request('GET', path, params=dict(params or {}, page=page, **{size_param: size}))
            yield from data.get(key) or []
            if page >= int(data.get('pages') or 1):
                break
            page += 1


class ShipStationV2(BaseClient):
    version = 'v2'
    default_url = V2_URL

    def _auth(self):
        return {'headers': {'Accept': 'application/json', 'api-key': self.api_key}}

    def _parse_error(self, response):
        status = response.status_code
        try:
            errors = response.json().get('errors') or []
        except (ValueError, AttributeError):
            errors = []
        message = '\n'.join(
            ' '.join(filter(None, [
                error.get('message'),
                f"({error['field_name']})" if error.get('field_name') else '',
            ])) for error in errors if isinstance(error, dict)
        )
        if status in (401, 403) and not message:
            message = "ShipStation refused the API key."
        code = errors[0].get('error_code') if errors and isinstance(errors[0], dict) else None
        return ShipStationError(
            message or f"ShipStation error (HTTP {status})", status=status, code=code, retryable=status >= 500)

    # -- metadata ------------------------------------------------------------

    def ping(self):
        self.request('GET', '/v2/carriers')
        return True

    def carriers(self):
        result = []
        for carrier in self.request('GET', '/v2/carriers').get('carriers') or []:
            result.append({
                'external_id': carrier['carrier_id'],
                'code': carrier.get('carrier_code'),
                'name': carrier.get('friendly_name') or carrier.get('carrier_code'),
                'nickname': carrier.get('nickname'),
                'account_number': carrier.get('account_number'),
                'requires_funds': bool(carrier.get('requires_funded_amount')),
                'balance': _number(carrier.get('balance')),
                'send_rates': carrier.get('send_rates') is not False,
                'services': [{
                    'code': service['service_code'],
                    'name': service.get('name') or service['service_code'],
                    'domestic': bool(service.get('domestic')),
                    'international': bool(service.get('international')),
                    'multi_package': bool(service.get('is_multi_package_supported')),
                } for service in carrier.get('services') or []],
                'packages': [self._package(package) for package in carrier.get('packages') or []],
            })
        return result

    @staticmethod
    def _package(package):
        dimensions = package.get('dimensions') or {}
        factor = 1 / 2.54 if dimensions.get('unit') == 'centimeter' else 1
        return {
            'code': package['package_code'],
            'name': package.get('name') or package['package_code'],
            'length': _number(dimensions.get('length')) * factor,
            'width': _number(dimensions.get('width')) * factor,
            'height': _number(dimensions.get('height')) * factor,
        }

    def warehouses(self):
        result = []
        for warehouse in self.request('GET', '/v2/warehouses').get('warehouses') or []:
            origin = warehouse.get('origin_address') or {}
            result.append({
                'external_id': warehouse['warehouse_id'],
                'name': warehouse.get('name') or warehouse['warehouse_id'],
                'is_default': bool(warehouse.get('is_default')),
                'address': ', '.join(filter(None, [
                    origin.get('address_line1'), origin.get('city_locality'), origin.get('state_province'),
                    origin.get('postal_code'), origin.get('country_code')])),
            })
        return result

    def products(self):
        for product in self._paginate('/v2/products', 'products'):
            yield {
                'external_id': product.get('product_id'),
                'sku': product.get('sku'),
                'name': product.get('name'),
                'active': product.get('active') is not False,
            }

    # -- shipments / rates / labels ------------------------------------------

    def create_shipment(self, payload):
        data = self.request('POST', '/v2/shipments', payload={'shipments': [payload]})
        shipment = (data.get('shipments') or [{}])[0]
        errors = shipment.get('errors') or []
        if data.get('has_errors') or errors or not shipment.get('shipment_id'):
            message = '\n'.join(e.get('message', '') if isinstance(e, dict) else str(e) for e in errors)
            raise ShipStationError(message or "ShipStation refused the shipment.")
        return {'external_id': shipment['shipment_id']}

    def cancel_shipment(self, shipment_id):
        self.request('PUT', f'/v2/shipments/{shipment_id}/cancel')
        return True

    def rates(self, carrier_ids, shipment=None, shipment_id=None, service_codes=None, currency=None):
        options = {'carrier_ids': carrier_ids}
        if service_codes:
            options['service_codes'] = service_codes
        if currency:
            options['preferred_currency'] = currency.lower()
        payload = {'rate_options': options}
        payload.update({'shipment_id': shipment_id} if shipment_id else {'shipment': shipment})
        answer = self.request('POST', '/v2/rates', payload=payload).get('rate_response') or {}
        rates = []
        for rate in answer.get('rates') or []:
            valid = rate.get('validation_status') in ('valid', 'has_warnings', 'unknown') and not rate.get('error_messages')
            rates.append({
                'rate_id': rate.get('rate_id'),
                'shipment_id': answer.get('shipment_id') or shipment_id,
                'carrier_external_id': rate.get('carrier_id'),
                'carrier_code': rate.get('carrier_code'),
                'service_code': rate.get('service_code'),
                'service_name': rate.get('service_type') or rate.get('service_code'),
                'package_code': rate.get('package_type'),
                'amount': sum(_number(rate.get(key)) for key in (
                    'shipping_amount', 'insurance_amount', 'confirmation_amount', 'other_amount', 'tax_amount')),
                'currency': _currency(rate.get('shipping_amount')) or 'USD',
                'days': rate.get('delivery_days') or 0,
                'delivery_date': (rate.get('estimated_delivery_date') or '')[:10] or False,
                'guaranteed': bool(rate.get('guaranteed_service')),
                'trackable': rate.get('trackable') is not False,
                'valid': valid,
                'message': '\n'.join((rate.get('error_messages') or []) + (rate.get('warning_messages') or [])),
            })
        errors = [e.get('message') for e in answer.get('errors') or [] if e.get('message')]
        for invalid in answer.get('invalid_rates') or []:
            for message in invalid.get('error_messages') or []:
                name = invalid.get('carrier_friendly_name') or invalid.get('carrier_code') or ''
                errors.append(f'{name}: {message}' if name else message)
        return rates, list(dict.fromkeys(errors))

    def buy_label(self, rate_id=None, shipment=None, label_format='pdf', layout='4x6', test=False,
                  validate_address=None):
        payload = {
            'label_format': label_format,
            'label_layout': layout if label_format == 'pdf' else '4x6',
            'label_download_type': 'url',
        }
        if validate_address:
            payload['validate_address'] = validate_address
        if rate_id:
            return self._label(self.request('POST', f'/v2/labels/rates/{rate_id}', payload=payload))
        payload.update(shipment=shipment, test_label=test)
        return self._label(self.request('POST', '/v2/labels', payload=payload))

    def return_label(self, label_id, label_format='pdf', layout='4x6'):
        return self._label(self.request('POST', f'/v2/labels/{label_id}/return', payload={
            'label_format': label_format,
            'label_layout': layout if label_format == 'pdf' else '4x6',
            'label_download_type': 'url',
        }))

    def get_label(self, label_id):
        return self._label(self.request('GET', f'/v2/labels/{label_id}'))

    def labels_since(self, start):
        params = {'created_at_start': start.strftime('%Y-%m-%dT%H:%M:%SZ'), 'sort_by': 'created_at', 'sort_dir': 'asc'}
        for label in self._paginate('/v2/labels', 'labels', params):
            yield self._label(label)

    def fulfillments_since(self, start):
        params = {'create_date_start': start.strftime('%Y-%m-%dT%H:%M:%SZ')}
        for item in self._paginate('/v2/fulfillments', 'fulfillments', params):
            yield {
                'external_id': item.get('fulfillment_id'),
                'shipment_id': item.get('shipment_id'),
                'shipment_number': item.get('shipment_number'),
                'tracking_number': item.get('tracking_number'),
                'carrier_name': item.get('fulfillment_carrier_friendly_name'),
                'cost': _number(item.get('fulfillment_fee')),
                'currency': _currency(item.get('fulfillment_fee')),
                'voided': bool(item.get('voided')),
                'ship_date': (item.get('ship_date') or '')[:10] or False,
            }

    @staticmethod
    def _label(label):
        status = label.get('status')
        if status == 'error':
            raise ShipStationError("The carrier refused to create this label.", code='label_error')
        download = label.get('label_download') or {}
        form = label.get('form_download') or {}
        numbers = [package.get('tracking_number') for package in label.get('packages') or []]
        numbers = list(dict.fromkeys(filter(None, [label.get('tracking_number'), *numbers])))
        return {
            'external_id': label.get('label_id'),
            'shipment_id': label.get('shipment_id'),
            'external_shipment_id': label.get('external_shipment_id'),
            'order_id': False,
            'order_key': False,
            'reference': False,
            'processing': status == 'processing',
            'tracking_number': label.get('tracking_number') or False,
            'tracking_numbers': numbers,
            'tracking_url': label.get('tracking_url') or False,
            'cost': _number(label.get('shipment_cost')),
            'insurance_cost': _number(label.get('insurance_cost')),
            'currency': _currency(label.get('shipment_cost')) or 'USD',
            'carrier_external_id': label.get('carrier_id'),
            'carrier_code': label.get('carrier_code'),
            'service_code': label.get('service_code'),
            'ship_date': (label.get('ship_date') or '')[:10] or False,
            'is_return': bool(label.get('is_return_label')),
            'voided': bool(label.get('voided')) or status == 'voided',
            'format': label.get('label_format') or 'pdf',
            'label_url': download.get(label.get('label_format') or 'pdf') or download.get('href'),
            'label_data': False,
            'form_url': form.get('href') if isinstance(form, dict) else False,
            'form_data': False,
        }

    def void_label(self, label_id):
        data = self.request('PUT', f'/v2/labels/{label_id}/void')
        if not data.get('approved'):
            if data.get('reason_code') == 'label_already_voided':
                return True
            raise ShipStationError(data.get('message') or "The carrier refused to void this label.")
        return True

    def track(self, label_id):
        data = self.request('GET', f'/v2/labels/{label_id}/track')
        return {
            'status': data.get('status_code') or 'UN',
            'description': data.get('status_description') or data.get('carrier_status_description') or '',
            'exception': data.get('exception_description') or '',
            'url': data.get('tracking_url') or False,
            'estimated_date': (data.get('estimated_delivery_date') or '')[:10] or False,
            'delivered_at': data.get('actual_delivery_date') or False,
            'events': [{
                'date': event.get('occurred_at'),
                'status': event.get('status_code') or 'UN',
                'detail': event.get('status_detail_code') or '',
                'description': event.get('description') or event.get('status_description')
                    or event.get('carrier_status_description') or '',
                'location': ', '.join(filter(None, [
                    event.get('city_locality'), event.get('state_province'), event.get('country_code')])),
                'signer': event.get('signer') or '',
            } for event in data.get('events') or []],
        }

    def create_manifest(self, carrier_id, warehouse_id, ship_date, label_ids):
        data = self.request('POST', '/v2/manifests', payload={
            'carrier_id': carrier_id, 'warehouse_id': warehouse_id,
            'ship_date': f'{ship_date}T00:00:00Z', 'label_ids': label_ids,
        })
        manifests = data.get('manifests') or ([data] if data.get('manifest_id') else [])
        if not manifests:
            errors = [e.get('message', '') for e in data.get('errors') or []]
            raise ShipStationError('\n'.join(errors) or "ShipStation is still preparing the manifest. Please retry.")
        return [{
            'external_id': manifest.get('manifest_id'),
            'submission_id': manifest.get('submission_id') or '',
            'count': manifest.get('shipments') or 0,
            'url': (manifest.get('manifest_download') or {}).get('href'),
        } for manifest in manifests]

    # -- webhooks ------------------------------------------------------------

    WEBHOOK_EVENTS = ('track', 'label_created_v2', 'fulfillment_shipped_v2')

    def list_webhooks(self):
        data = self.request('GET', '/v2/environment/webhooks')
        hooks = data if isinstance(data, list) else data.get('webhooks') or []
        return [{'id': h.get('webhook_id'), 'event': h.get('event'), 'url': h.get('url')} for h in hooks]

    def subscribe(self, event, url, name):
        data = self.request('POST', '/v2/environment/webhooks', payload={'name': name, 'event': event, 'url': url})
        return data.get('webhook_id')

    def unsubscribe(self, webhook_id):
        self.request('DELETE', f'/v2/environment/webhooks/{webhook_id}')

    def jwks(self):
        """Public signing keys. No credentials are sent."""
        url = f'{self.base_url}/jwks' if self.base_url != V2_URL else JWKS_URL
        try:
            response = requests.get(url, timeout=(5, 10))
            response.raise_for_status()
            return response.json()
        except (requests.exceptions.RequestException, ValueError) as err:
            raise ShipStationError("ShipStation signing keys could not be loaded.", retryable=True) from err


class ShipStationV1(BaseClient):
    version = 'v1'
    default_url = V1_URL
    WEBHOOK_EVENTS = ('SHIP_NOTIFY', 'ORDER_NOTIFY')

    def _auth(self):
        return {'headers': {'Accept': 'application/json'}, 'auth': (self.api_key, self.api_secret)}

    def _parse_error(self, response):
        status = response.status_code
        message = ''
        try:
            data = response.json()
            if isinstance(data, dict):
                message = data.get('ExceptionMessage') or data.get('message') or data.get('Message') or ''
                details = data.get('ModelState')
                if isinstance(details, dict):
                    message = '\n'.join(
                        str(text) for texts in details.values()
                        for text in (texts if isinstance(texts, list) else [texts])) or message
        except ValueError:
            message = response.text[:300]
        if status in (401, 403):
            message = message or "ShipStation refused the API key or secret."
        # V1 reports carrier refusals as HTTP 500 with a message: retrying would not help.
        return ShipStationError(
            message or f"ShipStation error (HTTP {status})", status=status,
            retryable=status >= 500 and not message)

    # -- metadata ------------------------------------------------------------

    def ping(self):
        self.request('GET', '/carriers')
        return True

    def carriers(self):
        result = []
        for carrier in self.request('GET', '/carriers') or []:
            code = carrier['code']
            services = self.request('GET', '/carriers/listservices', params={'carrierCode': code}) or []
            packages = self.request('GET', '/carriers/listpackages', params={'carrierCode': code}) or []
            result.append({
                'external_id': code,
                'code': code,
                'name': carrier.get('name') or code,
                'nickname': carrier.get('nickname'),
                'account_number': carrier.get('accountNumber'),
                'requires_funds': bool(carrier.get('requiresFundedAccount')),
                'balance': _number(carrier.get('balance')),
                'send_rates': True,
                'services': [{
                    'code': service['code'],
                    'name': service.get('name') or service['code'],
                    'domestic': bool(service.get('domestic')),
                    'international': bool(service.get('international')),
                    'multi_package': False,
                } for service in services],
                'packages': [{
                    'code': package['code'], 'name': package.get('name') or package['code'],
                    'length': 0, 'width': 0, 'height': 0,
                } for package in packages],
            })
        return result

    def warehouses(self):
        result = []
        for warehouse in self.request('GET', '/warehouses') or []:
            origin = warehouse.get('originAddress') or {}
            result.append({
                'external_id': str(warehouse['warehouseId']),
                'name': warehouse.get('warehouseName') or str(warehouse['warehouseId']),
                'is_default': bool(warehouse.get('isDefault')),
                'address': ', '.join(filter(None, [
                    origin.get('street1'), origin.get('city'), origin.get('state'),
                    origin.get('postalCode'), origin.get('country')])),
            })
        return result

    def stores(self):
        return [{
            'external_id': str(store['storeId']),
            'name': store.get('storeName') or str(store['storeId']),
            'marketplace': store.get('marketplaceName') or '',
            'active': store.get('active') is not False,
        } for store in self.request('GET', '/stores') or []]

    def products(self):
        for product in self._paginate('/products', 'products', size_param='pageSize', size=500):
            yield {
                'external_id': str(product.get('productId') or ''),
                'sku': product.get('sku'),
                'name': product.get('name'),
                'active': product.get('active') is not False,
            }

    # -- orders / rates / labels ---------------------------------------------

    def create_order(self, payload):
        data = self.request('POST', '/orders/createorder', payload=payload)
        if not data.get('orderId'):
            raise ShipStationError("ShipStation refused the order.")
        return {'external_id': str(data['orderId'])}

    def cancel_order(self, order_id):
        self.request('DELETE', f'/orders/{order_id}')
        return True

    def mark_shipped(self, order_id, carrier_code, tracking_number, ship_date):
        self.request('POST', '/orders/markasshipped', payload={
            'orderId': int(order_id), 'carrierCode': carrier_code or 'other', 'shipDate': str(ship_date),
            'trackingNumber': tracking_number, 'notifyCustomer': False, 'notifySalesChannel': True,
        })

    def rates(self, carrier_codes, request, service_codes=None):
        rates, errors = [], []
        for code in carrier_codes:
            try:
                answer = self.request('POST', '/shipments/getrates', payload=dict(request, carrierCode=code))
            except (ShipStationRateLimit, ShipStationTimeout):
                raise
            except ShipStationError as err:
                if err.status in (401, 403):
                    raise
                errors.append(f'{code}: {err.message}')
                continue
            for rate in answer or []:
                if service_codes and rate.get('serviceCode') not in service_codes:
                    continue
                rates.append({
                    'rate_id': False,
                    'shipment_id': False,
                    'carrier_external_id': code,
                    'carrier_code': code,
                    'service_code': rate.get('serviceCode'),
                    'service_name': rate.get('serviceName') or rate.get('serviceCode'),
                    'package_code': request.get('packageCode') or False,
                    'amount': _number(rate.get('shipmentCost')) + _number(rate.get('otherCost')),
                    'currency': False,
                    'days': 0,
                    'delivery_date': False,
                    'guaranteed': False,
                    'trackable': True,
                    'valid': True,
                    'message': '',
                })
        return rates, errors

    def buy_label(self, payload, order_id=None):
        if order_id:
            data = self.request('POST', '/orders/createlabelfororder', payload=dict(payload, orderId=int(order_id)))
        else:
            data = self.request('POST', '/shipments/createlabel', payload=payload)
        return self._label(dict(
            data, carrierCode=payload.get('carrierCode'), serviceCode=payload.get('serviceCode'),
            shipDate=payload.get('shipDate'), orderId=order_id))

    def labels_since(self, start_text, order_id=None):
        params = {'createDateStart': start_text, 'sortBy': 'CreateDate', 'sortDir': 'ASC'}
        if order_id:
            params['orderId'] = int(order_id)
        for shipment in self._paginate('/shipments', 'shipments', params, size_param='pageSize', size=200):
            yield self._label(shipment)

    @staticmethod
    def _label(shipment):
        return {
            'external_id': str(shipment.get('shipmentId') or ''),
            'shipment_id': str(shipment.get('shipmentId') or ''),
            'external_shipment_id': False,
            'order_id': str(shipment.get('orderId') or '') or False,
            'order_key': shipment.get('orderKey') or False,
            'reference': (shipment.get('advancedOptions') or {}).get('customField1') or False,
            'processing': False,
            'tracking_number': shipment.get('trackingNumber') or False,
            'tracking_numbers': list(filter(None, [shipment.get('trackingNumber')])),
            'tracking_url': False,
            'cost': _number(shipment.get('shipmentCost')),
            'insurance_cost': _number(shipment.get('insuranceCost')),
            'currency': False,
            'carrier_external_id': shipment.get('carrierCode'),
            'carrier_code': shipment.get('carrierCode'),
            'service_code': shipment.get('serviceCode'),
            'ship_date': (shipment.get('shipDate') or '')[:10] or False,
            'is_return': bool(shipment.get('isReturnLabel')),
            'voided': bool(shipment.get('voided')),
            'format': 'pdf',
            'label_url': False,
            'label_data': shipment.get('labelData') or False,
            'form_url': False,
            'form_data': shipment.get('formData') or False,
        }

    def void_label(self, shipment_id):
        data = self.request('POST', '/shipments/voidlabel', payload={'shipmentId': int(shipment_id)})
        if not data.get('approved'):
            raise ShipStationError(data.get('message') or "The carrier refused to void this label.")
        return True

    def orders(self, **params):
        yield from self._paginate('/orders', 'orders', params, size_param='pageSize', size=200)

    # -- webhooks ------------------------------------------------------------

    def list_webhooks(self):
        hooks = self.request('GET', '/webhooks').get('webhooks') or []
        return [{
            'id': str(h.get('WebHookID') or h.get('webHookID') or h.get('id') or ''),
            'event': h.get('HookType') or h.get('hookType') or h.get('event'),
            'url': h.get('Url') or h.get('url') or h.get('target_url'),
        } for h in hooks]

    def subscribe(self, event, url, name):
        data = self.request('POST', '/webhooks/subscribe', payload={
            'target_url': url, 'event': event, 'store_id': None, 'friendly_name': name})
        return str(data.get('id') or '')

    def unsubscribe(self, webhook_id):
        self.request('DELETE', f'/webhooks/{webhook_id}')


def redact(value):
    """JSON text of a payload, without label binaries."""
    if value is None:
        return ''
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return value[:8000]

    def clean(node):
        if isinstance(node, dict):
            return {
                key: '<document>' if key in ('labelData', 'formData') and item else clean(item)
                for key, item in node.items()}
        if isinstance(node, list):
            return [clean(item) for item in node]
        if isinstance(node, str) and node.startswith('data:'):
            return '<document>'
        return node
    return json.dumps(clean(value), indent=2, ensure_ascii=False)[:20000]
