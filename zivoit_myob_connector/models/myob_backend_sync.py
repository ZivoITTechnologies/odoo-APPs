# -*- coding: utf-8 -*-
"""Synchronisation engine of the MYOB connector."""
import json
import logging
import re
from collections import defaultdict
from datetime import datetime, timedelta

from odoo import _, api, fields, models, modules
from odoo.exceptions import UserError, ValidationError
from odoo.tools import html2plaintext

from ..services.myob_client import MyobApiError, odata_datetime

_logger = logging.getLogger(__name__)


def _in_test():
    return bool(modules.module.current_test)

ENDPOINTS = {
    'customer': 'Contact/Customer',
    'supplier': 'Contact/Supplier',
    'item': 'Inventory/Item',
    'invoice': 'Sale/Invoice',
    'bill': 'Purchase/Bill',
    'customer_payment': 'Sale/CustomerPayment',
    'supplier_payment': 'Purchase/SupplierPayment',
    'account': 'GeneralLedger/Account',
    'tax': 'GeneralLedger/TaxCode',
}

# Operation order matters: master data first, then contacts and items, then
# documents that reference them, then payments that reference documents.
OPERATION_ORDER = [
    ('master', None),
    ('import_customer', 'import_customers'),
    ('import_supplier', 'import_suppliers'),
    ('import_item', 'import_items'),
    ('export_customer', 'export_customers'),
    ('export_supplier', 'export_suppliers'),
    ('export_item', 'export_items'),
    ('import_invoice', 'import_invoices'),
    ('import_bill', 'import_bills'),
    ('export_invoice', 'export_invoices'),
    ('export_bill', 'export_bills'),
    ('export_payment', 'export_payments'),
    ('import_payment', 'import_payments'),
]

IMPORT_OVERLAP = timedelta(minutes=10)


def _odata_str(value):
    return "'%s'" % (value or '').replace("'", "''")


def _parse_myob_dt(value):
    if not value:
        return None
    value = value.rstrip('Z')
    for fmt in ('%Y-%m-%dT%H:%M:%S.%f', '%Y-%m-%dT%H:%M:%S'):
        try:
            return datetime.strptime(value[:26], fmt)
        except ValueError:
            continue
    return None


def _uid(ref):
    return (ref or {}).get('UID') if isinstance(ref, dict) else None


def deep_merge(base, changes):
    """Merge ``changes`` into a copy of ``base`` (MYOB PUT needs full objects)."""
    result = dict(base or {})
    for key, value in changes.items():
        if key == 'Addresses' and isinstance(value, list) and isinstance(result.get(key), list):
            locations = {a.get('Location'): a for a in value}
            merged = []
            for addr in result[key]:
                if addr.get('Location') in locations:
                    merged.append(deep_merge(addr, locations.pop(addr.get('Location'))))
                else:
                    merged.append(addr)
            merged.extend(locations.values())
            result[key] = merged
        elif isinstance(value, dict) and isinstance(result.get(key), dict) and 'UID' not in value:
            result[key] = deep_merge(result[key], value)
        else:
            result[key] = value
    return result


class SyncRun:
    """Collects counters and log lines for one synchronisation run."""

    def __init__(self, backend, log):
        self.backend = backend
        self.log = log
        self.counts = defaultdict(int)
        self.lines = []

    def add(self, operation, action, record=None, muid=None, message=None, payload=None, level=None):
        level = level or ('error' if action == 'failed' else 'info')
        if action in ('created', 'updated', 'skipped'):
            self.counts[action] += 1
        elif action == 'failed':
            self.counts['errors'] += 1
        self.backend.env['myob.sync.log.line'].sudo().create({
            'log_id': self.log.id,
            'level': level,
            'operation': operation,
            'action': action,
            'res_model': record._name if record else False,
            'res_id': record.id if record else False,
            'record_name': (record.display_name if record else False) or False,
            'myob_uid': muid or False,
            'message': message or False,
            'payload': json.dumps(payload, indent=2, default=str) if payload else False,
        })


class MyobBackendSync(models.Model):
    _inherit = 'myob.backend'

    # ============================================================ entry points
    def action_sync_now(self):
        self.ensure_one()
        log = self._run_sync(trigger='manual')
        return {
            'type': 'ir.actions.act_window', 'res_model': 'myob.sync.log', 'res_id': log.id,
            'view_mode': 'form', 'target': 'current',
        }

    def action_import_master_data(self):
        self.ensure_one()
        log = self._run_sync(operations=['master'], trigger='manual')
        if log.state == 'failed':
            raise UserError(log.summary or _('Import failed, see the sync log.'))
        return self._notify(_('%s accounts and %s tax codes available.', self.account_count, self.tax_code_count))

    @api.model
    def _cron_sync(self):
        backends = self.search([('auto_sync', '=', True), ('state', '=', 'connected'),
                                ('company_file_id', '!=', False)])
        for backend in backends:
            try:
                backend.with_context(myob_autocommit=True)._run_sync(trigger='cron')
            except Exception:  # never let one connection stop the others
                _logger.exception('MYOB scheduled sync failed for %s', backend.name)
                if _in_test():
                    raise
                self.env.cr.rollback()

    def _selected_operations(self):
        self.ensure_one()
        return [op for op, flag in OPERATION_ORDER if flag is None or self[flag]]

    def _run_sync(self, operations=None, trigger='manual'):
        self.ensure_one()
        backend = self.sudo().with_company(self.company_id)
        operations = operations or backend._selected_operations()
        log = self.env['myob.sync.log'].sudo().create({
            'name': _('MYOB Sync %s', fields.Datetime.context_timestamp(self, fields.Datetime.now()).strftime('%Y-%m-%d %H:%M')),
            'backend_id': self.id,
            'trigger': trigger,
        })
        run = SyncRun(backend, log)
        summary = []
        client = None
        try:
            if not backend.company_file_id:
                raise UserError(_('Select a MYOB company file on the connection first.'))
            client = backend._get_client()
            for operation in [op for op, _flag in OPERATION_ORDER if op in operations]:
                try:
                    getattr(backend, '_op_%s' % operation)(client, run)
                except (MyobApiError, UserError, ValidationError) as exc:
                    run.add(operation, 'failed', message=str(exc))
                    summary.append('%s: %s' % (operation, exc))
            state = 'warning' if run.counts['errors'] else 'done'
        except (MyobApiError, UserError) as exc:
            run.add('auth', 'failed', message=str(exc))
            summary.append(str(exc))
            state = 'failed'
            backend.write({'state': 'error', 'last_error': str(exc)})
        log.write({
            'state': state,
            'date_end': fields.Datetime.now(),
            'created_count': run.counts['created'],
            'updated_count': run.counts['updated'],
            'skipped_count': run.counts['skipped'],
            'error_count': run.counts['errors'],
            'api_calls': client.calls if client else 0,
            'summary': '\n'.join(summary) or _('%(c)s created, %(u)s updated, %(s)s skipped, %(e)s errors.',
                                              c=run.counts['created'], u=run.counts['updated'],
                                              s=run.counts['skipped'], e=run.counts['errors']),
        })
        if state != 'failed':
            vals = {'last_sync_date': fields.Datetime.now()}
            if backend.state == 'error':
                vals.update(state='connected', last_error=False)
            backend.write(vals)
        return log

    def _process(self, run, operation, func, record=None, muid=None):
        """Run ``func`` inside a savepoint; log the result or the failure."""
        payload_holder = {}
        try:
            with self.env.cr.savepoint():
                result = func(payload_holder)
        except MyobApiError as exc:
            run.add(operation, 'failed', record=record, muid=muid, message=str(exc),
                    payload=exc.payload or payload_holder.get('payload'))
            return None
        except (UserError, ValidationError) as exc:
            run.add(operation, 'failed', record=record, muid=muid, message=str(exc),
                    payload=payload_holder.get('payload'))
            return None
        except Exception as exc:  # pylint: disable=broad-except
            _logger.exception('MYOB sync error')
            run.add(operation, 'failed', record=record, muid=muid, message=repr(exc),
                    payload=payload_holder.get('payload'))
            return None
        action, rec, myob_uid, message = (list(result) + [None] * 4)[:4]
        run.add(operation, action, record=rec or record, muid=myob_uid or muid, message=message,
                level='info' if action != 'skipped' else 'info')
        if self.env.context.get('myob_autocommit') and not _in_test():
            self.env.cr.commit()  # pylint: disable=invalid-commit
        return result

    def _since_filter(self, mark_field):
        since = self[mark_field]
        if since:
            since = since - IMPORT_OVERLAP
        elif self.import_from_date:
            since = datetime.combine(self.import_from_date, datetime.min.time())
        return ('LastModified gt %s' % odata_datetime(since)) if since else None

    # ============================================================ master data
    def _op_master(self, client, run):
        self._import_accounts(client, run)
        self._import_tax_codes(client, run)

    def _import_accounts(self, client, run):
        Account = self.env['myob.account'].sudo()
        existing = {a.myob_uid: a for a in Account.with_context(active_test=False).search(
            [('backend_id', '=', self.id)])}
        created = updated = 0
        for data in client.get_all(ENDPOINTS['account']):
            vals = {
                'name': data.get('Name') or data.get('DisplayID'),
                'display_code': data.get('DisplayID'),
                'account_type': data.get('Type'),
                'classification': data.get('Classification'),
                'is_header': bool(data.get('IsHeader')),
                'active': data.get('IsActive', True),
            }
            account = existing.get(data['UID'])
            if account:
                account.write(vals)
                updated += 1
            else:
                account = Account.create(dict(vals, backend_id=self.id, myob_uid=data['UID']))
                created += 1
            if not account.odoo_account_id and not account.is_header:
                account.odoo_account_id = self._match_odoo_account(account)
        self._set_default_accounts()
        run.add('master', 'info', message=_('Accounts: %(c)s new, %(u)s updated.', c=created, u=updated))

    def _match_odoo_account(self, myob_account):
        Account = self.env['account.account'].with_company(self.company_id)
        domain = [('company_ids', 'in', self.company_id.id)]
        code = (myob_account.display_code or '').replace('-', '')
        match = Account.search(domain + [('name', '=ilike', myob_account.name)], limit=1)
        if not match and code:
            match = Account.search(domain + [('code', '=', code)], limit=1)
        return match

    def _set_default_accounts(self):
        Account = self.env['myob.account'].sudo()
        base = [('backend_id', '=', self.id), ('is_header', '=', False)]
        if not self.default_income_account_id:
            self.default_income_account_id = Account.search(base + [('classification', '=', 'Income')], limit=1)
        if not self.default_expense_account_id:
            self.default_expense_account_id = Account.search(
                base + [('classification', 'in', ('Expense', 'CostOfSales'))], limit=1)
        if not self.deposit_account_id:
            self.deposit_account_id = Account.search(base + [('account_type', '=', 'Bank')], limit=1)

    def _import_tax_codes(self, client, run):
        TaxCode = self.env['myob.tax.code'].sudo()
        existing = {t.myob_uid: t for t in TaxCode.search([('backend_id', '=', self.id)])}
        count = 0
        for data in client.get_all(ENDPOINTS['tax']):
            vals = {
                'code': data.get('Code'),
                'name': data.get('Description'),
                'tax_type': data.get('Type'),
                'rate': data.get('Rate') or 0.0,
            }
            code = existing.get(data['UID'])
            if code:
                code.write(vals)
            else:
                code = TaxCode.create(dict(vals, backend_id=self.id, myob_uid=data['UID']))
            if not code.odoo_sale_tax_id:
                code.odoo_sale_tax_id = self._match_odoo_tax(code, 'sale')
            if not code.odoo_purchase_tax_id:
                code.odoo_purchase_tax_id = self._match_odoo_tax(code, 'purchase')
            count += 1
        self._set_default_tax_codes()
        run.add('master', 'info', message=_('%s tax codes synchronised.', count))

    def _match_odoo_tax(self, code, use):
        Tax = self.env['account.tax'].with_company(self.company_id)
        candidates = Tax.search([
            ('company_id', '=', self.company_id.id), ('type_tax_use', '=', use),
            ('amount_type', '=', 'percent')])
        candidates = candidates.filtered(lambda t: abs(t.amount - code.rate) < 0.0001)
        if not candidates:
            return Tax
        named = candidates.filtered(lambda t: code.code and code.code.lower() in (t.name or '').lower())
        return (named or candidates)[:1]

    def _set_default_tax_codes(self):
        codes = self.myob_tax_code_ids
        if not codes:
            return
        by_code = {c.code: c for c in codes}
        main = by_code.get('GST') or codes.sorted(lambda c: -c.rate)[:1]
        zero = by_code.get('N-T') or by_code.get('FRE') or codes.filtered(lambda c: not c.rate)[:1]
        if not self.default_sale_tax_code_id:
            self.default_sale_tax_code_id = main
        if not self.default_purchase_tax_code_id:
            self.default_purchase_tax_code_id = main
        if not self.no_tax_code_id:
            self.no_tax_code_id = zero or main
        if not self.freight_tax_code_id:
            self.freight_tax_code_id = main

    # ---------------------------------------------------------- tax helpers
    def _odoo_tax_for_code(self, muid, use):
        if not muid:
            return self.env['account.tax']
        code = self.env['myob.tax.code'].sudo().search(
            [('backend_id', '=', self.id), ('myob_uid', '=', muid)], limit=1)
        return code.odoo_sale_tax_id if use == 'sale' else code.odoo_purchase_tax_id

    def _code_for_taxes(self, taxes, use):
        TaxCode = self.env['myob.tax.code'].sudo()
        taxes = taxes.filtered(lambda t: t.company_id == self.company_id) if taxes else taxes
        if taxes:
            field = 'odoo_sale_tax_id' if use == 'sale' else 'odoo_purchase_tax_id'
            code = TaxCode.search([('backend_id', '=', self.id), (field, '=', taxes[0].id)], limit=1)
            if code:
                return code
            code = self.default_sale_tax_code_id if use == 'sale' else self.default_purchase_tax_code_id
        else:
            code = self.no_tax_code_id
        if not code:
            raise UserError(_('No MYOB tax code is mapped. Import accounts & tax codes and set the '
                              'default tax codes on the connection "%s".', self.name))
        return code

    def _myob_account_for(self, odoo_account, kind):
        account = self.env['myob.account'].sudo()
        if odoo_account:
            account = account.search([('backend_id', '=', self.id), ('odoo_account_id', '=', odoo_account.id),
                                      ('is_header', '=', False)], limit=1)
        account = account or (self.default_income_account_id if kind == 'income'
                              else self.default_expense_account_id)
        if not account:
            raise UserError(_('Set the default MYOB %s account on the connection "%s".', kind, self.name))
        return account

    def _odoo_account_for_uid(self, muid):
        if not muid:
            return self.env['account.account']
        return self.env['myob.account'].sudo().search(
            [('backend_id', '=', self.id), ('myob_uid', '=', muid)], limit=1).odoo_account_id

    # ================================================================ contacts
    def _op_import_customer(self, client, run):
        self._import_contacts(client, run, 'customer')

    def _op_import_supplier(self, client, run):
        self._import_contacts(client, run, 'supplier')

    def _import_contacts(self, client, run, kind):
        mark = 'last_import_%s' % kind
        started = fields.Datetime.now()
        for data in client.get_all(ENDPOINTS[kind], self._since_filter(mark)):
            self._process(run, 'import_%s' % kind,
                          lambda holder, d=data: self._import_contact(d, kind), muid=data.get('UID'))
        self[mark] = started

    def _partner_vals_from_myob(self, data, kind):
        is_individual = bool(data.get('IsIndividual'))
        if is_individual:
            name = ' '.join(filter(None, [data.get('FirstName'), data.get('LastName')]))
        else:
            name = data.get('CompanyName')
        addresses = data.get('Addresses') or []
        addr = next((a for a in addresses if a.get('Location') == 1), addresses[0] if addresses else {})
        vals = {
            'name': name or data.get('DisplayID') or _('MYOB Contact'),
            'is_company': not is_individual,
            'active': data.get('IsActive', True),
        }
        display_id = data.get('DisplayID')
        if display_id and display_id != '*None':
            vals['ref'] = display_id
        street = (addr.get('Street') or '').replace('\r', '').split('\n')
        country = self.env['res.country']
        if addr.get('Country'):
            country = country.search(['|', ('name', '=ilike', addr['Country']),
                                      ('code', '=ilike', addr['Country'])], limit=1)
        state = self.env['res.country.state']
        if addr.get('State'):
            dom = ['|', ('code', '=ilike', addr['State']), ('name', '=ilike', addr['State'])]
            if country:
                dom = [('country_id', '=', country.id)] + dom
            state = state.search(dom, limit=1)
            if state and not country:
                country = state.country_id
        vals.update({
            'street': street[0] if street and street[0] else False,
            'street2': ' '.join(s for s in street[1:] if s) or False,
            'city': addr.get('City') or False,
            'zip': addr.get('PostCode') or False,
            'email': addr.get('Email') or False,
            'phone': addr.get('Phone1') or False,
            'website': addr.get('Website') or False,
            'country_id': country.id or False,
            'state_id': state.id or False,
        })
        if data.get('Notes'):
            vals['comment'] = data['Notes']
        return vals

    def _import_contact(self, data, kind):
        Partner = self.env['res.partner'].with_context(active_test=False)
        muid = data['UID']
        partner, mapping = self._find_record(kind, muid)
        if partner and mapping.row_version and mapping.row_version == data.get('RowVersion'):
            return 'skipped', partner, muid, _('Unchanged in MYOB.')
        if partner and mapping.last_sync and partner.write_date and partner.write_date > mapping.last_sync:
            myob_changed = _parse_myob_dt(data.get('LastModified'))
            if myob_changed and myob_changed < partner.write_date:
                return 'skipped', partner, muid, _('Odoo version is newer; it will be exported.')
        vals = self._partner_vals_from_myob(data, kind)
        rank_field = 'customer_rank' if kind == 'customer' else 'supplier_rank'
        action = 'updated'
        if not partner:
            company_dom = [('company_id', 'in', (False, self.company_id.id)), ('parent_id', '=', False)]
            if vals.get('email'):
                partner = Partner.search(company_dom + [('email', '=ilike', vals['email'])], limit=1)
            if not partner:
                partner = Partner.search(company_dom + [('name', '=ilike', vals['name'])], limit=1)
            if not partner:
                partner = Partner.create(dict(vals, **{rank_field: 1}))
                action = 'created'
        if action == 'updated':
            vals[rank_field] = max(partner[rank_field], 1)
            partner.write(vals)
        self._set_mapping(kind, partner, muid, row_version=data.get('RowVersion'),
                          number=vals.get('ref'), direction='import')
        return action, partner, muid

    def _op_export_customer(self, client, run):
        self._export_contacts(client, run, 'customer')

    def _op_export_supplier(self, client, run):
        self._export_contacts(client, run, 'supplier')

    def _records_to_export(self, records, myob_type, date_func=None):
        mappings = self.env['myob.mapping'].sudo().search([
            ('backend_id', '=', self.id), ('myob_type', '=', myob_type),
            ('res_model', '=', records._name), ('res_id', 'in', records.ids)])
        last = {m.res_id: m.last_sync for m in mappings}
        result = records.browse()
        for rec in records:
            changed = date_func(rec) if date_func else rec.write_date
            if rec.id not in last or (changed and last[rec.id] and changed > last[rec.id]):
                result |= rec
            if len(result) >= (self.batch_size or 200):
                break
        return result

    def _export_contacts(self, client, run, kind):
        rank_field = 'customer_rank' if kind == 'customer' else 'supplier_rank'
        partners = self.env['res.partner'].search([
            (rank_field, '>', 0), ('parent_id', '=', False),
            ('company_id', 'in', (False, self.company_id.id))], order='id')
        for partner in self._records_to_export(partners, kind):
            self._process(run, 'export_%s' % kind,
                          lambda holder, p=partner: self._export_contact(client, p, kind, holder),
                          record=partner)

    def _contact_payload(self, partner, kind):
        payload = {'IsActive': partner.active}
        if partner.is_company or not partner.name or ' ' not in partner.name.strip():
            payload.update({'IsIndividual': False, 'CompanyName': (partner.name or '')[:50]})
        else:
            first, last = partner.name.strip().rsplit(' ', 1)
            payload.update({'IsIndividual': True, 'FirstName': first[:20], 'LastName': last[:30]})
        if partner.ref:
            payload['DisplayID'] = partner.ref[:15]
        street = '\n'.join(filter(None, [partner.street, partner.street2]))
        payload['Addresses'] = [{
            'Location': 1,
            'Street': street[:255] or None,
            'City': (partner.city or '')[:255] or None,
            'State': (partner.state_id.code or '')[:255] or None,
            'PostCode': (partner.zip or '')[:11] or None,
            'Country': (partner.country_id.name or '')[:255] or None,
            'Phone1': (partner.phone or '')[:21] or None,
            'Email': (partner.email or '')[:255] or None,
            'Website': (partner.website or '')[:255] or None,
        }]
        if kind == 'customer':
            tax_code = self.default_sale_tax_code_id
            details = 'SellingDetails'
        else:
            tax_code = self.default_purchase_tax_code_id
            details = 'BuyingDetails'
        freight = self.freight_tax_code_id or tax_code
        if not tax_code:
            raise UserError(_('Set the default MYOB tax codes on the connection before exporting contacts.'))
        payload[details] = {'TaxCode': {'UID': tax_code.myob_uid}, 'FreightTaxCode': {'UID': freight.myob_uid}}
        return payload

    def _find_existing_contact(self, client, partner, kind, payload):
        if partner.ref:
            expr = 'DisplayID eq %s' % _odata_str(partner.ref[:15])
        elif payload.get('IsIndividual'):
            expr = 'LastName eq %s and FirstName eq %s' % (
                _odata_str(payload['LastName']), _odata_str(payload['FirstName']))
        else:
            expr = 'CompanyName eq %s' % _odata_str(payload['CompanyName'])
        found = next(iter(client.get_all(ENDPOINTS[kind], expr, page_size=1)), None)
        return found and found.get('UID')

    def _export_contact(self, client, partner, kind, holder=None):
        holder = holder if holder is not None else {}
        path = ENDPOINTS[kind]
        mapping = self._get_mapping(kind, partner)
        payload = self._contact_payload(partner, kind)
        holder['payload'] = payload
        muid = mapping.myob_uid if mapping else self._find_existing_contact(client, partner, kind, payload)
        if muid:
            existing = client.fetch(path, muid)
            merged = deep_merge(existing, payload)
            holder['payload'] = merged
            client.update(path, muid, merged)
            action = 'updated'
        else:
            muid = client.create(path, payload)
            action = 'created'
        fresh = client.fetch(path, muid)
        display_id = fresh.get('DisplayID')
        self._set_mapping(kind, partner, muid, row_version=fresh.get('RowVersion'),
                          number=display_id if display_id and display_id != '*None' else False,
                          direction='export')
        return action, partner, muid

    def _ensure_contact(self, client, partner, kind):
        partner = partner.commercial_partner_id
        mapping = self._get_mapping(kind, partner)
        if mapping:
            return mapping.myob_uid
        return self._export_contact(client, partner, kind)[2]

    # =================================================================== items
    def _op_import_item(self, client, run):
        started = fields.Datetime.now()
        for data in client.get_all(ENDPOINTS['item'], self._since_filter('last_import_item')):
            self._process(run, 'import_item', lambda holder, d=data: self._import_item(d), muid=data.get('UID'))
        self.last_import_item = started

    def _import_item(self, data):
        Product = self.env['product.product'].with_context(active_test=False)
        muid = data['UID']
        product, mapping = self._find_record('item', muid)
        if product and mapping.row_version and mapping.row_version == data.get('RowVersion'):
            return 'skipped', product, muid, _('Unchanged in MYOB.')
        selling = data.get('SellingDetails') or {}
        buying = data.get('BuyingDetails') or {}
        vals = {
            'name': data.get('Name') or data.get('Number'),
            'default_code': data.get('Number'),
            'description_sale': data.get('Description') or False,
            'sale_ok': bool(data.get('IsSold')),
            'purchase_ok': bool(data.get('IsBought')),
            'active': data.get('IsActive', True),
        }
        if selling.get('BaseSellingPrice') is not None:
            vals['list_price'] = selling['BaseSellingPrice']
        cost = buying.get('StandardCost') or buying.get('LastPurchasePrice') or data.get('AverageCost')
        if cost:
            vals['standard_price'] = cost
        sale_tax = self._odoo_tax_for_code(_uid(selling.get('TaxCode')), 'sale')
        purchase_tax = self._odoo_tax_for_code(_uid(buying.get('TaxCode')), 'purchase')
        if sale_tax:
            vals['taxes_id'] = [(6, 0, sale_tax.ids)]
        if purchase_tax:
            vals['supplier_taxes_id'] = [(6, 0, purchase_tax.ids)]
        income = self._odoo_account_for_uid(_uid(data.get('IncomeAccount')))
        expense = self._odoo_account_for_uid(_uid(data.get('ExpenseAccount')) or _uid(data.get('CostOfSalesAccount')))
        if income:
            vals['property_account_income_id'] = income.id
        if expense:
            vals['property_account_expense_id'] = expense.id
        action = 'updated'
        if not product:
            if data.get('Number'):
                product = Product.search([('default_code', '=', data['Number']),
                                          ('company_id', 'in', (False, self.company_id.id))], limit=1)
            if not product:
                create_vals = dict(vals, type='consu')
                if data.get('IsInventoried') and 'is_storable' in Product._fields:
                    create_vals['is_storable'] = True
                product = Product.create(create_vals)
                action = 'created'
        if action == 'updated':
            product.write(vals)
        self._set_mapping('item', product, muid, row_version=data.get('RowVersion'),
                          number=data.get('Number'), direction='import')
        return action, product, muid

    def _op_export_item(self, client, run):
        products = self.env['product.product'].search([
            ('company_id', 'in', (False, self.company_id.id)), ('type', '!=', 'combo'),
            '|', ('sale_ok', '=', True), ('purchase_ok', '=', True)], order='id')
        to_export = self._records_to_export(
            products, 'item', lambda p: max(filter(None, [p.write_date, p.product_tmpl_id.write_date])))
        for product in to_export:
            self._process(run, 'export_item',
                          lambda holder, p=product: self._export_item(client, p, holder), record=product)

    def _item_payload(self, product, existing=None):
        number = (product.default_code or 'ODOO-%s' % product.id)[:30]
        company = self.company_id
        payload = {
            'Number': number,
            'Name': (product.name or number)[:30],
            'Description': (product.description_sale or product.name or '')[:255],
            'UseDescription': True,
            'IsActive': product.active,
            'IsSold': product.sale_ok,
            'IsBought': product.purchase_ok,
        }
        if not existing:
            payload['IsInventoried'] = False
        if product.sale_ok:
            sale_code = self._code_for_taxes(product.taxes_id.filtered(lambda t: t.company_id == company), 'sale')
            payload['SellingDetails'] = {
                'BaseSellingPrice': product.list_price,
                'IsTaxInclusive': False,
                'TaxCode': {'UID': sale_code.myob_uid},
            }
            income = product.with_company(company).property_account_income_id or \
                product.categ_id.with_company(company).property_account_income_categ_id
            payload['IncomeAccount'] = {'UID': self._myob_account_for(income, 'income').myob_uid}
        if product.purchase_ok:
            buy_code = self._code_for_taxes(
                product.supplier_taxes_id.filtered(lambda t: t.company_id == company), 'purchase')
            payload['BuyingDetails'] = {
                'StandardCost': product.with_company(company).standard_price,
                'TaxCode': {'UID': buy_code.myob_uid},
            }
            if not (existing and existing.get('IsInventoried')):
                expense = product.with_company(company).property_account_expense_id or \
                    product.categ_id.with_company(company).property_account_expense_categ_id
                payload['ExpenseAccount'] = {'UID': self._myob_account_for(expense, 'expense').myob_uid}
        return payload

    def _export_item(self, client, product, holder=None):
        holder = holder if holder is not None else {}
        path = ENDPOINTS['item']
        mapping = self._get_mapping('item', product)
        muid = mapping.myob_uid if mapping else None
        if not muid:
            number = (product.default_code or 'ODOO-%s' % product.id)[:30]
            found = next(iter(client.get_all(path, 'Number eq %s' % _odata_str(number), page_size=1)), None)
            muid = found and found.get('UID')
        if muid:
            existing = client.fetch(path, muid)
            payload = deep_merge(existing, self._item_payload(product, existing))
            holder['payload'] = payload
            client.update(path, muid, payload)
            action = 'updated'
        else:
            payload = self._item_payload(product)
            holder['payload'] = payload
            muid = client.create(path, payload)
            action = 'created'
        fresh = client.fetch(path, muid)
        self._set_mapping('item', product, muid, row_version=fresh.get('RowVersion'),
                          number=fresh.get('Number'), direction='export')
        return action, product, muid

    def _ensure_item(self, client, product):
        mapping = self._get_mapping('item', product)
        if mapping:
            return mapping.myob_uid
        return self._export_item(client, product)[2]

    # ============================================================== documents
    @staticmethod
    def _compact_number(name):
        compact = re.sub(r'[^A-Za-z0-9-]', '', name or '')
        return compact[-13:] if compact else False

    def _op_export_invoice(self, client, run):
        self._export_moves(client, run, 'invoice')

    def _op_export_bill(self, client, run):
        self._export_moves(client, run, 'bill')

    def _export_moves(self, client, run, kind):
        types = ('out_invoice', 'out_refund') if kind == 'invoice' else ('in_invoice', 'in_refund')
        mapped = self.env['myob.mapping'].sudo().search([
            ('backend_id', '=', self.id), ('myob_type', '=', kind)]).mapped('res_id')
        domain = [('move_type', 'in', types), ('state', '=', 'posted'),
                  ('company_id', '=', self.company_id.id), ('id', 'not in', mapped)]
        if self.export_from_date:
            domain.append(('invoice_date', '>=', self.export_from_date))
        moves = self.env['account.move'].search(domain, order='invoice_date, id', limit=self.batch_size or 200)
        for move in moves:
            self._process(run, 'export_%s' % kind,
                          lambda holder, m=move: self._export_move(client, m, holder), record=move)

    def _move_kind(self, move):
        if move.move_type in ('out_invoice', 'out_refund'):
            return 'invoice'
        if move.move_type in ('in_invoice', 'in_refund'):
            return 'bill'
        raise UserError(_('Only customer invoices/credit notes and vendor bills/refunds can be sent to MYOB.'))

    def _move_payload(self, client, move, kind):
        if move.currency_id != self.company_id.currency_id:
            raise UserError(_('%s is in a foreign currency; only documents in %s can be exported.',
                              move.name, self.company_id.currency_id.name))
        is_sale = kind == 'invoice'
        partner_uid = self._ensure_contact(client, move.partner_id, 'customer' if is_sale else 'supplier')
        lines = move.invoice_line_ids.sorted('sequence')
        product_lines = lines.filtered(lambda l: l.display_type == 'product')
        if not product_lines:
            raise UserError(_('%s has no invoice lines.', move.name))
        use_items = self.invoice_layout == 'auto' and all(l.product_id for l in product_lines)
        layout = 'Item' if use_items else 'Service'
        sign = -1 if move.move_type in ('out_refund', 'in_refund') else 1
        tax_use = 'sale' if is_sale else 'purchase'
        myob_lines = []
        for line in lines:
            if line.display_type in ('line_section', 'line_subsection', 'line_note'):
                if line.name:
                    myob_lines.append({'Type': 'Header', 'Description': line.name[:255]})
                continue
            if line.display_type != 'product':
                continue
            tax_code = self._code_for_taxes(line.tax_ids, tax_use)
            values = {
                'Type': 'Transaction',
                'Description': (line.name or line.product_id.display_name or '/')[:1000],
                'Total': round(sign * line.price_subtotal, 2),
                'TaxCode': {'UID': tax_code.myob_uid},
            }
            if use_items:
                qty_key = 'ShipQuantity' if is_sale else 'BillQuantity'
                values.update({
                    qty_key: sign * line.quantity,
                    'UnitPrice': line.price_unit,
                    'DiscountPercent': line.discount or 0.0,
                    'Item': {'UID': self._ensure_item(client, line.product_id)},
                })
            else:
                account = self._myob_account_for(line.account_id, 'income' if is_sale else 'expense')
                values['Account'] = {'UID': account.myob_uid}
            myob_lines.append(values)
        payload = {
            'Date': '%sT00:00:00' % fields.Date.to_string(move.invoice_date or move.date),
            'IsTaxInclusive': False,
            'Lines': myob_lines,
            'JournalMemo': ('Odoo %s' % move.name)[:255],
        }
        comment = html2plaintext(move.narration or '').strip()
        if comment:
            payload['Comment'] = comment[:2000]
        if move.invoice_date_due and move.invoice_date:
            payload['Terms'] = {
                'PaymentIsDue': 'InAGivenNumberOfDays',
                'DiscountDate': 0,
                'BalanceDueDate': max((move.invoice_date_due - move.invoice_date).days, 0),
                'DiscountForEarlyPayment': 0,
                'MonthlyChargeForLatePayment': 0,
            }
        if is_sale:
            payload['Customer'] = {'UID': partner_uid}
            if self.send_invoice_number:
                payload['Number'] = self._compact_number(move.name)
            if move.ref:
                payload['CustomerPurchaseOrderNumber'] = move.ref[:20]
        else:
            payload['Supplier'] = {'UID': partner_uid}
            payload['SupplierInvoiceNumber'] = (move.ref or move.name)[:255]
        return payload, layout

    def _find_existing_move(self, client, kind, payload):
        if kind == 'invoice' and payload.get('Number'):
            expr = 'Number eq %s' % _odata_str(payload['Number'])
        elif kind == 'bill':
            expr = "SupplierInvoiceNumber eq %s and Supplier/UID eq guid'%s'" % (
                _odata_str(payload['SupplierInvoiceNumber']), payload['Supplier']['UID'])
        else:
            return None
        return next(iter(client.get_all(ENDPOINTS[kind], expr, page_size=1)), None)

    def _export_move(self, client, move, holder=None):
        holder = holder if holder is not None else {}
        kind = self._move_kind(move)
        if move.state != 'posted':
            raise UserError(_('%s must be posted before it is sent to MYOB.', move.name))
        mapping = self._get_mapping(kind, move)
        if mapping:
            return 'skipped', move, mapping.myob_uid, _('Already in MYOB.')
        payload, layout = self._move_payload(client, move, kind)
        holder['payload'] = payload
        existing = self._find_existing_move(client, kind, payload)
        if existing:
            existing_layout = existing.get('InvoiceType') or existing.get('BillType') or layout
            self._set_mapping(kind, move, existing['UID'], row_version=existing.get('RowVersion'),
                              number=existing.get('Number'), layout=existing_layout, direction='export')
            return 'skipped', move, existing['UID'], _('Matching document already exists in MYOB; linked.')
        path = '%s/%s' % (ENDPOINTS[kind], layout)
        muid = client.create(path, payload)
        fresh = client.fetch(path, muid)
        self._set_mapping(kind, move, muid, row_version=fresh.get('RowVersion'),
                          number=fresh.get('Number'), layout=layout, direction='export')
        return 'created', move, muid, _('%s layout, MYOB no. %s', layout, fresh.get('Number') or '-')

    def _ensure_move(self, client, move):
        kind = self._move_kind(move)
        mapping = self._get_mapping(kind, move)
        if mapping:
            return mapping.myob_uid
        return self._export_move(client, move)[2]

    # ---------------------------------------------------------- import docs
    def _op_import_invoice(self, client, run):
        self._import_moves(client, run, 'invoice')

    def _op_import_bill(self, client, run):
        self._import_moves(client, run, 'bill')

    def _import_moves(self, client, run, kind):
        mark = 'last_import_%s' % kind
        started = fields.Datetime.now()
        expr = self._since_filter(mark)
        for layout in ('Item', 'Service'):
            path = '%s/%s' % (ENDPOINTS[kind], layout)
            for data in client.get_all(path, expr):
                self._process(run, 'import_%s' % kind,
                              lambda holder, d=data, lay=layout: self._import_move(client, d, kind, lay),
                              muid=data.get('UID'))
        self[mark] = started

    def _get_or_import(self, client, myob_type, muid):
        record, _mapping = self._find_record(myob_type, muid)
        if record:
            return record
        data = client.fetch(ENDPOINTS[myob_type], muid)
        if myob_type == 'item':
            return self._import_item(data)[1]
        return self._import_contact(data, myob_type)[1]

    def _import_move(self, client, data, kind, layout):
        muid = data['UID']
        record, _mapping = self._find_record(kind, muid)
        if record:
            return 'skipped', record, muid, _('Already imported.')
        is_sale = kind == 'invoice'
        contact_type = 'customer' if is_sale else 'supplier'
        partner_uid = _uid(data.get('Customer' if is_sale else 'Supplier'))
        if not partner_uid:
            raise UserError(_('MYOB document %s has no contact.', data.get('Number')))
        partner = self._get_or_import(client, contact_type, partner_uid)
        total = data.get('TotalAmount') or 0.0
        refund = total < 0
        sign = -1 if refund else 1
        tax_use = 'sale' if is_sale else 'purchase'
        inclusive = bool(data.get('IsTaxInclusive'))
        line_cmds = []
        for line in data.get('Lines') or []:
            if line.get('Type') == 'Header':
                line_cmds.append((0, 0, {'display_type': 'line_section', 'name': line.get('Description') or '-'}))
                continue
            if line.get('Type') not in (None, 'Transaction'):
                continue
            tax = self._odoo_tax_for_code(_uid(line.get('TaxCode')), tax_use)
            vals = {'name': line.get('Description') or '/', 'tax_ids': [(6, 0, tax.ids)]}
            if layout == 'Item':
                qty = line.get('ShipQuantity' if is_sale else 'BillQuantity') or 1.0
                product = self._get_or_import(client, 'item', _uid(line.get('Item'))) if _uid(line.get('Item')) else None
                unit_price = line.get('UnitPrice')
                if unit_price is None:
                    unit_price = (line.get('Total') or 0.0) / qty if qty else 0.0
                vals.update({'quantity': sign * qty, 'price_unit': unit_price,
                             'discount': line.get('DiscountPercent') or 0.0})
                if product:
                    vals['product_id'] = product.id
            else:
                vals.update({'quantity': 1.0, 'price_unit': sign * (line.get('Total') or 0.0)})
                account = self._odoo_account_for_uid(_uid(line.get('Account')))
                if account:
                    vals['account_id'] = account.id
            if inclusive and tax and tax.amount_type == 'percent' and not tax.price_include:
                vals['price_unit'] = vals['price_unit'] / (1 + tax.amount / 100.0)
            line_cmds.append((0, 0, vals))
        if is_sale:
            move_type = 'out_refund' if refund else 'out_invoice'
            journal = self.sale_journal_id
        else:
            move_type = 'in_refund' if refund else 'in_invoice'
            journal = self.purchase_journal_id
        move_vals = {
            'move_type': move_type,
            'partner_id': partner.id,
            'invoice_date': (data.get('Date') or '')[:10] or fields.Date.today(),
            'ref': (data.get('Number') if is_sale else (data.get('SupplierInvoiceNumber') or data.get('Number'))) or False,
            'invoice_line_ids': line_cmds,
            'company_id': self.company_id.id,
        }
        if journal:
            move_vals['journal_id'] = journal.id
        if data.get('Comment'):
            move_vals['narration'] = data['Comment']
        due = ((data.get('Terms') or {}).get('DueDate') or '')[:10]
        if due:
            move_vals['invoice_date_due'] = due
        move = self.env['account.move'].with_company(self.company_id).with_context(
            default_move_type=move_type).create(move_vals)
        if self.auto_post_imported:
            move.action_post()
        self._set_mapping(kind, move, muid, row_version=data.get('RowVersion'),
                          number=data.get('Number'), layout=layout, direction='import')
        return 'created', move, muid

    # =============================================================== payments
    def _op_export_payment(self, client, run):
        mapped = self.env['myob.mapping'].sudo().search([
            ('backend_id', '=', self.id),
            ('myob_type', 'in', ('customer_payment', 'supplier_payment'))]).mapped('res_id')
        domain = [('state', 'in', ('in_process', 'paid')), ('company_id', '=', self.company_id.id),
                  ('partner_type', 'in', ('customer', 'supplier')), ('id', 'not in', mapped)]
        if self.export_from_date:
            domain.append(('date', '>=', self.export_from_date))
        payments = self.env['account.payment'].search(domain, order='date, id', limit=self.batch_size or 200)
        for payment in payments:
            self._process(run, 'export_payment',
                          lambda holder, p=payment: self._export_payment(client, p, holder), record=payment)

    def _payment_applications(self, payment):
        """Return ``{move: amount}`` of invoices/bills paid by ``payment``."""
        applications = defaultdict(float)
        if payment.move_id:
            lines = payment.move_id.line_ids.filtered(
                lambda l: l.account_id.account_type in ('asset_receivable', 'liability_payable'))
            for line in lines:
                for partial in line.matched_debit_ids:
                    applications[partial.debit_move_id.move_id] += partial.amount
                for partial in line.matched_credit_ids:
                    applications[partial.credit_move_id.move_id] += partial.amount
        else:
            remaining = payment.amount
            for invoice in payment.invoice_ids.sorted('invoice_date'):
                amount = min(remaining, invoice.amount_total)
                if amount > 0:
                    applications[invoice] += amount
                    remaining -= amount
        return {move: amount for move, amount in applications.items()
                if move.is_invoice(include_receipts=False) and amount > 0}

    def _export_payment(self, client, payment, holder=None):
        holder = holder if holder is not None else {}
        kind = 'customer_payment' if payment.partner_type == 'customer' else 'supplier_payment'
        mapping = self._get_mapping(kind, payment)
        if mapping:
            return 'skipped', payment, mapping.myob_uid, _('Already in MYOB.')
        applications = self._payment_applications(payment)
        if not applications:
            return 'skipped', payment, None, _('Not reconciled with an invoice or bill.')
        if not self.deposit_account_id:
            raise UserError(_('Set the MYOB bank account for payments on the connection.'))
        is_customer = kind == 'customer_payment'
        partner_uid = self._ensure_contact(client, payment.partner_id, 'customer' if is_customer else 'supplier')
        applied = []
        total = 0.0
        for move, amount in applications.items():
            move_uid = self._ensure_move(client, move)
            amount = round(amount, 2)
            total += amount
            if is_customer:
                applied.append({'UID': move_uid, 'AmountApplied': amount, 'Type': 'Invoice'})
            else:
                applied.append({'Purchase': {'UID': move_uid}, 'AmountApplied': amount, 'Type': 'Bill'})
        payload = {
            'Account': {'UID': self.deposit_account_id.myob_uid},
            'Date': '%sT00:00:00' % fields.Date.to_string(payment.date),
            'Memo': ('Odoo %s' % (payment.name or payment.memo or ''))[:255],
        }
        if is_customer:
            payload.update({'DepositTo': 'Account', 'Customer': {'UID': partner_uid},
                            'AmountReceived': round(total, 2), 'Invoices': applied})
        else:
            payload.update({'PayFrom': 'Account', 'Supplier': {'UID': partner_uid},
                            'AmountPaid': round(total, 2), 'Lines': applied})
        holder['payload'] = payload
        path = ENDPOINTS[kind]
        muid = client.create(path, payload)
        fresh = client.fetch(path, muid)
        self._set_mapping(kind, payment, muid, row_version=fresh.get('RowVersion'),
                          number=fresh.get('ReceiptNumber') or fresh.get('PaymentNumber'), direction='export')
        return 'created', payment, muid

    def _op_import_payment(self, client, run):
        started = fields.Datetime.now()
        expr = self._since_filter('last_import_payment')
        for kind in ('customer_payment', 'supplier_payment'):
            for data in client.get_all(ENDPOINTS[kind], expr):
                self._process(run, 'import_payment',
                              lambda holder, d=data, k=kind: self._import_payment(d, k), muid=data.get('UID'))
        self.last_import_payment = started

    def _import_payment(self, data, kind):
        muid = data['UID']
        record, _mapping = self._find_record(kind, muid)
        if record:
            return 'skipped', record, muid, _('Already imported.')
        if kind == 'customer_payment':
            apps = [(a.get('UID'), a.get('AmountApplied') or 0.0) for a in data.get('Invoices') or []]
            move_type = 'invoice'
        else:
            apps = [(_uid(a.get('Purchase')), a.get('AmountApplied') or 0.0) for a in data.get('Lines') or []]
            move_type = 'bill'
        payments = self.env['account.payment']
        for move_uid, amount in apps:
            move, _m = self._find_record(move_type, move_uid)
            if not move or move.state != 'posted' or move.payment_state in ('paid', 'in_payment', 'reversed'):
                continue
            wizard_vals = {
                'amount': min(amount, move.amount_residual),
                'payment_date': (data.get('Date') or '')[:10] or fields.Date.today(),
                'communication': data.get('Memo') or move.name,
            }
            if self.payment_journal_id:
                wizard_vals['journal_id'] = self.payment_journal_id.id
            wizard = self.env['account.payment.register'].with_company(self.company_id).with_context(
                active_model='account.move', active_ids=move.ids).create(wizard_vals)
            payments |= wizard._create_payments()
        if not payments:
            return 'skipped', None, muid, _('No matching open invoice/bill in Odoo.')
        self._set_mapping(kind, payments[0], muid, row_version=data.get('RowVersion'), direction='import')
        return 'created', payments[0], muid

    # ========================================================== record buttons
    def _export_record(self, record):
        """Send one Odoo record to MYOB immediately (button on forms)."""
        self.ensure_one()
        backend = self.sudo().with_company(self.company_id)
        log = self.env['myob.sync.log'].sudo().create({
            'name': _('Send %s to MYOB', record.display_name), 'backend_id': self.id, 'trigger': 'record'})
        run = SyncRun(backend, log)
        client = backend._get_client()
        if record._name == 'res.partner':
            ops = []
            if record.customer_rank or not record.supplier_rank:
                ops.append(('export_customer', lambda h: backend._export_contact(client, record, 'customer', h)))
            if record.supplier_rank:
                ops.append(('export_supplier', lambda h: backend._export_contact(client, record, 'supplier', h)))
        elif record._name == 'product.product':
            ops = [('export_item', lambda h: backend._export_item(client, record, h))]
        elif record._name == 'account.move':
            kind = backend._move_kind(record)
            ops = [('export_%s' % kind, lambda h: backend._export_move(client, record, h))]
        elif record._name == 'account.payment':
            ops = [('export_payment', lambda h: backend._export_payment(client, record, h))]
        else:
            raise UserError(_('This record type cannot be sent to MYOB.'))
        for operation, func in ops:
            backend._process(run, operation, func, record=record)
        log.write({
            'state': 'warning' if run.counts['errors'] else 'done',
            'date_end': fields.Datetime.now(),
            'created_count': run.counts['created'], 'updated_count': run.counts['updated'],
            'skipped_count': run.counts['skipped'], 'error_count': run.counts['errors'],
            'api_calls': client.calls,
        })
        return log
