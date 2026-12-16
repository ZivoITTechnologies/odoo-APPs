# -*- coding: utf-8 -*-
from odoo import api, fields, models
from odoo.addons.crm.models import crm_stage


class ZivoitMetaRoutingRule(models.Model):
    _name = 'zivoit.meta.routing.rule'
    _description = 'Meta Lead Routing Rule'
    _order = 'sequence, id'

    name = fields.Char(required=True)
    sequence = fields.Integer(default=10)
    active = fields.Boolean(default=True)
    account_id = fields.Many2one('zivoit.meta.account', required=True, ondelete='cascade', index=True)
    company_id = fields.Many2one(related='account_id.company_id', store=True)

    # ---- conditions (all filled conditions must match)
    form_ids = fields.Many2many('zivoit.meta.form', 'zivoit_meta_rule_form_rel', string='Forms',
                                domain="[('account_id', '=', account_id)]")
    platform = fields.Selection([('any', 'Any'), ('fb', 'Facebook'), ('ig', 'Instagram')],
                                default='any', required=True)
    campaign_contains = fields.Char('Campaign Name Contains')
    answer_key = fields.Char('Question Key', help='Meta question key, e.g. "budget" or "city".')
    answer_operator = fields.Selection([
        ('equals', 'equals'), ('contains', 'contains'), ('not_equals', 'is not'), ('set', 'is answered'),
    ], default='equals')
    answer_value = fields.Char('Answer')

    # ---- actions
    team_id = fields.Many2one('crm.team', 'Sales Team')
    user_ids = fields.Many2many('res.users', 'zivoit_meta_rule_user_rel', string='Salespeople (round-robin)',
                                domain="[('share', '=', False)]")
    rr_pointer = fields.Integer('Round-robin Pointer', default=0, copy=False)
    tag_ids = fields.Many2many('crm.tag', 'zivoit_meta_rule_tag_rel', string='Add Tags')
    priority = fields.Selection(crm_stage.AVAILABLE_PRIORITIES, string='Priority')
    matched_count = fields.Integer(readonly=True, copy=False)

    def _matches(self, ctx):
        """ctx: dict(form=record, platform=str, campaign=str, answers=dict)."""
        self.ensure_one()
        if self.form_ids and ctx['form'] not in self.form_ids:
            return False
        if self.platform != 'any' and ctx.get('platform') != self.platform:
            return False
        if self.campaign_contains and self.campaign_contains.lower() not in (ctx.get('campaign') or '').lower():
            return False
        if self.answer_key:
            answers = {k.lower(): (v or '') for k, v in (ctx.get('answers') or {}).items()}
            value = answers.get(self.answer_key.lower().strip())
            expected = (self.answer_value or '').strip().lower()
            current = (value or '').strip().lower()
            op = self.answer_operator
            if op == 'set' and not current:
                return False
            if op == 'equals' and current != expected:
                return False
            if op == 'not_equals' and current == expected:
                return False
            if op == 'contains' and expected not in current:
                return False
        return True

    def _next_user(self):
        """Round-robin over active internal users, persistent across leads."""
        self.ensure_one()
        users = self.user_ids.filtered(lambda u: u.active)
        if not users:
            return self.env['res.users']
        # lock the row so two simultaneous webhooks do not pick the same user
        self.env.cr.execute('SELECT rr_pointer FROM zivoit_meta_routing_rule WHERE id = %s FOR UPDATE', (self.id,))
        pointer = (self.env.cr.fetchone() or [0])[0] or 0
        user = users[pointer % len(users)]
        self.sudo().write({'rr_pointer': pointer + 1, 'matched_count': self.matched_count + 1})
        return user

    @api.model
    def _route(self, account, ctx):
        """Return (rule, user) for the first matching rule."""
        for rule in account.rule_ids.filtered('active').sorted('sequence'):
            if rule._matches(ctx):
                user = rule._next_user()
                if not rule.user_ids:
                    rule.sudo().matched_count += 1
                return rule, user
        return self.browse(), self.env['res.users']
