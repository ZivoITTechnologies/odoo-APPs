import hashlib
import hmac
import json
import logging
from datetime import timedelta

from odoo import SUPERUSER_ID, fields, http, _
from odoo.http import request

_logger = logging.getLogger(__name__)


class SalesRepController(http.Controller):

    # ------------------------------------------------------------------
    # Website chat
    # ------------------------------------------------------------------
    def _visitor_key(self):
        secret = request.env['ir.config_parameter'].sudo().get_param('database.secret') or ''
        return hmac.new(secret.encode(), (request.httprequest.remote_addr or '').encode(), hashlib.sha256).hexdigest()[:32]

    def _models(self, name):
        return request.env[name].with_user(SUPERUSER_ID)

    @http.route('/sales_rep/chat/start', type='jsonrpc', auth='public', methods=['POST'], website=True)
    def chat_start(self):
        company = request.website.company_id
        agent = self._models('sales.rep.agent')._get_agent(company)
        if not agent or not agent.widget_enabled:
            return {'error': _("The assistant is not available right now.")}
        key = self._visitor_key()
        Conversation = self._models('sales.rep.conversation').with_company(company)
        hour_ago = fields.Datetime.now() - timedelta(hours=1)
        if Conversation.search_count([('visitor_key', '=', key), ('create_date', '>=', hour_ago)]) >= 20:
            return {'error': _("Too many chats were started. Please try again later.")}
        country = request.env['res.country'].sudo().search([('code', '=', request.geoip.country_code)], limit=1) if request.geoip.country_code else False
        conversation = Conversation.create({
            'agent_id': agent.id, 'company_id': company.id, 'visitor_key': key,
            'data': {'country_id': country.id} if country else {}})
        return dict(conversation._start(), token=conversation.token, name=agent.name, language=agent.language)

    @http.route('/sales_rep/chat/message', type='jsonrpc', auth='public', methods=['POST'], website=True)
    def chat_message(self, token, text, spoken=False):
        conversation = self._models('sales.rep.conversation').search(
            [('token', '=', str(token)), ('channel', '=', 'web')], limit=1) if token else None
        if not conversation or not conversation.agent_id.widget_enabled:
            return {'error': _("This chat has ended. Please reload the page.")}
        if len(conversation.message_ids) >= 120:
            return {'error': _("This chat is very long. A colleague can help you from here: please use our contact page.")}
        return conversation.with_company(conversation.company_id)._receive(str(text), bool(spoken))

    # ------------------------------------------------------------------
    # Stop emails. The link only shows a button: mail scanners open links.
    # ------------------------------------------------------------------
    @http.route('/sales_rep/stop/<string:token>', type='http', auth='public', methods=['GET', 'POST'], website=True, csrf=False, sitemap=False)
    def stop(self, token, **kwargs):
        outreach = self._models('sales.rep.outreach').search([('token', '=', token)], limit=1)
        if not outreach:
            return request.not_found()
        done = request.httprequest.method == 'POST'
        if done and self._models('sales.rep.permission')._lookup(
                outreach.company_id, 'email', outreach.lead_id.email_from, outreach.lead_id.phone).status != 'denied':
            outreach.lead_id._sr_opt_out(_("Used the stop link in an email"))
        return request.render('zivoit_sales_rep_ai.stop_page', {'done': done, 'business': outreach.company_id.name})

    # ------------------------------------------------------------------
    # Voice platform (Bolna, Retell AI). The secret is part of the address.
    # ------------------------------------------------------------------
    @http.route('/sales_rep/voice/<string:token>/<string:action>', type='http', auth='public', methods=['POST'], csrf=False, save_session=False)
    def voice(self, token, action, **kwargs):
        agent = self._models('sales.rep.agent').search([('voice_token', '=', token), ('voice_provider', '!=', 'none')], limit=1)
        if not agent:
            return request.make_json_response({'error': 'unknown address'}, status=404)
        if (request.httprequest.content_length or 0) > 2_000_000:
            return request.make_json_response({'error': 'too large'}, status=413)
        try:
            payload = json.loads(request.httprequest.get_data(as_text=True) or '{}')
        except ValueError:
            return request.make_json_response({'error': 'invalid JSON'}, status=400)
        if not isinstance(payload, dict):
            return request.make_json_response({'error': 'invalid JSON'}, status=400)
        args = payload.get('args') if isinstance(payload.get('args'), dict) else payload
        agent = agent.with_company(agent.company_id)
        env = agent.env
        if action == 'answer':
            answer = env['sales.rep.knowledge']._answer(agent, agent._hear(str(args.get('question') or ''))[:1000])
            return request.make_json_response({'result': agent._speak(answer['text']), 'known': answer['known']})
        if action == 'slots':
            slots = [{'slot': fields.Datetime.to_string(s), 'say': agent._slot_label(s)} for s in agent._free_slots()]
            return request.make_json_response({'result': slots})
        if action == 'book':
            return request.make_json_response({'result': env['sales.rep.conversation']._phone_book(agent, args)})
        if action == 'ended':
            env['sales.rep.conversation']._phone_ended(agent, payload)
            return request.make_json_response({'result': 'ok'})
        return request.make_json_response({'error': 'unknown action'}, status=404)
