import logging

import requests

from odoo import api, models, _
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)


class SalesRepLlm(models.AbstractModel):
    _name = 'sales.rep.llm'
    _description = 'AI model connection'

    @api.model
    def _complete(self, agent, system, prompt, max_tokens=600, raise_error=False):
        """Return the model's text, or None so callers fall back to built-in wording."""
        agent = agent.sudo()
        if agent.ai_provider == 'none' or not agent.ai_api_key or not agent.ai_model:
            if raise_error:
                raise UserError(_("Choose an AI provider, then enter its model name and key."))
            return None
        try:
            if agent.ai_provider == 'anthropic':
                response = requests.post(
                    (agent.ai_base_url or 'https://api.anthropic.com').rstrip('/') + '/v1/messages',
                    headers={'x-api-key': agent.ai_api_key, 'anthropic-version': '2023-06-01'},
                    json={'model': agent.ai_model, 'max_tokens': max_tokens, 'system': system,
                          'messages': [{'role': 'user', 'content': prompt}]}, timeout=20)
                response.raise_for_status()
                return ''.join(b.get('text', '') for b in response.json().get('content', [])
                               if b.get('type') == 'text').strip() or None
            response = requests.post(
                (agent.ai_base_url or 'https://api.openai.com/v1').rstrip('/') + '/chat/completions',
                headers={'Authorization': f'Bearer {agent.ai_api_key}'},
                json={'model': agent.ai_model, 'messages': [
                    {'role': 'system', 'content': system}, {'role': 'user', 'content': prompt}]}, timeout=20)
            response.raise_for_status()
            return (response.json()['choices'][0]['message'].get('content') or '').strip() or None
        except (requests.RequestException, KeyError, IndexError, ValueError, TypeError) as error:
            status = getattr(getattr(error, 'response', None), 'status_code', None)
            _logger.warning("Sales Rep AI: model call failed (%s, HTTP %s)", type(error).__name__, status)
            if raise_error:
                raise UserError(_("The AI model did not answer (%s). Check the key, model name and address.",
                                  status or type(error).__name__)) from error
            return None
