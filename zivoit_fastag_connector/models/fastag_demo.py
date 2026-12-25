"""Sample fleet for databases with demo data. Toll rates and plaza coordinates are approximate."""
from datetime import datetime, time, timedelta
from random import Random

import pytz

from odoo import api, fields, models

# name, code, highway, latitude, longitude, {class: single journey rate}
PLAZAS = [
    ('Panthangi Toll Plaza', '101', 'NH 65', 17.2219, 78.9213, {'4': 80, '5': 130, '7': 265, '12': 420}),
    ('Korlapahad Toll Plaza', '102', 'NH 65', 17.1534, 79.5013, {'4': 125, '5': 200, '7': 410, '12': 650}),
    ('Chillakallu Toll Plaza', '103', 'NH 65', 16.8706, 80.1610, {'4': 105, '5': 170, '7': 355, '12': 555}),
    ('Raikal Toll Plaza', '104', 'NH 44', 16.9873, 78.1867, {'4': 95, '5': 155, '7': 320, '12': 505}),
    ('Shakapur Toll Plaza', '105', 'NH 44', 16.4540, 77.9380, {'4': 100, '5': 165, '7': 345, '12': 540}),
    ('Pullur Toll Plaza', '106', 'NH 44', 15.8890, 78.0130, {'4': 90, '5': 145, '7': 305, '12': 480}),
    ('Marur Toll Plaza', '107', 'NH 44', 14.4740, 77.6340, {'4': 85, '5': 140, '7': 290, '12': 455}),
    ('Indalwai Toll Plaza', '108', 'NH 44', 18.5560, 78.2250, {'4': 80, '5': 125, '7': 260, '12': 405}),
    ('Manoharabad Toll Plaza', '109', 'NH 44', 17.7350, 78.4520, {'4': 75, '5': 115, '7': 240, '12': 380}),
]
ROUTES = {
    'east': ('Hyderabad', 'Vijayawada', [0, 1, 2], [1.0, 2.6, 4.3]),
    'south': ('Hyderabad', 'Bengaluru', [3, 4, 5, 6], [1.2, 2.8, 4.4, 8.3]),
    'north': ('Hyderabad', 'Nizamabad', [8, 7], [1.0, 3.2]),
}
# plate, model, class, driver, usual routes
VEHICLES = [
    ('TS09UB4417', 'Prima 4028', '12', 'Ramesh Yadav', ['south']),
    ('TS08UE2091', 'Prima 4028', '12', 'Suresh Gowda', ['south', 'east']),
    ('TS07UG7730', 'LPT 1918', '7', 'Imran Shaik', ['east']),
    ('TS12UC1185', 'LPT 1918', '7', 'Naveen Kumar', ['east', 'north']),
    ('TS09UD6652', 'LPT 1918', '7', 'Prakash Naidu', ['south']),
    ('TS10UA3308', 'Ultra T7', '5', 'Kiran Reddy', ['north']),
    ('TS08UF5574', 'Ultra T7', '5', 'Mahesh Babu', ['east', 'north']),
]


class FastagAccount(models.Model):
    _inherit = 'zivoit.fastag.account'

    @api.model
    def _load_demo_data(self):
        """Create a sample fleet, then import crossings through the normal pipeline."""
        random = Random(65)
        company = self.env.company
        today = fields.Date.context_today(self)
        state = self.env.ref('fleet.fleet_vehicle_state_registered', raise_if_not_found=False)
        brand = self.env['fleet.vehicle.model.brand'].create({'name': 'Tata Motors'})
        truck_models = {}
        for name in dict.fromkeys(vehicle[1] for vehicle in VEHICLES):
            truck_models[name] = self.env['fleet.vehicle.model'].create({'name': name, 'brand_id': brand.id})

        for name, code, highway, latitude, longitude, rates in PLAZAS:
            self.env['zivoit.fastag.plaza'].create({
                'name': name, 'code': code, 'highway': highway, 'latitude': latitude, 'longitude': longitude,
                'rate_ids': [(0, 0, {'vehicle_class': vehicle_class, 'amount': rate,
                                     'valid_from': fields.Date.subtract(today, days=400)})
                             for vehicle_class, rate in rates.items()]})

        issuer = self.env['res.partner'].create({
            'name': 'Sample Issuer Bank', 'is_company': True, 'email': 'fastag.support@example.com'})
        account = self.create({
            'name': 'Main Fleet Wallet', 'issuer_id': issuer.id, 'provider': 'file', 'min_balance': 15000,
            'user_id': self.env.ref('base.user_admin').id, 'company_id': company.id})
        vehicles = {}
        for index, (plate, model, vehicle_class, driver, _routes) in enumerate(VEHICLES, start=1):
            partner = self.env['res.partner'].create({'name': driver, 'company_id': False})
            vehicles[plate] = self.env['fleet.vehicle'].create({
                'model_id': truck_models[model].id, 'license_plate': plate, 'driver_id': partner.id,
                'company_id': company.id, 'state_id': state.id if state else False,
                'fastag_tag_ids': [(0, 0, {
                    'name': f'34161FA8203286140{index:07d}', 'account_id': account.id,
                    'vehicle_class': vehicle_class, 'issue_date': fields.Date.subtract(today, days=300)})]})

        rows, trips, counter = [], [], [0]
        zone = pytz.timezone(account.tz)
        now = datetime.now(zone)

        def add(moment, plate, plaza, value, kind='Toll debit', charged=None):
            counter[0] += 1
            rows.append({
                'reference': f'FT{moment:%y%m%d}{counter[0]:06d}', 'date': moment, 'vehicle_number': plate,
                'plaza_name': plaza and PLAZAS[plaza[0]][0], 'plaza_code': plaza and PLAZAS[plaza[0]][1],
                'amount': value, 'type': kind, 'vehicle_class': charged, 'lane': f'L{random.randint(3, 9):02d}'})

        for plate, _model, vehicle_class, _driver, routes in VEHICLES:
            day = fields.Date.subtract(today, days=75 - random.randint(0, 2))
            step = 0
            while day <= today:
                route = ROUTES[routes[step % len(routes)]]
                start = zone.localize(datetime.combine(day, time(random.randint(4, 9), random.randint(0, 59))))
                duration = route[3][-1] + random.uniform(1.5, 3)
                for leg in (0, 1):
                    leg_start = start + timedelta(hours=leg * (duration + random.uniform(5, 9)))
                    stops = list(zip(route[2], route[3]))
                    if leg:
                        stops = [(plaza, route[3][-1] + 1.0 - hours) for plaza, hours in reversed(stops)]
                    for plaza, hours in stops:
                        moment = leg_start + timedelta(hours=hours, minutes=random.randint(-6, 6))
                        if moment < now:
                            add(moment, plate, [plaza], PLAZAS[plaza][5][vehicle_class], charged=f'VC{vehicle_class}')
                    ends = (route[0], route[1]) if not leg else (route[1], route[0])
                    trips.append((plate, leg_start, leg_start + timedelta(hours=duration), ends))
                step += 1
                day = fields.Date.add(day, days=random.randint(2, 4))

        # A few mistakes that fleets see in real statements.
        tolls = sorted(rows, key=lambda row: row['date'])
        recent = [row for row in tolls if row['date'] > now - timedelta(days=16)]
        for row in (recent[4], recent[23], recent[40]):
            add(row['date'] + timedelta(minutes=random.randint(1, 5)), row['vehicle_number'],
                [int(row['plaza_code']) - 101], row['amount'], charged=row['vehicle_class'])
        seven = [row for row in recent if row['vehicle_class'] == 'VC7']
        for row in (seven[2], seven[11]):
            row['vehicle_class'] = 'VC12'
            row['amount'] = PLAZAS[int(row['plaza_code']) - 101][5]['12']
        old = [row for row in tolls if now - timedelta(days=40) < row['date'] < now - timedelta(days=30)][6]
        add(old['date'] + timedelta(minutes=3), old['vehicle_number'], [int(old['plaza_code']) - 101],
            old['amount'], charged=old['vehicle_class'])
        disputed = rows[-1]['reference']
        refund_date = now - timedelta(days=12, hours=2)
        far = recent[30]
        add(far['date'] + timedelta(minutes=35), far['vehicle_number'],
            [7 if int(far['plaza_code']) < 108 else 6], PLAZAS[7][5]['4'])
        # Recharges, with a closing balance on the first one so that the wallet can be followed.
        for days, value in ((74, 40000), (56, 100000), (37, 100000), (18, 105000)):
            moment = zone.localize(datetime.combine(fields.Date.subtract(today, days=days), time(10, 15)))
            add(moment, '', None, value, 'Wallet recharge')
            if days == 74:
                rows[-1]['closing_balance'] = 62000
        rows.sort(key=lambda row: row['date'])
        account._ingest(rows, 'file')

        Trip = self.env['zivoit.fastag.trip'].with_context(tracking_disable=True)
        customers = self.env['res.partner'].create([
            {'name': name, 'is_company': True} for name in
            ('Deccan Agro Foods', 'Krishna Valley Steels', 'Sagar Home Appliances')])
        naive = lambda moment: moment.astimezone(pytz.utc).replace(tzinfo=None)  # noqa: E731
        for index, (plate, start, end, ends) in enumerate(sorted(trips, key=lambda trip: trip[1])):
            if start < now - timedelta(days=30) or start > now:
                continue
            finished = end < now
            rates = [plaza[5].get(vehicles[plate].fastag_tag_ids.vehicle_class, 0) for plaza in PLAZAS]
            names = {ends[0], ends[1]} - {'Hyderabad'}
            stops = next(route[2] for route in ROUTES.values() if route[1] in names)
            Trip.create({
                'vehicle_id': vehicles[plate].id, 'origin': ends[0], 'destination': ends[1],
                'date_start': naive(start), 'date_end': naive(end) if finished else False,
                'state': 'done' if finished else 'running', 'partner_id': customers[index % 3].id,
                'reference': f'LR-{26000 + index}', 'toll_budget': sum(rates[stop] for stop in stops),
                'rebill': index % 3 != 2, 'markup': 5 if index % 3 == 1 else 0, 'company_id': company.id})

        # One dispute that was won: the refund closes it.
        Transaction = self.env['zivoit.fastag.transaction']
        line = Transaction.search([('account_id', '=', account.id), ('reference', '=', disputed)])
        dispute = self.env['zivoit.fastag.dispute'].create({
            'transaction_id': line.id, 'issuer_ticket': 'SR-4471902', 'helpline_ticket': '1033-882016'})
        dispute.action_raise()
        dispute.date_raised = line.date_day + timedelta(days=2)
        account._ingest([{
            'reference': f'FT{refund_date:%y%m%d}RF0001', 'date': refund_date,
            'vehicle_number': line.vehicle_number, 'amount': line.amount, 'type': 'Refund of duplicate toll'}], 'file')
        waiting = Transaction.search([
            ('account_id', '=', account.id), ('review_state', '=', 'to_review'),
            ('duplicate_of_id', '!=', False)], order='date', limit=1)
        waiting.action_dispute()
