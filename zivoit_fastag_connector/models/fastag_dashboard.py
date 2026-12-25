from odoo import api, fields, models


class FastagTransaction(models.Model):
    _inherit = 'zivoit.fastag.transaction'

    @api.model
    def get_dashboard_data(self, days=30):
        """Figures of the dashboard for the companies selected by the user."""
        days = days if days in (30, 90, 365) else 30
        companies = self.env.companies
        currency = self.env.company.currency_id
        companies = companies.filtered(lambda company: company.currency_id == currency)
        today = fields.Date.context_today(self)
        start = fields.Date.subtract(today, days=days - 1)
        before = fields.Date.subtract(start, days=days)
        base = [('company_id', 'in', companies.ids)]
        period = [*base, ('date_day', '>=', start), ('date_day', '<=', today)]
        cost = [*period, ('type', '!=', 'recharge')]
        tolls = [*period, ('type', '=', 'toll')]

        def total(domain, field):
            return self._read_group(domain, [], [f'{field}:sum'])[0][0] or 0.0

        spend = total(cost, 'expense_amount')
        previous = total([
            *base, ('type', '!=', 'recharge'), ('date_day', '>=', before), ('date_day', '<', start)],
            'expense_amount')
        crossings = self.search_count(tolls)
        review = [*base, ('review_state', '=', 'to_review')]
        step = {30: 'day', 90: 'week', 365: 'month'}[days]
        series = self._read_group(cost, [f'date_day:{step}'], ['expense_amount:sum'])
        amounts = {bucket: amount for bucket, amount in series if bucket}
        buckets, cursor = [], start
        if step == 'day':
            buckets = [fields.Date.add(start, days=index) for index in range(days)]
        elif step == 'week':
            buckets = sorted(amounts)
        else:
            cursor = start.replace(day=1)
            while cursor <= today:
                buckets.append(cursor)
                cursor = fields.Date.add(cursor, months=1)
        pattern = '%b %Y' if step == 'month' else '%d %b'
        vehicles = self._read_group(
            [*cost, ('vehicle_id', '!=', False)], ['vehicle_id'], ['expense_amount:sum'],
            order='expense_amount:sum desc', limit=8)
        plazas = self._read_group(
            [*tolls, ('plaza_id', '!=', False)], ['plaza_id'], ['__count', 'amount:sum'],
            order='amount:sum desc', limit=6)
        alerts = self._read_group(
            [*review, ('alert_ids', '!=', False)], ['alert_ids'], ['__count', 'amount_at_risk:sum'],
            order='__count desc')
        accounts = self.env['zivoit.fastag.account'].search(base)
        refunds = [*period, ('type', '=', 'refund')]
        return {
            'currency_id': currency.id,
            'days': days,
            'date_from': fields.Date.to_string(start),
            'date_to': fields.Date.to_string(today),
            'spend': spend,
            'change': round((spend - previous) / previous * 100, 1) if previous > 0 else None,
            'crossings': crossings,
            'average': total(tolls, 'amount') / crossings if crossings else 0.0,
            'wallet': sum(accounts.mapped('wallet_total')),
            'low_wallets': sum(
                account.low_tag_count if account.balance_mode == 'tag' else int(account.is_low)
                for account in accounts),
            'to_review': self.search_count(review),
            'at_risk': total(review, 'amount_at_risk'),
            'refunds': total(refunds, 'amount'),
            'refund_count': self.search_count(refunds),
            'trend': {
                'labels': [bucket.strftime(pattern) for bucket in buckets],
                'values': [round(amounts.get(bucket, 0.0), 2) for bucket in buckets]},
            'vehicles': [
                {'id': vehicle.id, 'name': vehicle.license_plate or vehicle.name, 'amount': round(amount, 2)}
                for vehicle, amount in vehicles],
            'plazas': [
                {'id': plaza.id, 'name': plaza.name, 'count': count, 'amount': amount}
                for plaza, count, amount in plazas],
            'alerts': [
                {'id': alert.id, 'code': alert.code, 'name': alert.name, 'count': count, 'amount': amount}
                for alert, count, amount in alerts],
            'accounts': [{
                'id': account.id, 'name': account.name, 'balance': account.wallet_total,
                'days_left': round(account.days_left, 1) if account.daily_spend else None,
                'recharge': account.suggested_recharge, 'low': account.is_low, 'state': account.state,
                'provider': account.provider,
            } for account in accounts],
        }
