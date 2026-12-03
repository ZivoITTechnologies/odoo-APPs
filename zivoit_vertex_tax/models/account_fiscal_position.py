# -*- coding: utf-8 -*-
from odoo import fields, models


class AccountFiscalPosition(models.Model):
    _inherit = 'account.fiscal.position'

    is_vertex = fields.Boolean(
        'Use Vertex Tax',
        help="Sales documents using this fiscal position get their taxes "
             "calculated by Vertex O Series.")
