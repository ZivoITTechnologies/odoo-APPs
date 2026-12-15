# -*- coding: utf-8 -*-
from odoo import fields, models


class DeelLegalEntity(models.Model):
    _name = 'deel.legal.entity'
    _description = 'Deel Legal Entity'
    _order = 'name'

    name = fields.Char(required=True)
    deel_id = fields.Char(string='Deel ID', required=True, index=True)
    backend_id = fields.Many2one('deel.backend', required=True, ondelete='cascade')
    company_id = fields.Many2one(related='backend_id.company_id', store=True)
    country_id = fields.Many2one('res.country')
    entity_type = fields.Char()
    registration_number = fields.Char()
    contract_ids = fields.One2many('deel.contract', 'legal_entity_id')
    contract_count = fields.Integer(compute='_compute_contract_count')

    _deel_uniq = models.Constraint('UNIQUE (backend_id, deel_id)', 'Legal entity already imported.')

    def _compute_contract_count(self):
        for rec in self:
            rec.contract_count = len(rec.contract_ids)
