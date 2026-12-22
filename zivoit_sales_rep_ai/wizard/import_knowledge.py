import base64
import json

from odoo import fields, models, _
from odoo.exceptions import UserError
from odoo.tools import file_open


class SalesRepImport(models.TransientModel):
    _name = 'sales.rep.import'
    _description = 'Load knowledge'

    source = fields.Selection([
        ('it_services', 'IT and ERP services'), ('accounting', 'Accounting firm'),
        ('marketing', 'Marketing agency'), ('file', 'My own file'),
    ], default='it_services', required=True, string='Start from')
    file = fields.Binary('Knowledge file (JSON)')
    file_name = fields.Char()

    def action_import(self):
        self.ensure_one()
        if self.source == 'file':
            if not self.file:
                raise UserError(_("Choose a file first."))
            raw = base64.b64decode(self.file)
        else:
            with file_open(f'zivoit_sales_rep_ai/data/packs/{self.source}.json', 'rb') as handle:
                raw = handle.read()
        try:
            data = json.loads(raw)
            assert isinstance(data, dict)
        except (ValueError, AssertionError) as error:
            raise UserError(_("This is not a valid knowledge file.")) from error
        created, skipped = self._load(data)
        return {'type': 'ir.actions.client', 'tag': 'display_notification', 'params': {
            'type': 'success', 'next': {'type': 'ir.actions.act_window_close'},
            'message': _("%(new)s records added, %(old)s already there.", new=created, old=skipped)}}

    def _load(self, data):
        """Add records that do not exist yet. Existing ones are never overwritten."""
        company = self.env.company
        created = skipped = 0
        specs = [
            ('services', 'sales.rep.service', ['name', 'summary', 'description', 'problem', 'keywords', 'price_note',
                                               'base_hours_min', 'base_hours_max']),
            ('faqs', 'sales.rep.faq', ['name', 'other_wordings', 'answer']),
            ('proofs', 'sales.rep.proof', ['name', 'industry', 'result', 'client_name']),
        ]
        question_fields = ['name', 'kind', 'choices', 'required', 'hours_low', 'hours_high']
        try:
            for key, model, names in specs:
                for item in data.get(key, []):
                    Model = self.env[model]
                    if Model.search_count([('name', '=', item['name']), ('company_id', 'in', [company.id, False])]):
                        skipped += 1
                        continue
                    vals = {name: item[name] for name in names if name in item}
                    vals['company_id'] = company.id
                    if key == 'services':
                        vals['question_ids'] = [(0, 0, dict({n: q[n] for n in question_fields if n in q}, sequence=i))
                                                for i, q in enumerate(item.get('questions', []))]
                    if key == 'faqs':
                        vals['approved'] = not item.get('needs_review')
                    if key == 'proofs':
                        # Past projects always start unapproved: a person must confirm each one.
                        vals.update(approved=False, can_name_client=False, service_ids=[(6, 0, self.env['sales.rep.service'].search([
                            ('name', 'in', item.get('services', [])), ('company_id', 'in', [company.id, False])]).ids)])
                    Model.create(vals)
                    created += 1
            agent = self.env['sales.rep.agent']._get_agent(company)
            for item in data.get('pronunciations', []) if agent else []:
                if item['word'] not in agent.pronunciation_ids.mapped('word'):
                    agent.pronunciation_ids.create({'agent_id': agent.id, 'word': item['word'],
                                                    'heard_as': item.get('heard_as'), 'say_as': item.get('say_as')})
                    created += 1
        except (KeyError, TypeError, AttributeError) as error:
            raise UserError(_("The file is missing something it needs: %s", error)) from error
        return created, skipped
