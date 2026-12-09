# -*- coding: utf-8 -*-
from odoo import models


class AccountMove(models.Model):
    _name = 'account.move'
    _inherit = ['account.move', 'myob.exportable.mixin']
