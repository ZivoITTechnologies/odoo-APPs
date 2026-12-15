# -*- coding: utf-8 -*-
from odoo import fields, models


class AccountMove(models.Model):
    _inherit = 'account.move'

    deel_invoice_id = fields.Many2one('deel.invoice', string='Deel Invoice', copy=False, index='btree_not_null')

    def action_open_deel_invoice(self):
        self.ensure_one()
        return {'type': 'ir.actions.act_window', 'res_model': 'deel.invoice', 'view_mode': 'form',
                'res_id': self.deel_invoice_id.id}
