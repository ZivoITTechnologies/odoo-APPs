# -*- coding: utf-8 -*-
from markupsafe import Markup, escape

from odoo import fields, models


class ZivoDsCopilot(models.TransientModel):
    _name = 'zivo.ds.copilot'
    _description = 'DropShip Control Tower Copilot'

    question = fields.Char('Ask the Control Tower', required=True,
                           default='Which dropship orders are late or at risk?')
    answer_html = fields.Html('Answer', readonly=True, sanitize=True)
    result_model = fields.Char(readonly=True)
    result_domain = fields.Char(readonly=True)
    result_title = fields.Char(readonly=True)
    result_count = fields.Integer(readonly=True)
    engine = fields.Selection([('rules', 'Offline rules'), ('llm', 'AI provider')], readonly=True)

    def action_ask(self):
        self.ensure_one()
        res = self.env['zivo.ds.ai']._copilot_answer(self.question)
        items = Markup('').join(Markup('<li>%s</li>') % escape(s) for s in res['samples'])
        more = Markup('<p class="text-muted">…and %s more.</p>') % (res['count'] - len(res['samples'])) \
            if res['count'] > len(res['samples']) else Markup('')
        self.write({
            'answer_html': Markup('<p><strong>%s</strong></p><ul>%s</ul>%s') % (res['answer'], items, more),
            'result_model': res['model'], 'result_domain': repr(res['domain']), 'result_title': res['title'],
            'result_count': res['count'], 'engine': res['engine'],
        })
        return {'type': 'ir.actions.act_window', 'name': self.env._('Control Tower Copilot'), 'res_model': self._name, 'res_id': self.id,
                'view_mode': 'form', 'target': 'new'}

    def action_open_results(self):
        self.ensure_one()
        from ast import literal_eval
        domain = literal_eval(self.result_domain or '[]')
        return {'type': 'ir.actions.act_window', 'name': self.result_title, 'res_model': self.result_model,
                'domain': domain, 'view_mode': 'list,form', 'target': 'current'}
