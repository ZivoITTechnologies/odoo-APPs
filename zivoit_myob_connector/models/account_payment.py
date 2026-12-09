# -*- coding: utf-8 -*-
from odoo import models


class AccountPayment(models.Model):
    _name = 'account.payment'
    _inherit = ['account.payment', 'myob.exportable.mixin']
