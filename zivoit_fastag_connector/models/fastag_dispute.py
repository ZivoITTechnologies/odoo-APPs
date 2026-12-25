from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError


class FastagDispute(models.Model):
    _name = 'zivoit.fastag.dispute'
    _description = 'Toll Dispute'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _order = 'deadline, id desc'

    name = fields.Char(string='Dispute', default=lambda self: _('New'), readonly=True, copy=False)
    transaction_id = fields.Many2one(
        'zivoit.fastag.transaction', string='Transaction', required=True, ondelete='restrict', index=True,
        domain="[('type', 'in', ('toll', 'parking'))]")
    account_id = fields.Many2one(related='transaction_id.account_id', store=True)
    company_id = fields.Many2one(related='transaction_id.company_id', store=True, index=True)
    currency_id = fields.Many2one(related='transaction_id.currency_id')
    vehicle_id = fields.Many2one(related='transaction_id.vehicle_id', store=True)
    plaza_id = fields.Many2one(related='transaction_id.plaza_id', store=True)
    transaction_date = fields.Datetime(related='transaction_id.date', string='Crossing')
    issuer_id = fields.Many2one(related='account_id.issuer_id')
    reason = fields.Selection([
        ('duplicate', 'Charged twice'),
        ('class', 'Wrong vehicle class'),
        ('overcharge', 'Wrong toll amount'),
        ('speed', 'Vehicle was not at this plaza'),
        ('other', 'Other'),
    ], compute='_compute_defaults', precompute=True, store=True, readonly=False, required=True, tracking=True)
    amount_claimed = fields.Monetary(
        compute='_compute_defaults', precompute=True, store=True, readonly=False, required=True, tracking=True)
    amount_refunded = fields.Monetary(related='refund_id.amount', string='Refund Received', store=True)
    refund_id = fields.Many2one(
        'zivoit.fastag.transaction', string='Refund', readonly=True, copy=False, ondelete='set null')
    description = fields.Text(compute='_compute_defaults', precompute=True, store=True, readonly=False)
    deadline = fields.Date(
        compute='_compute_deadline', store=True, readonly=False, tracking=True,
        help='Last day to send the dispute to the issuer.')
    date_raised = fields.Date(string='Sent On', readonly=True, copy=False)
    issuer_ticket = fields.Char(string='Issuer Ticket No.', copy=False, tracking=True)
    helpline_ticket = fields.Char(
        string='1033 Docket No.', copy=False, tracking=True,
        help='Complaint number given by the national highway helpline 1033.')
    state = fields.Selection([
        ('draft', 'Draft'),
        ('raised', 'Sent to Issuer'),
        ('refunded', 'Refunded'),
        ('rejected', 'Rejected'),
        ('cancelled', 'Cancelled'),
    ], default='draft', required=True, tracking=True, copy=False)
    is_urgent = fields.Boolean(compute='_compute_is_urgent')
    reminder_sent = fields.Boolean(copy=False)

    @api.depends('transaction_id')
    def _compute_defaults(self):
        for dispute in self:
            line = dispute.transaction_id
            codes = line.alert_ids.mapped('code')
            dispute.reason = next(
                (code for code in ('duplicate', 'class', 'overcharge', 'speed') if code in codes), 'other')
            dispute.amount_claimed = line.amount_at_risk or line.amount
            dispute.description = line.alert_note

    @api.depends('transaction_id')
    def _compute_deadline(self):
        for dispute in self:
            day = dispute.transaction_id.date_day
            dispute.deadline = day and fields.Date.add(
                day, days=dispute.transaction_id.company_id.fastag_dispute_days)

    @api.depends('deadline', 'state')
    def _compute_is_urgent(self):
        today = fields.Date.context_today(self)
        for dispute in self:
            limit = fields.Date.add(today, days=dispute.company_id.fastag_reminder_days or 0)
            dispute.is_urgent = bool(
                dispute.state == 'draft' and dispute.deadline and dispute.deadline <= limit)

    @api.constrains('amount_claimed', 'transaction_id')
    def _check_amount(self):
        for dispute in self:
            if dispute.amount_claimed <= 0 or dispute.currency_id.compare_amounts(
                    dispute.amount_claimed, dispute.transaction_id.amount) > 0:
                raise ValidationError(_('The claim must be between zero and the amount of the transaction.'))

    @api.constrains('transaction_id', 'state')
    def _check_single(self):
        for dispute in self:
            if dispute.state in ('draft', 'raised') and self.search_count([
                    ('transaction_id', '=', dispute.transaction_id.id), ('id', '!=', dispute.id),
                    ('state', 'in', ('draft', 'raised'))], limit=1):
                raise ValidationError(_('This transaction already has an open dispute.'))

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get('name', _('New')) == _('New'):
                vals['name'] = self.env['ir.sequence'].next_by_code('zivoit.fastag.dispute') or _('New')
        disputes = super().create(vals_list)
        disputes.transaction_id.review_state = 'disputed'
        return disputes

    @api.ondelete(at_uninstall=False)
    def _unlink_except_open(self):
        if any(dispute.state in ('raised', 'refunded') for dispute in self):
            raise UserError(_('Cancel the dispute before you delete it.'))

    def unlink(self):
        lines = self.transaction_id
        result = super().unlink()
        lines._release_review()
        return result

    def action_raise(self):
        for dispute in self:
            if dispute.state != 'draft':
                raise UserError(_('Only a draft dispute can be sent.'))
        self.write({'state': 'raised', 'date_raised': fields.Date.context_today(self)})
        self.activity_unlink(['mail.mail_activity_data_todo'])

    def action_send_letter(self):
        """Open the email composer with the dispute letter attached."""
        self.ensure_one()
        template = self.env.ref('zivoit_fastag_connector.mail_template_dispute')
        return {
            'type': 'ir.actions.act_window', 'name': _('Send Dispute'), 'res_model': 'mail.compose.message',
            'view_mode': 'form', 'target': 'new',
            'context': {
                'default_model': self._name, 'default_res_ids': self.ids,
                'default_template_id': template.id, 'default_composition_mode': 'comment',
                'default_email_layout_xmlid': 'mail.mail_notification_light', 'fastag_raise_dispute': True}}

    def action_print_letter(self):
        return self.env.ref('zivoit_fastag_connector.action_report_dispute').report_action(self)

    def action_reject(self):
        self._only_open()
        self.write({'state': 'rejected'})
        self.transaction_id._release_review('cleared')

    def action_cancel(self):
        self._only_open()
        self.write({'state': 'cancelled'})
        self.transaction_id._release_review()

    def _only_open(self):
        if any(dispute.state not in ('draft', 'raised') for dispute in self):
            raise UserError(_('This dispute is already closed.'))

    def _mark_refunded(self, refund):
        self.ensure_one()
        self.write({'state': 'refunded', 'refund_id': refund.id})
        self.transaction_id._release_review('cleared')
        self.message_post(body=_(
            'Refund %(reference)s of %(amount)s was received.',
            reference=refund.reference, amount=refund.currency_id.format(refund.amount)))

    def message_post(self, **kwargs):
        message = super().message_post(**kwargs)
        if self.env.context.get('fastag_raise_dispute') and self.state == 'draft' \
                and kwargs.get('message_type') == 'comment':
            self.with_context(fastag_raise_dispute=False).action_raise()
        return message

    @api.model
    def _cron_reminders(self):
        """Create an activity for drafts that are close to the deadline."""
        for dispute in self.search([('state', '=', 'draft'), ('reminder_sent', '=', False)]):
            if dispute.is_urgent:
                dispute.reminder_sent = True
                user = dispute.account_id.user_id or dispute.create_uid
                dispute.activity_schedule(
                    'mail.mail_activity_data_todo', user_id=user.id,
                    date_deadline=max(dispute.deadline, fields.Date.context_today(self)),
                    summary=_('Send this toll dispute before %s', dispute.deadline))


class FastagTransaction(models.Model):
    _inherit = 'zivoit.fastag.transaction'

    def _release_review(self, state='none'):
        """Give the crossing back to the review queue, or close it."""
        self.review_state = state
        self._run_checks()
