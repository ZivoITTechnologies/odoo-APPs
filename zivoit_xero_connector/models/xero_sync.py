# -*- coding: utf-8 -*-
"""Synchronisation engine (import & export) for xero.instance."""
import logging
from collections import defaultdict

from odoo import _, fields, models
from odoo.exceptions import UserError
from odoo.tools import float_compare, float_is_zero

from . import xero_client as xc

_logger = logging.getLogger(__name__)

BATCH_SIZE = 50

MOVE_TYPE_TO_XERO = {
    'out_invoice': ('Invoices', 'Invoices', 'ACCREC', 'invoice'),
    'in_invoice': ('Invoices', 'Invoices', 'ACCPAY', 'bill'),
    'out_refund': ('CreditNotes', 'CreditNotes', 'ACCRECCREDIT', 'credit_note'),
    'in_refund': ('CreditNotes', 'CreditNotes', 'ACCPAYCREDIT', 'credit_note'),
}
XERO_TYPE_TO_MOVE = {
    'ACCREC': 'out_invoice', 'ACCPAY': 'in_invoice',
    'ACCRECCREDIT': 'out_refund', 'ACCPAYCREDIT': 'in_refund',
}


class SyncResult(dict):
    def __init__(self):
        super().__init__(created=0, updated=0, skipped=0, errors=0)

    def add(self, other):
        for k, v in other.items():
            self[k] = self.get(k, 0) + v
        return self


def _xero_where_string(value):
    return (value or '').replace('\\', '\\\\').replace('"', '\\"')


class XeroInstanceSync(models.Model):
    _inherit = 'xero.instance'

    # ================================================================== utils
    def _log(self, operation, direction, status='success', record=None, xero_id=None, message=None):
        self.ensure_one()
        return self.env['xero.sync.log'].sudo().create({
            'instance_id': self.id,
            'operation': operation,
            'direction': direction,
            'status': status,
            'res_model': record._name if record else False,
            'res_id': record.id if record else False,
            'record_name': record.display_name if record else False,
            'xero_id': xero_id,
            'message': message,
        })

    def _map(self):
        return self.env['xero.record.map'].sudo()

    def _direction_allows(self, obj, way):
        value = self['%s_direction' % obj]
        return value == 'both' or value == way

    def _account_code_for(self, account, default_code):
        """Xero account code for an Odoo account (mapping, then same code, then default)."""
        if account:
            amap = self.account_map_ids.filtered(lambda m: m.account_id == account)[:1]
            if amap:
                return amap.code
            if account.code and account.code in self.account_map_ids.mapped('code'):
                return account.code
        return default_code

    def _odoo_account_for(self, code, fallback):
        if code:
            amap = self.account_map_ids.filtered(lambda m: m.code == code)[:1]
            if amap.account_id:
                return amap.account_id
            account = self.env['account.account'].search([
                ('code', '=', code), ('company_ids', 'in', self.company_id.id)], limit=1)
            if account:
                return account
        return fallback

    def _tax_type_for(self, taxes, kind):
        """Xero TaxType for the Odoo taxes of a line. ``kind`` is sale|purchase."""
        taxes = taxes.filtered(lambda t: t.amount_type != 'group') | taxes.filtered(
            lambda t: t.amount_type == 'group').children_tax_ids
        if not taxes:
            return None
        field = 'sale_tax_id' if kind == 'sale' else 'purchase_tax_id'
        for tax in taxes:
            tmap = self.tax_map_ids.filtered(lambda m: m[field] == tax)[:1]
            if tmap:
                return tmap.tax_type
        # Fallback: match on rate among active Xero rates usable for this side
        rate = sum(taxes.mapped('amount'))
        side = 'can_apply_to_revenue' if kind == 'sale' else 'can_apply_to_expenses'
        candidates = self.tax_map_ids.filtered(
            lambda m: m[side] and m.xero_status in (False, 'ACTIVE')
            and float_compare(m.rate, rate, precision_digits=4) == 0)
        if len(candidates) == 1:
            return candidates.tax_type
        raise UserError(_('No Xero tax rate is mapped to the Odoo tax "%(tax)s". '
                          'Import tax rates and map it in Xero ▸ Configuration ▸ Tax Rates.',
                          tax=', '.join(taxes.mapped('name'))))

    def _odoo_taxes_for(self, tax_type, kind):
        if not tax_type:
            return self.env['account.tax']
        field = 'sale_tax_id' if kind == 'sale' else 'purchase_tax_id'
        tmap = self.tax_map_ids.filtered(lambda m: m.tax_type == tax_type)[:1]
        return tmap[field] if tmap else None

    def _bank_code_for(self, journal):
        jmap = self.journal_map_ids.filtered(lambda m: m.journal_id == journal)[:1]
        return jmap.xero_account_code or self.default_bank_account_code

    def _journal_for_bank_code(self, code):
        jmap = self.journal_map_ids.filtered(lambda m: m.xero_account_code == code)[:1]
        if jmap:
            return jmap.journal_id
        return self.payment_journal_id or self.env['account.journal'].search([
            ('type', '=', 'bank'), ('company_id', '=', self.company_id.id)], limit=1)

    @staticmethod
    def _result_errors(item):
        msgs = [e.get('Message') for e in item.get('ValidationErrors') or [] if e.get('Message')]
        if item.get('HasValidationErrors') or item.get('StatusAttributeString') == 'ERROR' or msgs:
            return '; '.join(msgs) or _('Xero rejected the record.')
        return None

    # ================================================================ master sync
    def action_sync_all(self):
        self._check_connected()
        total = SyncResult()
        for inst in self:
            inst = inst.with_company(inst.company_id)
            if inst.import_accounts:
                total.add(inst._import_accounts())
            if inst.import_taxes:
                total.add(inst._import_tax_rates())
            if inst._direction_allows('contact', 'import'):
                total.add(inst._import_contacts())
            if inst._direction_allows('item', 'import'):
                total.add(inst._import_items())
            if inst._direction_allows('contact', 'export'):
                total.add(inst._export_contacts())
            if inst._direction_allows('item', 'export'):
                total.add(inst._export_items())
            if inst._direction_allows('invoice', 'import') or inst._direction_allows('bill', 'import'):
                total.add(inst._import_invoices())
            if inst._direction_allows('credit_note', 'import'):
                total.add(inst._import_credit_notes())
            total.add(inst._export_moves())
            if inst._direction_allows('payment', 'import'):
                total.add(inst._import_payments())
            if inst._direction_allows('payment', 'export'):
                total.add(inst._export_payments())
            inst.last_sync_at = fields.Datetime.now()
        return self._notify(
            _('Sync finished: %(c)s created, %(u)s updated, %(s)s skipped, %(e)s errors.',
              c=total['created'], u=total['updated'], s=total['skipped'], e=total['errors']),
            kind='warning' if total['errors'] else 'success', sticky=bool(total['errors']))

    # ============================================================ settings import
    def _import_accounts(self):
        self.ensure_one()
        res = SyncResult()
        data = self._get_client().get('Accounts')
        existing = {m.code: m for m in self.account_map_ids}
        for acc in data.get('Accounts') or []:
            code = acc.get('Code')
            if not code:
                # Bank accounts may have no code in Xero; key them by name
                code = (acc.get('Name') or acc.get('AccountID') or '')[:30]
            vals = {
                'xero_account_id': acc.get('AccountID'), 'name': acc.get('Name'),
                'xero_type': acc.get('Type'), 'xero_class': acc.get('Class'),
                'xero_status': acc.get('Status'),
            }
            amap = existing.get(code)
            if amap:
                amap.write(vals)
                res['updated'] += 1
            else:
                vals.update(instance_id=self.id, code=code)
                odoo_acc = self.env['account.account'].search([
                    ('code', '=', code), ('company_ids', 'in', self.company_id.id)], limit=1)
                vals['account_id'] = odoo_acc.id or False
                existing[code] = self.env['xero.account.map'].create(vals)
                res['created'] += 1
        self._log(_('Import chart of accounts'), 'import',
                  message=_('%(c)s new, %(u)s updated', c=res['created'], u=res['updated']))
        return res

    def _import_tax_rates(self):
        self.ensure_one()
        res = SyncResult()
        data = self._get_client().get('TaxRates')
        existing = {m.tax_type: m for m in self.tax_map_ids}
        Tax = self.env['account.tax']
        for rate in data.get('TaxRates') or []:
            tax_type = rate.get('TaxType')
            if not tax_type:
                continue
            effective = float(rate.get('EffectiveRate') or rate.get('DisplayTaxRate') or 0.0)
            vals = {
                'name': rate.get('Name'), 'rate': effective, 'xero_status': rate.get('Status'),
                'can_apply_to_revenue': bool(rate.get('CanApplyToRevenue')),
                'can_apply_to_expenses': bool(rate.get('CanApplyToExpenses')),
            }
            tmap = existing.get(tax_type)
            if tmap:
                tmap.write(vals)
                res['updated'] += 1
                continue
            vals.update(instance_id=self.id, tax_type=tax_type)
            base = [('company_id', '=', self.company_id.id), ('amount_type', '=', 'percent')]
            if vals['can_apply_to_revenue']:
                vals['sale_tax_id'] = Tax.search(base + [('type_tax_use', '=', 'sale'),
                                                         ('amount', '=', effective)], limit=1).id or False
            if vals['can_apply_to_expenses']:
                vals['purchase_tax_id'] = Tax.search(base + [('type_tax_use', '=', 'purchase'),
                                                             ('amount', '=', effective)], limit=1).id or False
            existing[tax_type] = self.env['xero.tax.map'].create(vals)
            res['created'] += 1
        self._log(_('Import tax rates'), 'import',
                  message=_('%(c)s new, %(u)s updated', c=res['created'], u=res['updated']))
        return res

    # ================================================================== contacts
    def _contact_vals_from_xero(self, c):
        vals = {
            'name': c.get('Name') or ' '.join(filter(None, [c.get('FirstName'), c.get('LastName')])) or c.get('ContactID'),
            'email': c.get('EmailAddress') or False,
            'vat': c.get('TaxNumber') or False,
            'ref': c.get('AccountNumber') or c.get('ContactNumber') or False,
            'is_company': True,
        }
        for phone in c.get('Phones') or []:
            number = ' '.join(filter(None, [phone.get('PhoneCountryCode'), phone.get('PhoneAreaCode'),
                                            phone.get('PhoneNumber')])).strip()
            if not number or not phone.get('PhoneNumber'):
                continue
            if phone.get('PhoneType') == 'DEFAULT':
                vals['phone'] = number
            elif phone.get('PhoneType') == 'MOBILE':
                # Odoo 19 has a single phone field: use mobile only as fallback
                vals.setdefault('phone', number)
        addresses = c.get('Addresses') or []
        addr = next((a for a in addresses if a.get('AddressType') == 'STREET' and a.get('AddressLine1')), None) \
            or next((a for a in addresses if a.get('AddressLine1')), None)
        if addr:
            vals.update({
                'street': addr.get('AddressLine1') or False,
                'street2': ', '.join(filter(None, [addr.get(k) for k in
                                                   ('AddressLine2', 'AddressLine3', 'AddressLine4')])) or False,
                'city': addr.get('City') or False,
                'zip': addr.get('PostalCode') or False,
            })
            country = self._find_country(addr.get('Country'))
            vals['country_id'] = country.id or False
            if addr.get('Region'):
                state_domain = ['|', ('code', '=ilike', addr['Region']), ('name', '=ilike', addr['Region'])]
                if country:
                    state_domain = [('country_id', '=', country.id)] + state_domain
                state = self.env['res.country.state'].search(state_domain, limit=1)
                vals['state_id'] = state.id or False
        return vals

    def _find_country(self, value):
        Country = self.env['res.country']
        if not value:
            return Country
        value = value.strip()
        if len(value) == 2:
            country = Country.search([('code', '=ilike', value)], limit=1)
            if country:
                return country
        return Country.search([('name', '=ilike', value)], limit=1)

    def _match_partner(self, vals):
        Partner = self.env['res.partner']
        domain = [('parent_id', '=', False), ('company_id', 'in', (False, self.company_id.id))]
        if self.auto_match_partner == 'none':
            return Partner
        if self.auto_match_partner == 'email' and vals.get('email'):
            partner = Partner.search(domain + [('email', '=ilike', vals['email'])], limit=1)
            if partner:
                return partner
        if vals.get('name'):
            return Partner.search(domain + [('name', '=ilike', vals['name'])], limit=1)
        return Partner

    def _import_contact_record(self, c):
        """Create/update one partner from a Xero contact dict. Returns (partner, action)."""
        Map = self._map()
        xid = c.get('ContactID')
        partner = Map._find_record(self, 'res.partner', xid)
        if c.get('ContactStatus') == 'ARCHIVED':
            if partner:
                partner.active = False
                return partner, 'updated'
            return partner, 'skipped'
        vals = self._contact_vals_from_xero(c)
        if c.get('IsCustomer'):
            vals['customer_rank'] = max(partner.customer_rank if partner else 0, 1)
        if c.get('IsSupplier'):
            vals['supplier_rank'] = max(partner.supplier_rank if partner else 0, 1)
        action = 'updated'
        if not partner:
            partner = self._match_partner(vals)
        if partner:
            partner.write(vals)
        else:
            partner = self.env['res.partner'].create(vals)
            action = 'created'
        Map._link(self, partner, xid, 'contact', number=c.get('ContactNumber'),
                  updated=c.get('UpdatedDateUTC'), direction='import')
        return partner, action

    def _import_contacts(self, xero_ids=None, full=False):
        self.ensure_one()
        res = SyncResult()
        client = self._get_client()
        started = fields.Datetime.now()
        if xero_ids:
            records = []
            for xid in xero_ids:
                records += client.get('Contacts/%s' % xid).get('Contacts') or []
        else:
            since = None if full else self.last_import_contact
            records = client.get_all('Contacts', 'Contacts', params={'includeArchived': 'true'},
                                     modified_since=since)
        for c in records:
            try:
                with self.env.cr.savepoint():
                    partner, action = self._import_contact_record(c)
                res[action] += 1
                if action != 'skipped':
                    self._log(_('Import contact'), 'import', record=partner, xero_id=c.get('ContactID'))
            except Exception as exc:
                res['errors'] += 1
                self._log(_('Import contact'), 'import', 'error', xero_id=c.get('ContactID'),
                          message='%s: %s' % (c.get('Name'), exc))
        if not xero_ids:
            self.last_import_contact = started
        return res

    def _get_or_import_partner(self, contact):
        """Partner for a (partial) Xero contact embedded in a document."""
        xid = (contact or {}).get('ContactID')
        if not xid:
            raise UserError(_('The Xero document has no contact.'))
        partner = self._map()._find_record(self, 'res.partner', xid)
        if partner:
            return partner
        full = self._get_client().get('Contacts/%s' % xid).get('Contacts') or [contact]
        partner, _action = self._import_contact_record(full[0])
        return partner

    def _contact_payload(self, partner):
        partner = partner.commercial_partner_id
        payload = {
            'Name': (partner.name or '')[:255],
            'EmailAddress': partner.email or '',
            'TaxNumber': (partner.vat or '')[:50],
            'AccountNumber': (partner.ref or '')[:50],
            'Phones': [{'PhoneType': 'DEFAULT', 'PhoneNumber': (partner.phone or '')[:50]}],
            'Addresses': [{
                'AddressType': 'STREET',
                'AddressLine1': partner.street or '',
                'AddressLine2': partner.street2 or '',
                'City': partner.city or '',
                'Region': partner.state_id.name or '',
                'PostalCode': partner.zip or '',
                'Country': partner.country_id.code or '',
            }, {
                'AddressType': 'POBOX',
                'AddressLine1': partner.street or '',
                'AddressLine2': partner.street2 or '',
                'City': partner.city or '',
                'Region': partner.state_id.name or '',
                'PostalCode': partner.zip or '',
                'Country': partner.country_id.code or '',
            }],
        }
        if partner.is_company is False and ' ' in (partner.name or ''):
            first, last = partner.name.split(' ', 1)
            payload.update(FirstName=first[:255], LastName=last[:255])
        bank = partner.bank_ids[:1]
        if bank:
            payload['BankAccountDetails'] = (bank.acc_number or '')[:50]
        link = self._map()._get_link(self, partner)
        if link:
            payload['ContactID'] = link.xero_id
        return payload

    def _contacts_to_export(self):
        partners = self.env['res.partner'].search([
            ('parent_id', '=', False), ('company_id', 'in', (False, self.company_id.id)),
            '|', ('customer_rank', '>', 0), ('supplier_rank', '>', 0)])
        return self._filter_changed(partners)

    def _filter_changed(self, records):
        links = {m.res_id: m for m in self._map().search([
            ('instance_id', '=', self.id), ('res_model', '=', records._name), ('res_id', 'in', records.ids)])}
        return records.filtered(lambda r: r.id not in links or not links[r.id].last_sync
                                or (r.write_date and r.write_date > links[r.id].last_sync))

    def _export_contacts(self, partners=None):
        self.ensure_one()
        partners = (partners.mapped('commercial_partner_id') if partners is not None
                    else self._contacts_to_export())
        return self._export_batch(
            partners, 'Contacts', 'Contacts', 'ContactID', 'contact', self._contact_payload,
            _('Export contact'), number_key='ContactNumber', on_error=self._resolve_duplicate_contact)

    def _resolve_duplicate_contact(self, partner, payload, message):
        """Xero contact names are unique: link to the existing Xero contact and update it."""
        if 'already assigned to another contact' not in (message or '') or payload.get('ContactID'):
            return None
        found = self._get_client().get('Contacts', params={
            'where': 'Name=="%s"' % _xero_where_string(payload['Name'])}).get('Contacts') or []
        if not found:
            return None
        payload = dict(payload, ContactID=found[0]['ContactID'])
        result = self._get_client().post('Contacts', {'Contacts': [payload]}).get('Contacts') or []
        return result[0] if result else None

    # ===================================================================== items
    def _import_items(self, full=False):
        self.ensure_one()
        res = SyncResult()
        started = fields.Datetime.now()
        since = None if full else self.last_import_item
        items = self._get_client().get_all('Items', 'Items', modified_since=since, paged=False)
        for item in items:
            try:
                with self.env.cr.savepoint():
                    product, action = self._import_item_record(item)
                res[action] += 1
                self._log(_('Import item'), 'import', record=product, xero_id=item.get('ItemID'))
            except Exception as exc:
                res['errors'] += 1
                self._log(_('Import item'), 'import', 'error', xero_id=item.get('ItemID'),
                          message='%s: %s' % (item.get('Code'), exc))
        self.last_import_item = started
        return res

    def _import_item_record(self, item):
        Map = self._map()
        Product = self.env['product.product']
        product = Map._find_record(self, 'product.product', item.get('ItemID'))
        if not product and item.get('Code'):
            product = Product.search([('default_code', '=', item['Code']),
                                      ('company_id', 'in', (False, self.company_id.id))], limit=1)
        sales = item.get('SalesDetails') or {}
        purchase = item.get('PurchaseDetails') or {}
        vals = {
            'name': item.get('Name') or item.get('Code'),
            'default_code': item.get('Code'),
            'sale_ok': bool(item.get('IsSold', True)),
            'purchase_ok': bool(item.get('IsPurchased', True)),
            'description_sale': item.get('Description') or False,
            'description_purchase': item.get('PurchaseDescription') or False,
        }
        if sales.get('UnitPrice') is not None:
            vals['list_price'] = float(sales['UnitPrice'])
        if purchase.get('UnitPrice') is not None:
            vals['standard_price'] = float(purchase['UnitPrice'])
        action = 'updated'
        if product:
            product.write(vals)
        else:
            vals['type'] = 'consu'
            product = Product.create(vals)
            action = 'created'
        Map._link(self, product, item['ItemID'], 'item', number=item.get('Code'),
                  updated=item.get('UpdatedDateUTC'), direction='import')
        return product, action

    def _item_payload(self, product):
        if not product.default_code:
            raise UserError(_('Product "%s" has no Internal Reference (required as Xero item code).',
                              product.display_name))
        income = product.property_account_income_id or product.categ_id.property_account_income_categ_id
        expense = product.property_account_expense_id or product.categ_id.property_account_expense_categ_id
        payload = {
            'Code': product.default_code[:30],
            'Name': (product.name or product.default_code)[:50],
            'Description': (product.description_sale or product.name or '')[:4000],
            'PurchaseDescription': (product.description_purchase or product.name or '')[:4000],
            'IsSold': bool(product.sale_ok),
            'IsPurchased': bool(product.purchase_ok),
        }
        if product.sale_ok:
            sales = {'UnitPrice': product.lst_price,
                     'AccountCode': self._account_code_for(income, self.default_sale_account_code)}
            try:
                tax_type = self._tax_type_for(product.taxes_id.filtered(
                    lambda t: t.company_id == self.company_id), 'sale')
            except UserError:
                tax_type = None
            if tax_type:
                sales['TaxType'] = tax_type
            payload['SalesDetails'] = sales
        if product.purchase_ok:
            purchase = {'UnitPrice': product.standard_price,
                        'AccountCode': self._account_code_for(expense, self.default_purchase_account_code)}
            try:
                tax_type = self._tax_type_for(product.supplier_taxes_id.filtered(
                    lambda t: t.company_id == self.company_id), 'purchase')
            except UserError:
                tax_type = None
            if tax_type:
                purchase['TaxType'] = tax_type
            payload['PurchaseDetails'] = purchase
        link = self._map()._get_link(self, product)
        if link:
            payload['ItemID'] = link.xero_id
        return payload

    def _export_items(self, products=None):
        self.ensure_one()
        if products is None:
            products = self.env['product.product'].search([
                ('default_code', '!=', False), ('company_id', 'in', (False, self.company_id.id)),
                '|', ('sale_ok', '=', True), ('purchase_ok', '=', True)])
            products = self._filter_changed(products)
        return self._export_batch(products, 'Items', 'Items', 'ItemID', 'item', self._item_payload,
                                  _('Export item'), number_key='Code')

    # =========================================================== generic export
    def _export_batch(self, records, endpoint, key, id_key, xero_type, build, operation,
                      number_key=None, on_error=None):
        res = SyncResult()
        if not records:
            return res
        client = self._get_client()
        Map = self._map()
        records = list(records)
        for start in range(0, len(records), BATCH_SIZE):
            chunk, payloads = [], []
            for rec in records[start:start + BATCH_SIZE]:
                try:
                    payloads.append(build(rec))
                    chunk.append(rec)
                except UserError as exc:
                    res['errors'] += 1
                    self._log(operation, 'export', 'error', record=rec, message=str(exc))
            if not payloads:
                continue
            try:
                response = client.post(endpoint, {key: payloads}, params={'summarizeErrors': 'false'})
            except xc.XeroApiError as exc:
                for rec in chunk:
                    res['errors'] += 1
                    self._log(operation, 'export', 'error', record=rec, message=str(exc))
                continue
            results = response.get(key) or []
            for rec, payload, item in zip(chunk, payloads, results):
                error = self._result_errors(item)
                if error and on_error:
                    try:
                        fixed = on_error(rec, payload, error)
                    except xc.XeroApiError as exc:
                        fixed, error = None, '%s / %s' % (error, exc)
                    if fixed and not self._result_errors(fixed):
                        item, error = fixed, None
                if error:
                    res['errors'] += 1
                    self._log(operation, 'export', 'error', record=rec, message=error)
                    continue
                existed = bool(payload.get(id_key))
                Map._link(self, rec, item[id_key], xero_type,
                          number=item.get(number_key) if number_key else None,
                          updated=item.get('UpdatedDateUTC'), direction='export')
                res['updated' if existed else 'created'] += 1
                self._log(operation, 'export', record=rec, xero_id=item[id_key])
        return res

    def _export_records(self, records):
        """Dispatch export of any supported recordset (used by buttons & retry)."""
        self.ensure_one()
        self._check_connected()
        model = records._name
        if model == 'res.partner':
            return self._export_contacts(records)
        if model == 'product.product':
            return self._export_items(records)
        if model == 'product.template':
            return self._export_items(records.product_variant_ids)
        if model == 'account.move':
            return self._export_moves(records, force=True)
        if model == 'account.payment':
            return self._export_payments(records)
        raise UserError(_('Records of type %s cannot be exported to Xero.', model))

    # ============================================================ invoices export
    def _move_payload(self, move):
        if move.state != 'posted':
            raise UserError(_('Only posted documents can be exported to Xero (%s).', move.display_name))
        endpoint, _key, xtype, _obj = MOVE_TYPE_TO_XERO[move.move_type]
        kind = 'sale' if move.move_type in ('out_invoice', 'out_refund') else 'purchase'
        contact_link = self._map()._get_link(self, move.commercial_partner_id)
        if not contact_link:
            self._export_contacts(move.commercial_partner_id)
            contact_link = self._map()._get_link(self, move.commercial_partner_id)
            if not contact_link:
                raise UserError(_('The contact "%s" could not be exported to Xero (see logs).',
                                  move.commercial_partner_id.display_name))
        default_code = self.default_sale_account_code if kind == 'sale' else self.default_purchase_account_code
        lines, has_tax, inclusive = [], False, False
        for line in move.invoice_line_ids:
            if line.display_type in ('line_section', 'line_subsection', 'line_note'):
                if line.name:
                    lines.append({'Description': line.name[:4000]})
                continue
            if line.display_type != 'product':
                continue
            vals = {
                'Description': (line.name or line.product_id.display_name or '/')[:4000],
                'Quantity': line.quantity,
                'UnitAmount': line.price_unit,
                'AccountCode': self._account_code_for(line.account_id, default_code),
            }
            if line.discount:
                vals['DiscountRate'] = line.discount
            if line.product_id and line.product_id.default_code:
                item_link = self._map()._get_link(self, line.product_id)
                if item_link:
                    vals['ItemCode'] = line.product_id.default_code[:30]
            tax_type = self._tax_type_for(line.tax_ids, kind)
            if tax_type:
                vals['TaxType'] = tax_type
                has_tax = True
                if any(line.tax_ids.mapped('price_include')):
                    inclusive = True
            lines.append(vals)
        if not any('Quantity' in l for l in lines):
            raise UserError(_('%s has no invoice lines to export.', move.display_name))
        payload = {
            'Type': xtype,
            'Contact': {'ContactID': contact_link.xero_id},
            'Date': fields.Date.to_string(move.invoice_date or move.date),
            'CurrencyCode': move.currency_id.name,
            'LineAmountTypes': 'Inclusive' if inclusive else ('Exclusive' if has_tax else 'NoTax'),
            'Status': self.export_invoice_status,
            'LineItems': lines,
        }
        if move.move_type in ('out_invoice', 'in_invoice'):
            payload['DueDate'] = fields.Date.to_string(move.invoice_date_due or move.invoice_date or move.date)
        if xtype == 'ACCREC':
            payload['InvoiceNumber'] = move.name
            payload['Reference'] = (move.ref or move.payment_reference or '')[:255]
        elif xtype == 'ACCPAY':
            payload['InvoiceNumber'] = (move.ref or move.name)[:255]
        elif xtype == 'ACCRECCREDIT':
            payload['CreditNoteNumber'] = move.name
            payload['Reference'] = (move.ref or '')[:255]
        else:
            payload['CreditNoteNumber'] = (move.ref or move.name)[:255]
        link = self._map()._get_link(self, move)
        if link:
            payload['InvoiceID' if endpoint == 'Invoices' else 'CreditNoteID'] = link.xero_id
        return payload

    def _moves_to_export(self):
        types = []
        if self._direction_allows('invoice', 'export'):
            types.append('out_invoice')
        if self._direction_allows('bill', 'export'):
            types.append('in_invoice')
        if self._direction_allows('credit_note', 'export'):
            types += ['out_refund', 'in_refund']
        if not types:
            return self.env['account.move']
        domain = [('move_type', 'in', types), ('state', '=', 'posted'),
                  ('company_id', '=', self.company_id.id)]
        if self.import_from_date:
            domain.append(('invoice_date', '>=', self.import_from_date))
        moves = self.env['account.move'].search(domain)
        linked = set(self._map().search([('instance_id', '=', self.id), ('res_model', '=', 'account.move'),
                                         ('res_id', 'in', moves.ids)]).mapped('res_id'))
        return moves.filtered(lambda m: m.id not in linked)

    def _export_moves(self, moves=None, force=False):
        self.ensure_one()
        res = SyncResult()
        if moves is None:
            moves = self._moves_to_export()
        moves = moves.filtered(lambda m: m.move_type in MOVE_TYPE_TO_XERO)
        if not force:
            moves = moves.filtered(lambda m: self._direction_allows(
                MOVE_TYPE_TO_XERO[m.move_type][3], 'export'))
        # Make sure items used on the documents exist in Xero first
        if self._direction_allows('item', 'export'):
            products = moves.invoice_line_ids.product_id.filtered('default_code')
            unlinked = products.filtered(lambda p: not self._map()._get_link(self, p))
            if unlinked:
                res.add(self._export_items(unlinked))
        # Xero no longer accepts mixed ACCREC/ACCPAY payloads: batch per type
        by_type = defaultdict(lambda: self.env['account.move'])
        for move in moves:
            by_type[move.move_type] |= move
        for move_type, group in by_type.items():
            endpoint, key, _xtype, obj = MOVE_TYPE_TO_XERO[move_type]
            id_key = 'InvoiceID' if endpoint == 'Invoices' else 'CreditNoteID'
            number_key = 'InvoiceNumber' if endpoint == 'Invoices' else 'CreditNoteNumber'
            labels = {'out_invoice': _('Export invoice'), 'in_invoice': _('Export bill'),
                      'out_refund': _('Export credit note'), 'in_refund': _('Export vendor credit note')}
            res.add(self._export_batch(group, endpoint, key, id_key, obj, self._move_payload,
                                       labels[move_type], number_key=number_key))
        return res

    # ============================================================ invoices import
    def _import_invoices(self, xero_ids=None, full=False):
        self.ensure_one()
        types = []
        if self._direction_allows('invoice', 'import'):
            types.append('ACCREC')
        if self._direction_allows('bill', 'import'):
            types.append('ACCPAY')
        if xero_ids:
            types = ['ACCREC', 'ACCPAY']
        if not types:
            return SyncResult()
        return self._import_documents('Invoices', 'Invoices', 'InvoiceID', 'InvoiceNumber',
                                      types, 'last_import_invoice', xero_ids, full)

    def _import_credit_notes(self, xero_ids=None, full=False):
        self.ensure_one()
        return self._import_documents('CreditNotes', 'CreditNotes', 'CreditNoteID', 'CreditNoteNumber',
                                      ['ACCRECCREDIT', 'ACCPAYCREDIT'], 'last_import_credit_note',
                                      xero_ids, full)

    def _import_documents(self, endpoint, key, id_key, number_key, types, stamp_field, xero_ids, full):
        res = SyncResult()
        client = self._get_client()
        started = fields.Datetime.now()
        statuses = ['AUTHORISED', 'PAID', 'VOIDED', 'DELETED']
        if self.import_draft_documents:
            statuses += ['DRAFT', 'SUBMITTED']
        if xero_ids:
            docs = []
            for xid in xero_ids:
                docs += client.get('%s/%s' % (endpoint, xid)).get(key) or []
        else:
            where = ' OR '.join('Type=="%s"' % t for t in types)
            if self.import_from_date:
                d = self.import_from_date
                where = '(%s) AND Date>=DateTime(%s,%02d,%02d)' % (where, d.year, d.month, d.day)
            params = {'where': where}
            if endpoint == 'Invoices':
                params['Statuses'] = ','.join(statuses)
            since = None if full else self[stamp_field]
            docs = client.get_all(endpoint, key, params=params, modified_since=since)
        for doc in docs:
            if doc.get('Type') not in types or doc.get('Status') not in statuses:
                continue
            try:
                with self.env.cr.savepoint():
                    move, action, note = self._import_document(doc, id_key, number_key)
                res[action] += 1
                if action != 'skipped' or note:
                    self._log(_('Import %s', doc.get('Type')), 'import', record=move,
                              xero_id=doc.get(id_key), message=note)
            except Exception as exc:
                res['errors'] += 1
                self._log(_('Import %s', doc.get('Type')), 'import', 'error', xero_id=doc.get(id_key),
                          message='%s: %s' % (doc.get(number_key) or doc.get(id_key), exc))
        if not xero_ids:
            self[stamp_field] = started
        return res

    def _import_document(self, doc, id_key, number_key):
        Map = self._map()
        xid = doc[id_key]
        move = Map._find_record(self, 'account.move', xid)
        status = doc.get('Status')
        if status in ('VOIDED', 'DELETED'):
            if move and move.state != 'cancel':
                if move.state == 'posted':
                    move.button_draft()
                move.button_cancel()
                return move, 'updated', _('Cancelled because it was %s in Xero.', status.lower())
            return move, 'skipped', None
        if move and move.state != 'draft':
            return move, 'skipped', None  # posted documents are never rewritten
        move_type = XERO_TYPE_TO_MOVE[doc['Type']]
        kind = 'sale' if move_type in ('out_invoice', 'out_refund') else 'purchase'
        if 'LineItems' not in doc:
            endpoint = 'Invoices' if id_key == 'InvoiceID' else 'CreditNotes'
            doc = (self._get_client().get('%s/%s' % (endpoint, xid)).get(endpoint) or [doc])[0]
        partner = self._get_or_import_partner(doc.get('Contact'))
        currency = self.env['res.currency'].with_context(active_test=False).search(
            [('name', '=', doc.get('CurrencyCode') or self.company_id.currency_id.name)], limit=1)
        if not currency:
            raise UserError(_('Currency %s does not exist in Odoo.', doc.get('CurrencyCode')))
        if not currency.active:
            currency.sudo().active = True
        journal = self.sale_journal_id if kind == 'sale' else self.purchase_journal_id
        number = doc.get(number_key)
        vals = {
            'move_type': move_type,
            'partner_id': partner.id,
            'invoice_date': xc.parse_xero_date(doc.get('DateString') or doc.get('Date')),
            'currency_id': currency.id,
            'ref': (number if kind == 'purchase' else doc.get('Reference') or number) or False,
            'payment_reference': number or False,
            'company_id': self.company_id.id,
            'invoice_line_ids': [(5, 0, 0)] + [(0, 0, l) for l in self._move_lines_from_xero(doc, kind)],
        }
        due = xc.parse_xero_date(doc.get('DueDateString') or doc.get('DueDate'))
        if due and move_type in ('out_invoice', 'in_invoice'):
            vals['invoice_date_due'] = due
            vals['invoice_payment_term_id'] = False
        if journal:
            vals['journal_id'] = journal.id
        action = 'updated'
        if move:
            move.write(vals)
        else:
            move = self.env['account.move'].with_context(default_move_type=move_type).create(vals)
            action = 'created'
        Map._link(self, move, xid, MOVE_TYPE_TO_XERO[move_type][3], number=number,
                  updated=doc.get('UpdatedDateUTC'), direction='import')
        if self.import_post_moves and status in ('AUTHORISED', 'PAID'):
            move.with_context(xero_importing=True).action_post()
        note = None
        total = doc.get('Total')
        if total is not None and float_compare(move.amount_total, float(total),
                                               precision_rounding=currency.rounding) != 0:
            note = _('Total differs from Xero: Odoo %(o)s vs Xero %(x)s. Check tax mapping.',
                     o=move.amount_total, x=total)
        return move, action, note

    def _move_lines_from_xero(self, doc, kind):
        line_type = doc.get('LineAmountTypes') or 'Exclusive'
        fallback = self.default_income_account_id if kind == 'sale' else self.default_expense_account_id
        lines = []
        for li in doc.get('LineItems') or []:
            qty = float(li.get('Quantity') or 0.0)
            line_amount = float(li.get('LineAmount') or 0.0)
            if not li.get('ItemCode') and float_is_zero(qty, precision_digits=6) and float_is_zero(line_amount, precision_digits=6):
                if li.get('Description'):
                    lines.append({'display_type': 'line_note', 'name': li['Description']})
                continue
            if float_is_zero(qty, precision_digits=6):
                qty = 1.0
            product = self._product_for_item_code(li.get('ItemCode'))
            vals = {
                'name': li.get('Description') or (product.display_name if product else '/'),
                'quantity': qty,
                'price_unit': float(li.get('UnitAmount') or 0.0),
                'discount': float(li.get('DiscountRate') or 0.0),
            }
            if product:
                vals['product_id'] = product.id
            account = self._odoo_account_for(li.get('AccountCode'), fallback)
            if account:
                vals['account_id'] = account.id
            tax_amount = float(li.get('TaxAmount') or 0.0)
            taxes = self.env['account.tax']
            if line_type != 'NoTax' and li.get('TaxType'):
                taxes = self._odoo_taxes_for(li['TaxType'], kind)
                if taxes is None:
                    if not float_is_zero(tax_amount, precision_digits=4):
                        raise UserError(_('Xero tax rate "%s" is not mapped to an Odoo tax. Map it in '
                                          'Xero ▸ Configuration ▸ Tax Rates and sync again.', li['TaxType']))
                    taxes = self.env['account.tax']
            vals['tax_ids'] = [(6, 0, taxes.ids)]
            if line_type == 'Inclusive' and taxes and not any(taxes.mapped('price_include')):
                # Odoo tax is tax-excluded: convert Xero's tax-inclusive amount
                vals['price_unit'] = (line_amount - tax_amount) / qty
                vals['discount'] = 0.0
            elif line_type == 'Exclusive' and taxes and any(taxes.mapped('price_include')):
                vals['price_unit'] = (line_amount + tax_amount) / qty
                vals['discount'] = 0.0
            lines.append(vals)
        return lines

    def _product_for_item_code(self, code):
        if not code:
            return self.env['product.product']
        Product = self.env['product.product']
        product = Product.search([('default_code', '=', code),
                                  ('company_id', 'in', (False, self.company_id.id))], limit=1)
        if product or not self.create_missing_products:
            return product
        items = self._get_client().get('Items/%s' % code).get('Items') or []
        if items:
            product, _action = self._import_item_record(items[0])
            return product
        return Product.create({'name': code, 'default_code': code, 'type': 'consu'})

    # ================================================================= payments
    def _import_payments(self, full=False):
        self.ensure_one()
        res = SyncResult()
        started = fields.Datetime.now()
        since = None if full else self.last_import_payment
        where = None
        if self.import_from_date:
            d = self.import_from_date
            where = 'Date>=DateTime(%s,%02d,%02d)' % (d.year, d.month, d.day)
        params = {'where': where} if where else {}
        for pay in self._get_client().get_all('Payments', 'Payments', params=params, modified_since=since):
            try:
                with self.env.cr.savepoint():
                    record, action, note = self._import_payment_record(pay)
                res[action] += 1
                if action != 'skipped' or note:
                    self._log(_('Import payment'), 'import', 'skipped' if action == 'skipped' else 'success',
                              record=record or None, xero_id=pay.get('PaymentID'), message=note)
            except Exception as exc:
                res['errors'] += 1
                self._log(_('Import payment'), 'import', 'error', xero_id=pay.get('PaymentID'),
                          message=str(exc))
        self.last_import_payment = started
        return res

    def _import_payment_record(self, pay):
        Map = self._map()
        xid = pay['PaymentID']
        payment = Map._find_record(self, 'account.payment', xid)
        if pay.get('Status') == 'DELETED':
            if payment and payment.state != 'canceled':
                payment.action_draft()
                payment.action_cancel()
                return payment, 'updated', _('Cancelled because it was deleted in Xero.')
            return payment, 'skipped', None
        if payment:
            return payment, 'skipped', None
        doc = pay.get('Invoice') or pay.get('CreditNote') or {}
        doc_id = doc.get('InvoiceID') or doc.get('CreditNoteID')
        move = Map._find_record(self, 'account.move', doc_id) if doc_id else self.env['account.move']
        if not move:
            return payment, 'skipped', _('Payment %s: the related Xero document is not synced to Odoo.', xid)
        if move.state != 'posted' or move.payment_state in ('paid', 'in_payment', 'reversed'):
            return payment, 'skipped', _('%s is not open in Odoo; payment not registered.', move.display_name)
        journal = self._journal_for_bank_code((pay.get('Account') or {}).get('Code'))
        if not journal:
            raise UserError(_('Set a Payment Journal on the Xero connection.'))
        amount = abs(float(pay.get('Amount') or 0.0))
        amount = min(amount, abs(move.amount_residual)) if move.amount_residual else amount
        wizard = self.env['account.payment.register'].with_context(
            active_model='account.move', active_ids=move.ids).create({
                'payment_date': xc.parse_xero_date(pay.get('Date')) or fields.Date.today(),
                'journal_id': journal.id,
                'amount': amount,
                'communication': pay.get('Reference') or move.name,
            })
        payments = wizard._create_payments()
        Map._link(self, payments[:1], xid, 'payment', number=move.name,
                  updated=pay.get('UpdatedDateUTC'), direction='import')
        return payments[:1], 'created', None

    def _payment_lines(self, payment):
        """List of (move, amount) allocations of an Odoo payment to documents."""
        docs = (payment.invoice_ids | payment.reconciled_invoice_ids | payment.reconciled_bill_ids)
        docs = docs.filtered(lambda m: m.state == 'posted' and m.move_type in MOVE_TYPE_TO_XERO)
        remaining = payment.amount
        allocations = []
        for doc in docs.sorted('invoice_date'):
            if float_compare(remaining, 0, precision_rounding=payment.currency_id.rounding) <= 0:
                break
            amount = remaining if len(docs) == 1 else min(remaining, doc.amount_total)
            allocations.append((doc, amount))
            remaining -= amount
        return allocations

    def _payment_payloads(self, payment):
        if payment.state not in ('in_process', 'paid'):
            raise UserError(_('Only confirmed payments can be exported (%s).', payment.display_name))
        allocations = self._payment_lines(payment)
        if not allocations:
            raise UserError(_('Payment %s is not linked to any invoice or bill.', payment.display_name))
        payloads = []
        for doc, amount in allocations:
            link = self._map()._get_link(self, doc)
            if not link:
                self._export_moves(doc, force=True)
                link = self._map()._get_link(self, doc)
                if not link:
                    raise UserError(_('%s could not be exported to Xero first (see logs).', doc.display_name))
            ref = {'InvoiceID': link.xero_id} if doc.move_type in ('out_invoice', 'in_invoice') \
                else {'CreditNoteID': link.xero_id}
            payloads.append({
                'Invoice' if 'InvoiceID' in ref else 'CreditNote': ref,
                'Account': {'Code': self._bank_code_for(payment.journal_id)},
                'Date': fields.Date.to_string(payment.date),
                'Amount': round(amount, 2),
                'Reference': (payment.memo or payment.name or '')[:255],
            })
        return payloads

    def _export_payments(self, payments=None):
        self.ensure_one()
        res = SyncResult()
        if payments is None:
            domain = [('state', 'in', ('in_process', 'paid')), ('company_id', '=', self.company_id.id)]
            if self.import_from_date:
                domain.append(('date', '>=', self.import_from_date))
            payments = self.env['account.payment'].search(domain)
            linked = set(self._map().search([('instance_id', '=', self.id), ('res_model', '=', 'account.payment'),
                                             ('res_id', 'in', payments.ids)]).mapped('res_id'))
            payments = payments.filtered(lambda p: p.id not in linked and (
                p.invoice_ids or p.reconciled_invoice_ids or p.reconciled_bill_ids))
        client = self._get_client()
        Map = self._map()
        for payment in payments:
            if Map._get_link(self, payment):
                res['skipped'] += 1
                continue
            try:
                payloads = self._payment_payloads(payment)
                response = client.put('Payments', {'Payments': payloads}, params={'summarizeErrors': 'false'})
                results = response.get('Payments') or []
                errors = [e for e in (self._result_errors(r) for r in results) if e]
                if errors or not results:
                    raise UserError('; '.join(errors) or _('Empty response from Xero.'))
                Map._link(self, payment, results[0]['PaymentID'], 'payment',
                          number=', '.join(filter(None, [r.get('Invoice', {}).get('InvoiceNumber') or
                                                         r.get('CreditNote', {}).get('CreditNoteNumber')
                                                         for r in results])) or False,
                          direction='export')
                res['created'] += 1
                self._log(_('Export payment'), 'export', record=payment, xero_id=results[0]['PaymentID'])
            except (UserError, xc.XeroApiError) as exc:
                res['errors'] += 1
                self._log(_('Export payment'), 'export', 'error', record=payment, message=str(exc))
        return res
