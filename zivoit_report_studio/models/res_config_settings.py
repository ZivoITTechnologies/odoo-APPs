# -*- coding: utf-8 -*-
from odoo import fields, models


class ResConfigSettings(models.TransientModel):
    _inherit = 'res.config.settings'

    zrs_ai_endpoint = fields.Char(
        string='AI Endpoint', config_parameter='zivoit_report_studio.ai_endpoint',
        default='https://api.openai.com/v1/chat/completions',
        help='Any OpenAI-compatible chat completions endpoint (OpenAI, Azure OpenAI, Groq, '
             'OpenRouter, a local Ollama / LM Studio server...).')
    zrs_ai_api_key = fields.Char(string='AI API Key', config_parameter='zivoit_report_studio.ai_api_key')
    zrs_ai_model = fields.Char(string='AI Model', config_parameter='zivoit_report_studio.ai_model',
                               default='gpt-4o-mini')
    zrs_ai_no_fallback = fields.Boolean(
        string='Disable Offline Smart Layout', config_parameter='zivoit_report_studio.ai_no_fallback',
        help='By default, when no API key is set or the AI service is unreachable, the layout is built '
             'with the built-in smart layout generator. Tick to show an error instead.')
