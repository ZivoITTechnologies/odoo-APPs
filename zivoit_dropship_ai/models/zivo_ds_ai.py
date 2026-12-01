# -*- coding: utf-8 -*-
"""AI layer for DropShip Control Tower.

Every feature works offline with deterministic rules. When an AI provider is set in
Settings, the LLM is used to read free text (supplier emails, return comments, copilot
questions) and its answer is validated against fixed choices. The LLM never runs actions
by itself: it can only pick from the intents and fields defined here.
"""
import json
import logging
import re

import requests

from odoo import api, fields, models

from .zivo_ds_shipment import TRACKING_PATTERNS

_logger = logging.getLogger(__name__)

CARRIER_WORDS = {
    'bluedart': ['blue dart', 'bluedart'], 'delhivery': ['delhivery'], 'dtdc': ['dtdc'],
    'ecom': ['ecom express'], 'xpressbees': ['xpressbees'], 'shiprocket': ['shiprocket'],
    'shree_maruti': ['shree maruti', 'maruti courier'], 'indiapost': ['india post', 'speed post'],
    'fedex': ['fedex'], 'dhl': ['dhl'], 'ups': ['ups '], 'usps': ['usps'],
}

RETURN_KEYWORDS = [
    ('damaged', 'carrier', ['damaged', 'broken', 'crushed', 'dent', 'cracked', 'torn box']),
    ('defective', 'supplier', ['defective', 'not working', 'stopped working', 'faulty', 'dead on arrival', "doesn't work", 'does not work']),
    ('wrong_item', 'supplier', ['wrong item', 'wrong product', 'different product', 'wrong size', 'wrong colour', 'wrong color']),
    ('not_as_described', 'supplier', ['not as described', 'different from', 'poor quality', 'looks different', 'fake']),
    ('missing', 'carrier', ['not received', 'never arrived', 'missing', 'lost', 'empty box']),
    ('late', 'carrier', ['too late', 'late delivery', 'delayed', 'took too long']),
    ('changed_mind', 'customer', ['changed my mind', 'no longer need', "don't need", 'do not need', 'ordered by mistake', 'not needed']),
]

COPILOT_INTENTS = {
    'late_orders': 'Dropship POs that breached or are at risk of breaching the SLA',
    'open_exceptions': 'Open exceptions in the control tower',
    'pending_ack': 'Dropship POs waiting for supplier acknowledgement',
    'invalid_tracking': 'Shipments with an invalid tracking number',
    'low_margin': 'Sales orders with a low landed margin',
    'supplier_ranking': 'Supplier scorecards ranked by score',
    'returns': 'Open dropship returns',
    'in_transit': 'Shipments in transit',
}


class ZivoDsAi(models.AbstractModel):
    _name = 'zivo.ds.ai'
    _description = 'DropShip AI Services'

    # ------------------------------------------------------------------
    # LLM transport
    # ------------------------------------------------------------------
    @api.model
    def _zivo_config(self):
        icp = self.env['ir.config_parameter'].sudo()
        return {
            'provider': icp.get_param('zivoit_dropship_ai.ai_provider', 'none') or 'none',
            'key': icp.get_param('zivoit_dropship_ai.ai_api_key') or '',
            'model': icp.get_param('zivoit_dropship_ai.ai_model') or '',
        }

    @api.model
    def _llm(self, prompt, system='You are an operations assistant for a dropshipping business. Reply with JSON only.'):
        cfg = self._zivo_config()
        if cfg['provider'] == 'none' or not cfg['key'] or self.env.context.get('zivo_ds_offline'):
            return False
        try:
            if cfg['provider'] == 'openai':
                resp = requests.post('https://api.openai.com/v1/chat/completions', timeout=25, headers={
                    'Authorization': 'Bearer %s' % cfg['key'], 'Content-Type': 'application/json'}, json={
                    'model': cfg['model'] or 'gpt-4o-mini', 'temperature': 0,
                    'messages': [{'role': 'system', 'content': system}, {'role': 'user', 'content': prompt}]})
                resp.raise_for_status()
                return resp.json()['choices'][0]['message']['content']
            if cfg['provider'] == 'anthropic':
                resp = requests.post('https://api.anthropic.com/v1/messages', timeout=25, headers={
                    'x-api-key': cfg['key'], 'anthropic-version': '2023-06-01', 'content-type': 'application/json'},
                    json={'model': cfg['model'] or 'claude-sonnet-4-5', 'max_tokens': 800, 'system': system,
                          'messages': [{'role': 'user', 'content': prompt}]})
                resp.raise_for_status()
                return ''.join(b.get('text', '') for b in resp.json().get('content', []))
            if cfg['provider'] == 'gemini':
                model = cfg['model'] or 'gemini-2.0-flash'
                resp = requests.post(
                    'https://generativelanguage.googleapis.com/v1beta/models/%s:generateContent' % model,
                    params={'key': cfg['key']}, timeout=25,
                    json={'contents': [{'parts': [{'text': system + '\n\n' + prompt}]}]})
                resp.raise_for_status()
                return resp.json()['candidates'][0]['content']['parts'][0]['text']
        except Exception as e:  # noqa: BLE001 - never break operations because of the AI provider
            _logger.warning('DropShip AI provider call failed: %s', e)
        return False

    @api.model
    def _llm_json(self, prompt):
        text = self._llm(prompt)
        if not text:
            return False
        match = re.search(r'\{.*\}', text, re.S)
        try:
            return json.loads(match.group(0)) if match else False
        except ValueError:
            return False

    # ------------------------------------------------------------------
    # Delay risk
    # ------------------------------------------------------------------
    @api.model
    def _delay_risk(self, po):
        now = fields.Datetime.now()
        partner = po.partner_id.commercial_partner_id
        score = 100.0 - (partner.zivo_ds_score or 70.0)  # weak suppliers start riskier
        reasons = ['supplier score %.0f' % (partner.zivo_ds_score or 70.0)]
        if po.zivo_ds_ack_state == 'pending' and po.zivo_ds_ack_deadline and now > po.zivo_ds_ack_deadline:
            score += 30
            reasons.append('acknowledgement overdue')
        if po.date_approve and po.zivo_ds_dispatch_deadline and po.zivo_ds_dispatch_deadline > po.date_approve:
            total = (po.zivo_ds_dispatch_deadline - po.date_approve).total_seconds()
            used = (now - po.date_approve).total_seconds() / total if total else 0
            if used > 0.75:
                score += 25
                reasons.append('%d%% of the dispatch window used' % min(100, used * 100))
        history = self.env['zivo.ds.exception'].search_count([
            ('supplier_id', '=', partner.id), ('exception_type', 'in', ('dispatch_late', 'ack_late', 'delivery_late')),
            ('create_date', '>=', now.replace(day=1))])
        if history:
            score += min(20, 5 * history)
            reasons.append('%s late events this month' % history)
        score = int(max(0, min(100, score)))
        label = 'high' if score >= 70 else 'medium' if score >= 40 else 'low'
        return {'score': score, 'label': label,
                'explanation': '%s: delay risk %s/100 (%s).' % (po.name, score, ', '.join(reasons))}

    # ------------------------------------------------------------------
    # Supplier email / document reader
    # ------------------------------------------------------------------
    @api.model
    def _parse_supplier_text(self, text):
        text = text or ''
        lower = text.lower()
        result = {'po_names': [], 'carrier': False, 'tracking_refs': [], 'acknowledged': False,
                  'dispatched': False, 'rejected': False, 'invoice_ref': False, 'eta': False, 'engine': 'rules'}
        po_names = self.env['purchase.order'].search([('zivo_ds_is_dropship', '=', True)]).mapped('name')
        result['po_names'] = [n for n in po_names if n and n.lower() in lower]
        for code, words in CARRIER_WORDS.items():
            if any(w in lower for w in words):
                result['carrier'] = code
                break
        tokens = set(re.findall(r'\b[A-Z0-9]{8,22}\b', text.upper()))
        tokens -= {n.upper() for n in result['po_names']}
        pattern = TRACKING_PATTERNS.get(result['carrier'] or 'other')
        refs = [t for t in tokens if re.match(pattern, t) and not re.match(r'^20\d{6}$', t)]
        context_refs = re.findall(r'(?:awb|tracking|track|consignment|docket|waybill)[^A-Za-z0-9]{0,15}([A-Z0-9]{8,22})',
                                  text, re.I)
        result['tracking_refs'] = sorted({r.upper() for r in context_refs} | set(refs))
        result['acknowledged'] = bool(re.search(r'\b(confirm(ed)?|accept(ed)?|acknowledg(e|ed)|noted)\b', lower))
        result['dispatched'] = bool(re.search(r'\b(dispatch(ed)?|shipped|handed over|picked up|in transit)\b', lower))
        result['rejected'] = bool(re.search(r'\b(cannot fulfil|can not fulfil|out of stock|reject(ed)?|unable to supply)\b', lower))
        inv = re.search(r'invoice\s*(?:no\.?|number|#)?\s*[:\-]?\s*([A-Z0-9/\-]{4,20})', text, re.I)
        result['invoice_ref'] = inv.group(1) if inv else False
        eta = re.search(r'(\d{4}-\d{2}-\d{2})', text)
        result['eta'] = eta.group(1) if eta else False
        llm = self._llm_json(
            'Extract from this supplier message a JSON object with keys: po_names (list), carrier (one of %s or null), '
            'tracking_refs (list), acknowledged (bool), dispatched (bool), rejected (bool), invoice_ref, eta (YYYY-MM-DD).\n'
            'Known PO numbers: %s\n\nMessage:\n%s' % (list(CARRIER_WORDS), po_names[-200:], text[:6000]))
        if llm:
            if llm.get('carrier') in CARRIER_WORDS:
                result['carrier'] = llm['carrier']
            result['po_names'] = sorted(set(result['po_names']) | {p for p in llm.get('po_names') or [] if p in po_names})
            result['tracking_refs'] = sorted(set(result['tracking_refs']) | {
                str(t).upper() for t in llm.get('tracking_refs') or [] if re.match(r'^[A-Z0-9\-]{6,30}$', str(t).upper())})
            for key in ('acknowledged', 'dispatched', 'rejected'):
                result[key] = bool(llm.get(key, result[key]))
            result['invoice_ref'] = llm.get('invoice_ref') or result['invoice_ref']
            result['eta'] = llm.get('eta') or result['eta']
            result['engine'] = 'llm'
        return result

    # ------------------------------------------------------------------
    # Return reason classifier
    # ------------------------------------------------------------------
    @api.model
    def _classify_return(self, text):
        lower = (text or '').lower()
        for code, fault, words in RETURN_KEYWORDS:
            if any(w in lower for w in words):
                return code, fault
        llm = self._llm_json(
            'Classify this customer return comment. Reply JSON {"reason": one of %s, "fault": one of '
            '["supplier","carrier","customer","unknown"]}.\n\nComment: %s'
            % ([r[0] for r in RETURN_KEYWORDS] + ['other'], (text or '')[:2000]))
        if llm and llm.get('reason') in [r[0] for r in RETURN_KEYWORDS] + ['other']:
            return llm['reason'], llm.get('fault') if llm.get('fault') in ('supplier', 'carrier', 'customer') else 'unknown'
        return 'other', 'unknown'

    # ------------------------------------------------------------------
    # Control tower copilot
    # ------------------------------------------------------------------
    @api.model
    def _copilot_intent(self, question):
        q = (question or '').lower()
        rules = [
            ('invalid_tracking', ['invalid tracking', 'wrong tracking', 'fake tracking', 'bad tracking']),
            ('pending_ack', ['acknowledg', 'not confirmed', 'awaiting confirmation', 'pending ack']),
            ('low_margin', ['margin', 'loss', 'unprofitable']),
            ('supplier_ranking', ['best supplier', 'worst supplier', 'scorecard', 'rank', 'top supplier', 'performance']),
            ('returns', ['return', 'rma', 'refund']),
            ('in_transit', ['in transit', 'on the way', 'shipped']),
            ('late_orders', ['late', 'delay', 'overdue', 'breach', 'at risk', 'stuck']),
            ('open_exceptions', ['exception', 'problem', 'issue', 'attention', 'todo', 'to do']),
        ]
        for intent, words in rules:
            if any(w in q for w in words):
                return intent, 'rules'
        llm = self._llm_json('Map this question to one intent. Reply JSON {"intent": one of %s}.\nIntents: %s\n'
                             'Question: %s' % (list(COPILOT_INTENTS), json.dumps(COPILOT_INTENTS), question))
        if llm and llm.get('intent') in COPILOT_INTENTS:
            return llm['intent'], 'llm'
        return 'open_exceptions', 'rules'

    @api.model
    def _copilot_answer(self, question):
        intent, engine = self._copilot_intent(question)
        supplier = False
        for partner in self.env['res.partner'].search([('zivo_ds_is_supplier', '=', True)]):
            names = {partner.name.lower()} | {w for w in partner.name.lower().split() if len(w) > 3}
            if any(n in (question or '').lower() for n in names):
                supplier = partner
                break
        model, domain, title = self._copilot_query(intent, supplier)
        records = self.env[model].search(domain, limit=80)
        lines = [r.display_name for r in records[:8]]
        answer = '%s%s: %s found.' % (COPILOT_INTENTS[intent], (' for %s' % supplier.name) if supplier else '', len(records))
        return {'intent': intent, 'engine': engine, 'answer': answer, 'samples': lines, 'model': model,
                'domain': domain, 'title': title, 'count': len(records)}

    @api.model
    def _copilot_query(self, intent, supplier=False):
        sup = [('partner_id', '=', supplier.id)] if supplier else []
        sup_exc = [('supplier_id', '=', supplier.id)] if supplier else []
        now = fields.Datetime.now()
        if intent == 'late_orders':
            return ('purchase.order', [('zivo_ds_is_dropship', '=', True), ('state', '=', 'purchase'),
                                       ('zivo_ds_dispatch_date', '=', False), '|',
                                       ('zivo_ds_dispatch_deadline', '<', now), ('zivo_ds_delay_risk_label', '=', 'high')] + sup,
                    'Late or at-risk dropship POs')
        if intent == 'pending_ack':
            return ('purchase.order', [('zivo_ds_is_dropship', '=', True), ('state', '=', 'purchase'),
                                       ('zivo_ds_ack_state', '=', 'pending')] + sup, 'Awaiting acknowledgement')
        if intent == 'invalid_tracking':
            return ('zivo.ds.shipment', [('is_valid', '=', False), ('tracking_ref', '!=', False)] + sup_exc,
                    'Invalid tracking numbers')
        if intent == 'in_transit':
            return ('zivo.ds.shipment', [('state', 'in', ('in_transit', 'out_for_delivery'))] + sup_exc, 'In transit')
        if intent == 'low_margin':
            floor = self.env.company.zivo_ds_min_margin_pct
            return ('sale.order', [('zivo_ds_has_dropship', '=', True), ('zivo_ds_landed_margin_pct', '<', floor)],
                    'Low-margin dropship orders')
        if intent == 'supplier_ranking':
            return ('zivo.ds.scorecard', [] + sup, 'Supplier scorecards')
        if intent == 'returns':
            return ('zivo.ds.rma', [('state', 'not in', ('closed', 'rejected'))] + sup_exc, 'Open returns')
        return ('zivo.ds.exception', [('state', 'in', ('new', 'in_progress'))] + sup_exc, 'Open exceptions')
