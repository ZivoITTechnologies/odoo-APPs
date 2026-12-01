# -*- coding: utf-8 -*-
import base64
import csv
import io

from odoo import fields, models
from odoo.exceptions import UserError

HEADERS = {
    'sku': ('sku', 'default_code', 'internal reference', 'product code', 'item code'),
    'supplier_sku': ('supplier_sku', 'vendor sku', 'supplier code'),
    'qty': ('qty', 'quantity', 'stock', 'qty_available', 'available'),
    'cost': ('cost', 'price', 'unit cost', 'unit price'),
    'lead_days': ('lead_days', 'lead time', 'lead', 'delay'),
}


class ZivoDsFeedImport(models.TransientModel):
    _name = 'zivo.ds.feed.import'
    _description = 'Import Supplier Stock Feed'

    partner_id = fields.Many2one('res.partner', 'Supplier', required=True, domain=[('zivo_ds_is_supplier', '=', True)])
    file = fields.Binary('CSV or XLSX File', required=True)
    filename = fields.Char()
    result = fields.Text(readonly=True)

    def _rows(self):
        data = base64.b64decode(self.file)
        name = (self.filename or '').lower()
        if name.endswith('.xlsx'):
            try:
                import openpyxl
            except ImportError:
                raise UserError(self.env._('openpyxl is required to read .xlsx files.'))
            wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
            rows = [[('' if c is None else str(c)) for c in r] for r in wb.active.iter_rows(values_only=True)]
        else:
            text = data.decode('utf-8-sig', errors='replace')
            dialect = csv.Sniffer().sniff(text[:2048], delimiters=',;\t') if text.strip() else csv.excel
            rows = list(csv.reader(io.StringIO(text), dialect))
        if not rows:
            raise UserError(self.env._('The file is empty.'))
        header = [h.strip().lower() for h in rows[0]]
        index = {}
        for key, names in HEADERS.items():
            for i, h in enumerate(header):
                if h in names:
                    index[key] = i
                    break
        if 'sku' not in index or 'qty' not in index:
            raise UserError(self.env._('The file needs at least an "sku" (or default_code) and a "qty" column.'))
        return index, rows[1:]

    def action_import(self):
        self.ensure_one()
        index, rows = self._rows()
        Feed = self.env['zivo.ds.feed.line']
        Product = self.env['product.product']
        done, missing = 0, []

        def num(row, key, cast=float):
            i = index.get(key)
            if i is None or i >= len(row) or str(row[i]).strip() == '':
                return None
            try:
                return cast(float(str(row[i]).replace(',', '').strip()))
            except ValueError:
                return None

        for row in rows:
            if not row or index['sku'] >= len(row):
                continue
            sku = str(row[index['sku']]).strip()
            if not sku:
                continue
            product = Product.search([('default_code', '=', sku)], limit=1)
            if not product:
                missing.append(sku)
                continue
            supplier_sku = row[index['supplier_sku']].strip() if 'supplier_sku' in index and index['supplier_sku'] < len(row) else None
            Feed._zivo_upsert(self.partner_id, product, num(row, 'qty') or 0.0, cost=num(row, 'cost'),
                              lead_days=num(row, 'lead_days', int), supplier_sku=supplier_sku or None)
            done += 1
        self.result = self.env._('%(done)s line(s) imported.', done=done) + (
            self.env._(' Unknown SKUs: %s', ', '.join(missing[:30])) if missing else '')
        return {'type': 'ir.actions.act_window', 'name': self.env._('Import Supplier Feed'), 'res_model': self._name, 'res_id': self.id,
                'view_mode': 'form', 'target': 'new'}
