from odoo import api, fields, models


class FastagWallet(models.AbstractModel):
    """Balance that starts from the last confirmed amount and follows the transactions after it.

    The confirmed amount comes from the issuer (closing balance or API) or from a person.
    Tolls and recharges can arrive late and in any order: the balance stays correct.
    """
    _name = 'zivoit.fastag.wallet'
    _description = 'FASTag Wallet Balance'

    confirmed_balance = fields.Float(copy=False, readonly=True)
    confirmed_date = fields.Datetime(copy=False, readonly=True)

    @api.model_create_multi
    def create(self, vals_list):
        now = fields.Datetime.now()
        for vals in vals_list:
            if vals.get('balance') and not vals.get('balance_date'):
                vals.update(balance_date=now, confirmed_date=now, confirmed_balance=vals['balance'])
        return super().create(vals_list)

    def write(self, vals):
        if 'balance' in vals and 'balance_date' not in vals:
            now = fields.Datetime.now()
            vals = {**vals, 'balance_date': now, 'confirmed_date': now, 'confirmed_balance': vals['balance']}
        return super().write(vals)

    def _follow_transactions(self):
        link = 'tag_id' if self._name == 'zivoit.fastag.tag' else 'account_id'
        Transaction = self.env['zivoit.fastag.transaction'].sudo()
        for wallet in self.sudo():
            mine = [(link, '=', wallet.id)]
            start, day = wallet.confirmed_balance, wallet.confirmed_date
            closing = Transaction.search(
                [*mine, ('has_closing_balance', '=', True)], order='date desc, id desc', limit=1)
            if closing and (not day or closing.date >= day):
                start, day = closing.closing_balance, closing.date
            if not day:
                continue
            total, last = Transaction._read_group(
                [*mine, ('date', '>', day)], [], ['wallet_amount:sum', 'date:max'])[0]
            values = {
                'balance': start + (total or 0.0), 'balance_date': last or day,
                'confirmed_balance': start, 'confirmed_date': day}
            if any(wallet[name] != value for name, value in values.items()):
                wallet.write(values)
