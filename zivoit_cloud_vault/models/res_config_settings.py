# Part of ZivoIT Cloud Vault. See LICENSE file for full copyright and licensing details.
from odoo import fields, models


class ResConfigSettings(models.TransientModel):
    _inherit = 'res.config.settings'

    zcv_default_backend_id = fields.Many2one(
        'zcv.backend', 'Default storage', config_parameter='zivoit_cloud_vault.default_backend_id',
        help="Used by the \"Send to cloud\" action on attachments.")
    zcv_time_budget = fields.Integer(
        'Queue time budget (s)', default=240, config_parameter='zivoit_cloud_vault.time_budget',
        help="Maximum time a queue run may take. Work continues automatically in the next run, so it "
             "stays below worker time limits (Odoo.sh compatible).")
    zcv_cache_max_mb = fields.Integer(
        'Read cache size (MB)', default=1024, config_parameter='zivoit_cloud_vault.cache_max_mb')
    zcv_verify_interval_days = fields.Integer(
        'Integrity audit every (days)', default=30, config_parameter='zivoit_cloud_vault.verify_interval_days',
        help="0 disables periodic verification.")
    zcv_verify_batch = fields.Integer(
        'Files audited per day', default=200, config_parameter='zivoit_cloud_vault.verify_batch')
    zcv_verify_deep = fields.Boolean(
        'Deep verification (download + SHA-1)', config_parameter='zivoit_cloud_vault.verify_deep',
        help="Download files during audits to verify their content, not only their presence and size. "
             "Uses outbound bandwidth.")
    zcv_hot_read_threshold = fields.Integer(
        'Bring back files read more than (times)', default=0,
        config_parameter='zivoit_cloud_vault.hot_read_threshold',
        help="Files downloaded from the cloud this many times are restored and pinned on the server. 0 = off.")
    zcv_job_retention_days = fields.Integer(
        'Keep job history (days)', default=30, config_parameter='zivoit_cloud_vault.job_retention_days')
    zcv_share_default_days = fields.Integer(
        'Share links valid for (days)', default=14, config_parameter='zivoit_cloud_vault.share_default_days')
