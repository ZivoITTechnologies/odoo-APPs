# -*- coding: utf-8 -*-
import json

from odoo import _, fields, models
from odoo.exceptions import UserError


class ZrsTemplateVersion(models.Model):
    _name = 'zrs.template.version'
    _description = 'Report Studio Template Version'
    _order = 'create_date desc, id desc'

    template_id = fields.Many2one('zrs.template', required=True, ondelete='cascade', index=True)
    name = fields.Char(string='Note', required=True)
    snapshot = fields.Text(required=True)
    user_id = fields.Many2one('res.users', default=lambda self: self.env.user, readonly=True)
    element_count = fields.Integer(compute='_compute_element_count')

    def _compute_element_count(self):
        for version in self:
            try:
                version.element_count = len(json.loads(version.snapshot or '{}').get('elements') or [])
            except ValueError:
                version.element_count = 0

    def action_restore(self):
        self.ensure_one()
        template = self.template_id
        template._zrs_check_designer()
        try:
            data = json.loads(self.snapshot)
        except ValueError:
            raise UserError(_('This version snapshot is corrupted.'))
        template._zrs_create_version(_('Before restoring "%s"', self.name))
        template._zrs_load_dict(data, replace=True)
        template.message_post(body=_('Restored version "%(name)s" from %(date)s.', name=self.name,
                                     date=self.create_date))
        return {'type': 'ir.actions.client', 'tag': 'soft_reload'}
