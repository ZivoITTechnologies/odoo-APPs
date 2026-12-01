# -*- coding: utf-8 -*-
from odoo import fields, models


AI_PROVIDERS = [
    ('none', 'Offline rules only (no data leaves Odoo)'),
    ('openai', 'OpenAI'),
    ('anthropic', 'Anthropic Claude'),
    ('gemini', 'Google Gemini'),
]


class ResConfigSettings(models.TransientModel):
    _inherit = 'res.config.settings'

    zivo_ds_enabled = fields.Boolean(related='company_id.zivo_ds_enabled', readonly=False)
    zivo_ds_default_strategy = fields.Selection(related='company_id.zivo_ds_default_strategy', readonly=False)
    zivo_ds_min_margin_pct = fields.Float(related='company_id.zivo_ds_min_margin_pct', readonly=False)
    zivo_ds_margin_action = fields.Selection(related='company_id.zivo_ds_margin_action', readonly=False)
    zivo_ds_auto_confirm_po = fields.Boolean(related='company_id.zivo_ds_auto_confirm_po', readonly=False)
    zivo_ds_notify_customer = fields.Boolean(related='company_id.zivo_ds_notify_customer', readonly=False)
    zivo_ds_block_bill_mismatch = fields.Boolean(related='company_id.zivo_ds_block_bill_mismatch', readonly=False)
    zivo_ds_bill_tolerance_pct = fields.Float(related='company_id.zivo_ds_bill_tolerance_pct', readonly=False)
    zivo_ds_cost_spike_pct = fields.Float(related='company_id.zivo_ds_cost_spike_pct', readonly=False)
    zivo_ds_ewaybill_threshold = fields.Float(related='company_id.zivo_ds_ewaybill_threshold', readonly=False)

    zivo_ds_ai_provider = fields.Selection(
        AI_PROVIDERS, string='AI Provider', default='none',
        config_parameter='zivoit_dropship_ai.ai_provider')
    zivo_ds_ai_api_key = fields.Char('AI API Key', config_parameter='zivoit_dropship_ai.ai_api_key')
    zivo_ds_ai_model = fields.Char('AI Model', config_parameter='zivoit_dropship_ai.ai_model',
                                   help='e.g. gpt-4o-mini, claude-sonnet-4-5, gemini-2.0-flash')
