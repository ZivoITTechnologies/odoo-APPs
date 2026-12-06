# -*- coding: utf-8 -*-
# Part of Zivo IT Technologies. See LICENSE file for full copyright and licensing details.
from odoo import api, fields, models, _
from odoo.exceptions import ValidationError

from ..services.clarity_client import clarity_date, lookup_id, lookup_label

OBJECT_MODELS = {'project': 'project.project', 'task': 'project.task', 'resource': 'hr.employee'}
SUPPORTED_TYPES = ('char', 'text', 'html', 'integer', 'float', 'monetary', 'boolean', 'date', 'datetime',
                   'selection', 'many2one')


class ClarityFieldMap(models.Model):
    _name = 'clarity.field.map'
    _description = 'Clarity Custom Attribute Mapping'
    _order = 'object_type, sequence, id'

    instance_id = fields.Many2one('clarity.instance', required=True, ondelete='cascade')
    sequence = fields.Integer(default=10)
    active = fields.Boolean(default=True)
    object_type = fields.Selection([('project', 'Project'), ('task', 'Task'), ('resource', 'Resource')],
                                   required=True, default='project')
    model_name = fields.Char(compute='_compute_model_name')
    clarity_attribute = fields.Char('Clarity Attribute', required=True,
                                    help='REST attribute id as shown in Clarity Studio / the API '
                                         'describe page, e.g. z_cost_center or businessUnit')
    odoo_field_id = fields.Many2one('ir.model.fields', 'Odoo Field', required=True, ondelete='cascade',
                                    domain="[('model', '=', model_name), ('ttype', 'in', %s), "
                                           "('readonly', '=', False)]" % (list(SUPPORTED_TYPES),))
    direction = fields.Selection([('import', 'Clarity ➜ Odoo'), ('export', 'Odoo ➜ Clarity'),
                                  ('both', 'Both')], default='import', required=True)

    _attr_uniq = models.Constraint('UNIQUE (instance_id, object_type, clarity_attribute)',
                                   'Each Clarity attribute can only be mapped once per object.')

    @api.depends('object_type')
    def _compute_model_name(self):
        for rec in self:
            rec.model_name = OBJECT_MODELS.get(rec.object_type)

    @api.constrains('odoo_field_id', 'object_type')
    def _check_model(self):
        for rec in self:
            if rec.odoo_field_id.model != OBJECT_MODELS[rec.object_type]:
                raise ValidationError(_('Field %(f)s does not belong to %(m)s.',
                                        f=rec.odoo_field_id.name, m=OBJECT_MODELS[rec.object_type]))

    def _to_odoo(self, value):
        self.ensure_one()
        ttype = self.odoo_field_id.ttype
        if value in (None, ''):
            return False
        if ttype in ('char', 'text', 'html'):
            return str(lookup_label(value))
        if ttype in ('integer',):
            return int(float(lookup_id(value) or 0))
        if ttype in ('float', 'monetary'):
            return float(lookup_id(value) or 0.0)
        if ttype == 'boolean':
            return lookup_id(value) in (True, 'true', '1', 1, 'yes')
        if ttype == 'date':
            return clarity_date(value)
        if ttype == 'datetime':
            return str(value).replace('T', ' ')[:19]
        if ttype == 'selection':
            field = self.env[self.odoo_field_id.model]._fields[self.odoo_field_id.name]
            options = field._description_selection(self.env)
            key, label = str(lookup_id(value)), str(lookup_label(value)).lower()
            for opt_key, opt_label in options:
                if str(opt_key) == key or str(opt_label).lower() == label:
                    return opt_key
            return False
        if ttype == 'many2one':
            comodel = self.env[self.odoo_field_id.relation]
            found = comodel.search([(comodel._rec_name or 'name', '=ilike', str(lookup_label(value)))], limit=1)
            return found.id or False
        return value

    def _to_clarity(self, value):
        self.ensure_one()
        ttype = self.odoo_field_id.ttype
        if ttype == 'many2one':
            return value.display_name if value else None
        if ttype in ('date', 'datetime'):
            return fields.Datetime.to_string(value).replace(' ', 'T') if ttype == 'datetime' and value \
                else ('%sT00:00:00' % value if value else None)
        if value is False and ttype != 'boolean':
            return None
        return value
