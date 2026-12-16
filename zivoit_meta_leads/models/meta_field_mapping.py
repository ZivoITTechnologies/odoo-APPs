# -*- coding: utf-8 -*-
import re
from datetime import datetime

from odoo import api, fields, models

from .meta_form import STANDARD_KEYS

ALLOWED_TTYPES = ('char', 'text', 'html', 'integer', 'float', 'monetary', 'boolean',
                  'selection', 'many2one', 'date', 'datetime')
TRUE_VALUES = {'1', 'true', 'yes', 'y', 'oui', 'si', 'ja', 'on', 'checked'}


class ZivoitMetaFieldMapping(models.Model):
    _name = 'zivoit.meta.field.mapping'
    _description = 'Meta Form Field Mapping'
    _order = 'sequence, id'

    form_id = fields.Many2one('zivoit.meta.form', required=True, ondelete='cascade', index=True)
    sequence = fields.Integer(default=10)
    meta_key = fields.Char('Meta Question Key', required=True)
    meta_label = fields.Char('Question')
    question_type = fields.Char('Type')
    target = fields.Selection([
        ('field', 'CRM Field'),
        ('first_name', 'First Name (combined)'),
        ('last_name', 'Last Name (combined)'),
        ('note', 'Answers Table'),
        ('ignore', 'Ignore'),
    ], default='note', required=True)
    field_id = fields.Many2one(
        'ir.model.fields', 'Lead Field', ondelete='cascade',
        domain="[('model', '=', 'crm.lead'), ('store', '=', True), ('readonly', '=', False), "
               "('ttype', 'in', %s)]" % (list(ALLOWED_TTYPES),))
    field_type = fields.Selection(related='field_id.ttype')

    _form_key_unique = models.Constraint('UNIQUE(form_id, meta_key)', 'Each question can be mapped once per form.')

    @api.onchange('target')
    def _onchange_target(self):
        if self.target != 'field':
            self.field_id = False

    @api.model
    def _suggest_target(self, key, qtype=None, Fields=None):
        Fields = Fields or self.env['ir.model.fields'].sudo()
        norm = (key or '').lower()
        target, fname = STANDARD_KEYS.get(norm, (None, None))
        if not target and qtype:
            target, fname = STANDARD_KEYS.get((qtype or '').lower(), (None, None))
        if not target:
            # custom question: map to a same-named custom field if it exists (x_studio_*, x_*)
            slug = re.sub(r'[^a-z0-9]+', '_', norm).strip('_')
            for candidate in ('x_%s' % slug, 'x_studio_%s' % slug):
                field = Fields.search([('model', '=', 'crm.lead'), ('name', '=', candidate)], limit=1)
                if field:
                    return {'target': 'field', 'field_id': field.id}
            return {'target': 'note', 'field_id': False}
        if target == 'field':
            field = Fields.search([('model', '=', 'crm.lead'), ('name', '=', fname)], limit=1)
            return {'target': 'field', 'field_id': field.id} if field else {'target': 'note', 'field_id': False}
        return {'target': target, 'field_id': False}

    # ---------------------------------------------------------- conversion
    @api.model
    def _convert_value(self, field, raw, lead_vals=None):
        """Convert a Meta answer to a value suitable for ``field`` on crm.lead. Returns None if not convertible."""
        if raw in (None, ''):
            return None
        raw = str(raw).strip()
        ttype = field.ttype
        if ttype in ('char', 'text'):
            return raw
        if ttype == 'html':
            return '<p>%s</p>' % raw.replace('<', '&lt;').replace('>', '&gt;')
        if ttype == 'integer':
            digits = re.sub(r'[^0-9-]', '', raw)
            return int(digits) if digits not in ('', '-') else None
        if ttype in ('float', 'monetary'):
            cleaned = re.sub(r'[^0-9.,-]', '', raw).replace(',', '')
            try:
                return float(cleaned)
            except ValueError:
                return None
        if ttype == 'boolean':
            return raw.lower() in TRUE_VALUES
        if ttype == 'selection':
            selection = self.env['crm.lead']._fields[field.name]._description_selection(self.env)
            low = raw.lower().replace(' ', '_')
            for value, label in selection:
                if low in (str(value).lower(), str(label).lower().replace(' ', '_')):
                    return value
            return None
        if ttype in ('date', 'datetime'):
            for fmt in ('%Y-%m-%d', '%d/%m/%Y', '%m/%d/%Y', '%Y-%m-%dT%H:%M:%S%z', '%d-%m-%Y'):
                try:
                    dt = datetime.strptime(raw, fmt)
                    return dt.date() if ttype == 'date' else dt.replace(tzinfo=None)
                except ValueError:
                    continue
            return None
        if ttype == 'many2one':
            return self._find_many2one(field, raw, lead_vals or {})
        return None

    @api.model
    def _find_many2one(self, field, raw, lead_vals):
        comodel = self.env[field.relation].sudo()
        if field.relation == 'res.country':
            rec = comodel.search(['|', ('code', '=ilike', raw), ('name', '=ilike', raw)], limit=1)
            return rec.id or None
        if field.relation == 'res.country.state':
            domain = ['|', ('code', '=ilike', raw), ('name', '=ilike', raw)]
            if lead_vals.get('country_id'):
                domain = [('country_id', '=', lead_vals['country_id'])] + domain
            rec = comodel.search(domain, limit=1)
            if rec:
                lead_vals.setdefault('country_id', rec.country_id.id)
            return rec.id or None
        rec = comodel.search([(comodel._rec_name or 'name', '=ilike', raw)], limit=1)
        return rec.id or None
