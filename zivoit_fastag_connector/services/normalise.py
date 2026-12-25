"""Turn provider rows and bank statement rows into one clean structure."""
import re
from datetime import date, datetime, timedelta, timezone
from math import asin, cos, isfinite, radians, sin, sqrt

import pytz

VEHICLE_CLASSES = [
    ('4', 'VC4 - Car, Jeep, Van, Mini LCV'),
    ('5', 'VC5 - Light Commercial Vehicle'),
    ('6', 'VC6 - Bus or Truck, 3 axle'),
    ('7', 'VC7 - Bus or Truck, 2 axle'),
    ('12', 'VC12 - Truck, 4 to 6 axle'),
    ('15', 'VC15 - Truck, 7 axle and above'),
    ('16', 'VC16 - Earth Moving Machinery'),
]
CLASS_CODES = {code for code, _label in VEHICLE_CLASSES}

DATE_FORMATS = (
    '%d-%m-%Y %H:%M:%S', '%d/%m/%Y %H:%M:%S', '%d-%m-%Y %H:%M', '%d/%m/%Y %H:%M',
    '%d-%b-%Y %H:%M:%S', '%d-%b-%Y %H:%M', '%d %b %Y %H:%M:%S', '%d %b %Y %H:%M',
    '%d-%m-%Y %I:%M:%S %p', '%d/%m/%Y %I:%M:%S %p', '%d-%m-%Y %I:%M %p', '%d/%m/%Y %I:%M %p',
    '%d-%b-%Y %I:%M:%S %p', '%d-%b-%Y %I:%M %p', '%d %b %Y %I:%M %p', '%d %b %Y %I:%M:%S %p',
    '%d %b %Y, %I:%M %p', '%d-%b-%y %H:%M:%S', '%d-%m-%y %H:%M:%S', '%d-%m-%y %H:%M',
    '%d/%m/%y %H:%M:%S', '%d/%m/%y %H:%M', '%Y/%m/%d %H:%M:%S', '%Y%m%d%H%M%S', '%d%m%Y%H%M%S',
    '%d-%m-%Y', '%d/%m/%Y', '%d-%b-%Y', '%d %b %Y', '%d-%m-%y', '%d/%m/%y', '%d-%b-%y',
)

REFUND_WORDS = ('refund', 'revers', 'chargeback', 'charge back', 'credit adjustment')
RECHARGE_WORDS = ('recharge', 'topup', 'top up', 'top-up', 'wallet load', 'money added', 'deposit')
PARKING_WORDS = ('parking',)
FEE_WORDS = ('issuance', 'service charge', 'convenience', 'joining fee', 'tag fee', 'penalty')


def plate(value):
    """Registration number in capitals without spaces: ``ts 09 ab-1234`` -> ``TS09AB1234``."""
    return re.sub(r'[^A-Z0-9]', '', str(value or '').upper())


def plaza_key(value):
    """Comparable plaza name: the words toll, plaza and fee are ignored."""
    text = re.sub(r'[^a-z0-9 ]', ' ', str(value or '').lower())
    words = [word for word in text.split() if word not in ('toll', 'plaza', 'fee', 'tollplaza')]
    return ''.join(words)


def vehicle_class(value):
    """Return the NETC class code for ``VC7``, ``Class 7``, ``07`` or ``7``, else False."""
    match = re.search(r'\d+', str(value or ''))
    code = str(int(match.group())) if match else ''
    # The NETC mapper uses class 20 for mini light commercial vehicles, tolled as class 4.
    code = '4' if code == '20' else code
    return code if code in CLASS_CODES else False


def amount(value):
    """Parse ``Rs. 1,240.50``, ``-115.00``, ``+ 500``, ``(80)`` or ``80.00 DR``.

    Returns a tuple (signed number, explicit sign) where the sign is '', '+' or '-'.
    """
    if isinstance(value, bool) or value is None:
        raise ValueError('The amount is missing.')
    if isinstance(value, (int, float)):
        if not isfinite(value):
            raise ValueError('The amount is not a number.')
        return float(value), '-' if value < 0 else ''
    text = str(value).strip()
    low = text.lower().rstrip('.')
    sign = ''
    if low.endswith('cr'):
        sign = '+'
    elif low.endswith('dr') or (text.startswith('(') and text.endswith(')')):
        sign = '-'
    number = re.sub(r'(?i)rs\.?|inr|cr\.?|dr\.?|[^0-9.+-]', '', text)
    match = re.fullmatch(r'([+-]?)(\d+(?:\.\d*)?|\.\d+)', number)
    if not match:
        raise ValueError(f'"{text}" is not an amount.')
    sign = match.group(1) or sign
    result = float(match.group(2))
    return (-result if sign == '-' else result), sign


def moment(value, tz_name, time_value=None):
    """Parse a provider timestamp and return a naive UTC datetime."""
    if value is None or value == '':
        raise ValueError('The transaction date is missing.')
    zone = pytz.timezone(tz_name or 'Asia/Kolkata')
    parsed = None
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, date):
        parsed = datetime(value.year, value.month, value.day)
    if parsed is None and re.fullmatch(r'\d{10}|\d{13}', str(value).strip()):
        seconds = int(str(value).strip()[:10])
        return datetime.fromtimestamp(seconds, tz=timezone.utc).replace(tzinfo=None)
    if parsed is None:
        text = ' '.join(str(value).replace('|', ' ').split())
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError:
            for fmt in DATE_FORMATS:
                try:
                    parsed = datetime.strptime(text, fmt)
                    break
                except ValueError:
                    continue
    if parsed is None:
        raise ValueError(f'"{value}" is not a date the connector can read.')
    if time_value not in (None, '') and not (parsed.hour or parsed.minute or parsed.second):
        parsed = _with_time(parsed, time_value)
    if parsed.tzinfo is None:
        parsed = zone.localize(parsed)
    return parsed.astimezone(timezone.utc).replace(tzinfo=None, microsecond=0)


def _with_time(day, value):
    if isinstance(value, datetime):
        value = value.time()
    if hasattr(value, 'hour'):
        return day.replace(hour=value.hour, minute=value.minute, second=value.second)
    if isinstance(value, float) and 0 <= value < 1:
        return day + timedelta(seconds=round(value * 86400))
    text = ' '.join(str(value).split())
    for fmt in ('%H:%M:%S', '%H:%M', '%I:%M:%S %p', '%I:%M %p'):
        try:
            clock = datetime.strptime(text, fmt)
            return day.replace(hour=clock.hour, minute=clock.minute, second=clock.second)
        except ValueError:
            continue
    raise ValueError(f'"{value}" is not a time the connector can read.')


def transaction_type(text, sign=''):
    """Classify a row from its description and the sign of its amount."""
    low = str(text or '').lower()
    for words, kind in ((REFUND_WORDS, 'refund'), (RECHARGE_WORDS, 'recharge'),
                        (PARKING_WORDS, 'parking'), (FEE_WORDS, 'fee')):
        if any(word in low for word in words):
            return kind
    if sign == '+' and 'toll' not in low and 'debit' not in low:
        return 'recharge'
    if 'credit' in re.findall(r'[a-z]+', low) and 'toll' not in low:
        return 'recharge'
    return 'toll'


def distance_km(lat1, lon1, lat2, lon2):
    """Straight-line distance between two points."""
    lat1, lon1, lat2, lon2 = map(radians, (lat1, lon1, lat2, lon2))
    half = sin((lat2 - lat1) / 2) ** 2 + cos(lat1) * cos(lat2) * sin((lon2 - lon1) / 2) ** 2
    return 12742 * asin(sqrt(min(1, half)))
