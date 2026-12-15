# -*- coding: utf-8 -*-
from odoo import fields, models


class ResPartner(models.Model):
    _inherit = 'res.partner'

    deel_worker_id = fields.Char(string='Deel Worker ID', copy=False, index=True)
