# -*- coding: utf-8 -*-
"""Offline Vertex O Series simulator.

Produces responses with the same shape as the Vertex O Series REST v2 API
(``/vertex-ws/v2/supplies`` and ``/vertex-ws/v2/address-lookup``) so the whole
Odoo flow can be configured, demonstrated and tested before real Vertex
credentials are available. Rates are illustrative only and must never be used
for filing.
"""
import hashlib

# state code: (state rate, county rate, city rate, district rate, county name, city name)
SIM_RATES = {
    'CA': (6.0, 0.25, 0.0, 3.25, 'LOS ANGELES', 'LOS ANGELES'),
    'NY': (4.0, 4.5, 0.0, 0.375, 'NEW YORK', 'NEW YORK CITY'),
    'TX': (6.25, 0.0, 1.0, 1.0, 'TRAVIS', 'AUSTIN'),
    'FL': (6.0, 1.0, 0.0, 0.0, 'MIAMI-DADE', 'MIAMI'),
    'WA': (6.5, 0.0, 3.85, 0.0, 'KING', 'SEATTLE'),
    'IL': (6.25, 1.75, 1.25, 1.0, 'COOK', 'CHICAGO'),
    'NJ': (6.625, 0.0, 0.0, 0.0, '', ''),
    'PA': (6.0, 2.0, 0.0, 0.0, 'PHILADELPHIA', ''),
    'GA': (4.0, 3.0, 0.0, 1.9, 'FULTON', 'ATLANTA'),
    'AZ': (5.6, 0.7, 2.3, 0.0, 'MARICOPA', 'PHOENIX'),
    'CO': (2.9, 1.0, 4.81, 1.1, 'DENVER', 'DENVER'),
    'MA': (6.25, 0.0, 0.0, 0.0, '', ''),
    'OH': (5.75, 2.25, 0.0, 0.0, 'FRANKLIN', ''),
    'NC': (4.75, 2.25, 0.0, 0.5, 'MECKLENBURG', ''),
    'NV': (6.85, 1.525, 0.0, 0.0, 'CLARK', ''),
    'TN': (7.0, 2.25, 0.0, 0.0, 'DAVIDSON', ''),
    'OR': (0.0, 0.0, 0.0, 0.0, '', ''),
    'MT': (0.0, 0.0, 0.0, 0.0, '', ''),
    'NH': (0.0, 0.0, 0.0, 0.0, '', ''),
    'DE': (0.0, 0.0, 0.0, 0.0, '', ''),
}
DEFAULT_RATE = (5.0, 1.0, 0.0, 0.0, 'COUNTY', '')
NON_TAXABLE_CLASSES = ('EXEMPT', 'NONTAXABLE', 'NON-TAXABLE')
REDUCED_CLASSES = ('FOOD', 'GROCERY', 'CLOTHING')


def _round(value, digits=2):
    return float(round(value + (1e-9 if value >= 0 else -1e-9), digits))


def _tax_area_id(state, postal):
    digest = hashlib.sha1(('%s-%s' % (state, postal)).encode()).hexdigest()
    return int(digest[:7], 16) % 9000000 + 10000000


def simulate_supplies(payload):
    """Return a Vertex-shaped response for a ``/v2/supplies`` request."""
    customer = payload.get('customer') or {}
    destination = customer.get('destination') or {}
    state = (destination.get('mainDivision') or '').upper()
    country = (destination.get('country') or 'US').upper()
    exempt = bool(customer.get('isTaxExempt'))
    if country not in ('US', 'USA', 'UNITED STATES'):
        components = []
    else:
        st, co, ci, di, county, city = SIM_RATES.get(state, DEFAULT_RATE)
        components = [
            ('STATE', state or 'STATE', st, 'Sales and Use Tax'),
            ('COUNTY', county, co, 'Local Sales and Use Tax'),
            ('CITY', city, ci, 'Local Sales and Use Tax'),
            ('DISTRICT', 'SPECIAL DISTRICT' if di else '', di, 'District Tax'),
        ]
        components = [c for c in components if c[2]]

    lines_out = []
    sub_total = 0.0
    total_tax = 0.0
    for line in payload.get('lineItems') or []:
        extended = float(line.get('extendedPrice') or 0.0)
        product_class = ((line.get('product') or {}).get('productClass') or '').upper()
        factor = 1.0
        result = 'TAXABLE'
        if exempt:
            factor, result = 0.0, 'EXEMPT'
        elif any(k in product_class for k in NON_TAXABLE_CLASSES):
            factor, result = 0.0, 'NONTAXABLE'
        elif any(k in product_class for k in REDUCED_CLASSES):
            factor = 0.5
        taxes = []
        line_tax = 0.0
        for idx, (jtype, jname, rate, imposition) in enumerate(components):
            eff = rate * factor / 100.0
            amount = _round(extended * eff)
            line_tax += amount
            taxes.append({
                'taxResult': result,
                'taxType': 'SALES',
                'situs': 'DESTINATION',
                'jurisdiction': {
                    'value': jname,
                    'jurisdictionType': jtype,
                    'jurisdictionId': 1000 + idx,
                },
                'calculatedTax': amount,
                'effectiveRate': _round(eff, 6),
                'taxable': extended if factor else 0.0,
                'nonTaxable': 0.0 if factor else extended,
                'imposition': {'value': imposition, 'impositionType': 'General Sales and Use Tax'},
                'taxCode': jtype[:2],
            })
        line_tax = _round(line_tax)
        sub_total += extended
        total_tax += line_tax
        lines_out.append({
            'lineItemNumber': line.get('lineItemNumber'),
            'lineItemId': line.get('lineItemId'),
            'extendedPrice': extended,
            'totalTax': line_tax,
            'taxes': taxes,
        })
    total_tax = _round(total_tax)
    return {
        'data': {
            'saleMessageType': payload.get('saleMessageType'),
            'documentNumber': payload.get('documentNumber'),
            'transactionId': payload.get('transactionId'),
            'subTotal': _round(sub_total),
            'totalTax': total_tax,
            'total': _round(sub_total + total_tax),
            'lineItems': lines_out,
        },
        'meta': {'app': 'ZivoIT Vertex Simulator', 'timeElapsed': 1},
    }


def simulate_address_lookup(payload):
    addr = (payload or {}).get('postalAddress') or {}
    state = (addr.get('mainDivision') or '').upper()
    postal = (addr.get('postalCode') or '').strip()
    zip5 = postal.split('-')[0]
    plus4 = '%04d' % (int(hashlib.md5(zip5.encode()).hexdigest()[:4], 16) % 10000) if zip5 else ''
    county = SIM_RATES.get(state, DEFAULT_RATE)[4]
    return {
        'data': {
            'lookupResults': [{
                'status': 'NORMAL',
                'taxAreaId': _tax_area_id(state, zip5),
                'postalAddresses': [{
                    'streetAddress1': (addr.get('streetAddress1') or '').upper(),
                    'streetAddress2': (addr.get('streetAddress2') or '').upper() or None,
                    'city': (addr.get('city') or '').upper(),
                    'mainDivision': state,
                    'subDivision': county,
                    'postalCode': ('%s-%s' % (zip5, plus4)) if zip5 else '',
                    'country': 'USA',
                }],
            }],
        },
        'meta': {'app': 'ZivoIT Vertex Simulator'},
    }
