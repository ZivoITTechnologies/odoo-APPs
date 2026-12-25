"""Read FASTag statements exported by issuer banks as CSV or Excel."""
import csv
import io
import re

MAX_ROWS = 50000

# Order matters: the first target that matches a heading wins.
HEADINGS = [
    ('closing_balance', ('closing balance', 'available balance', 'balance after', 'wallet balance',
                         'running balance', 'balance')),
    ('ignore', ('opening balance', 'processed date', 'processing date', 'posting date', 'settlement date',
                'processed time', 'processing time', 'processed on', 'serial no', 'sl no', 'sr no', 's no',
                'group name', 'customer name', 'mobile number')),
    ('reference', ('transaction id', 'transaction reference', 'txn id', 'txn ref', 'transaction ref',
                   'transaction number', 'transaction no', 'txn no', 'reference number', 'reference no',
                   'ref no', 'unique transaction', 'rrn', 'reference')),
    ('date', ('transaction date', 'txn date', 'reader read time', 'transaction timestamp', 'date time',
              'transaction time stamp', 'date and time', 'timestamp', 'date')),
    ('time', ('transaction time', 'txn time', 'time')),
    ('plaza_code', ('plaza code', 'plaza id', 'toll plaza code', 'toll plaza id', 'merchant id')),
    ('plaza_name', ('plaza name', 'toll plaza', 'plaza', 'merchant name', 'toll name', 'location')),
    ('vehicle_class', ('vehicle class', 'tag class', 'class')),
    ('vehicle_number', ('vehicle registration', 'vehicle number', 'vehicle no', 'licence plate',
                        'license plate', 'licence number', 'vrn', 'registration number', 'vehicle')),
    ('tag_number', ('tag id', 'tag number', 'tag no', 'tag account', 'fastag id', 'fastag number',
                    'barcode', 'serial number', 'tid')),
    ('lane', ('lane id', 'lane number', 'lane code', 'lane')),
    ('debit', ('debit amount', 'debit', 'withdrawal', 'amount dr', 'dr amount')),
    ('credit', ('credit amount', 'credit', 'amount cr', 'cr amount')),
    ('type', ('transaction type', 'txn type', 'description', 'activity', 'narration', 'particulars',
              'remarks', 'type')),
    ('status', ('transaction status', 'txn status', 'status')),
    ('amount', ('transaction amount', 'txn amount', 'toll amount', 'amount', 'toll fare', 'fare')),
]

TARGETS = [
    ('ignore', 'Do not import'),
    ('reference', 'Transaction reference'),
    ('date', 'Date (with or without time)'),
    ('time', 'Time'),
    ('vehicle_number', 'Vehicle number'),
    ('tag_number', 'Tag number'),
    ('plaza_name', 'Toll plaza name'),
    ('plaza_code', 'Toll plaza code'),
    ('vehicle_class', 'Vehicle class'),
    ('lane', 'Lane'),
    ('amount', 'Amount'),
    ('debit', 'Debit amount'),
    ('credit', 'Credit amount'),
    ('type', 'Type or description'),
    ('status', 'Status'),
    ('closing_balance', 'Closing balance'),
]


class StatementError(Exception):
    """The file cannot be read as a statement."""


def heading_target(heading):
    text = ' '.join(re.sub(r'[^a-z0-9]+', ' ', str(heading or '').lower()).split())
    if not text:
        return 'ignore'
    # Exact headings first, then headings that contain a known phrase.
    for target, names in HEADINGS:
        if text in names:
            return target
    padded = f' {text} '
    for target, names in HEADINGS:
        if any(f' {name} ' in padded for name in names):
            return target
    return 'ignore'


def read_rows(filename, content):
    """Return the raw cells of the first sheet that holds data."""
    name = (filename or '').lower()
    if content[:4] == b'PK\x03\x04':
        rows = _read_xlsx(content)
    elif content[:8] == b'\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1':
        rows = _read_xls(content)
    elif name.endswith('.pdf') or content[:4] == b'%PDF':
        raise StatementError('PDF statements cannot be read. Download the statement as Excel or CSV.')
    else:
        rows = _read_csv(content)
    rows = [row for row in rows if any(cell not in (None, '') for cell in row)]
    if len(rows) > MAX_ROWS:
        raise StatementError(f'The file has more than {MAX_ROWS} rows. Split it into smaller periods.')
    if not rows:
        raise StatementError('The file is empty.')
    return rows


def _read_csv(content):
    for encoding in ('utf-8-sig', 'utf-16' if content[:2] in (b'\xff\xfe', b'\xfe\xff') else 'cp1252', 'latin-1'):
        try:
            text = content.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    if '\x00' in text:
        raise StatementError('The file is not a CSV or Excel statement.')
    lines = text.splitlines()[:50]
    delimiter = max(',;\t|', key=lambda char: sum(line.count(char) for line in lines))
    try:
        return [[cell.strip() for cell in row]
                for row in csv.reader(io.StringIO(text, newline=''), delimiter=delimiter)]
    except csv.Error as error:
        raise StatementError(f'The CSV file cannot be read: {error}') from error


def _read_xlsx(content):
    from openpyxl import load_workbook
    try:
        book = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    except Exception as error:
        raise StatementError('The Excel file cannot be opened. It may be damaged or protected.') from error
    for sheet in book.worksheets:
        # Banks often write a wrong sheet size; ignore it.
        sheet.reset_dimensions()
        rows = [list(row) for row in sheet.iter_rows(values_only=True)]
        if any(any(cell not in (None, '') for cell in row) for row in rows):
            return rows
    return []


def _read_xls(content):
    import xlrd
    try:
        book = xlrd.open_workbook(file_contents=content)
    except Exception as error:
        raise StatementError('The Excel file cannot be opened. It may be damaged or protected.') from error
    for sheet in book.sheets():
        rows = []
        for index in range(sheet.nrows):
            row = []
            for cell in sheet.row(index):
                value = cell.value
                if cell.ctype == xlrd.XL_CELL_DATE:
                    if value < 1:
                        row.append(value)
                        continue
                    value = xlrd.xldate_as_datetime(value, book.datemode)
                elif cell.ctype == xlrd.XL_CELL_NUMBER and value == int(value):
                    value = int(value)
                row.append(value)
            rows.append(row)
        if rows:
            return rows
    return []


def find_header(rows):
    """Return the index of the heading row: banks print the account details above it."""
    best_index, best_score = None, 0
    for index, row in enumerate(rows[:60]):
        targets = {heading_target(cell) for cell in row if isinstance(cell, str) and len(cell) < 60}
        targets.discard('ignore')
        score = len(targets)
        if 'date' in targets and targets & {'amount', 'debit', 'credit'} and score > best_score:
            best_index, best_score = index, score
    if best_index is None or best_score < 3:
        raise StatementError(
            'No heading row was found. The file needs at least a date, an amount and a vehicle, '
            'tag or plaza column.')
    return best_index


def guess_mapping(header):
    """Give each heading a target. A target is used once, except for "ignore"."""
    used, result = set(), []
    for heading in header:
        target = heading_target(heading)
        if target in used:
            target = 'ignore'
        if target != 'ignore':
            used.add(target)
        result.append(target)
    return result
