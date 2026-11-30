# -*- coding: utf-8 -*-
import base64
import json

from odoo import _, fields, models
from odoo.exceptions import UserError


class ZrsImportWizard(models.TransientModel):
    _name = 'zrs.import.wizard'
    _description = 'Report Studio - Import Template'

    json_file = fields.Binary(string='Template File (.json)', required=True)
    json_filename = fields.Char()
    name = fields.Char(string='New Template Name', help='Leave empty to keep the name stored in the file.')

    def action_import(self):
        self.ensure_one()
        self.env['zrs.template']._zrs_check_designer()
        try:
            data = json.loads(base64.b64decode(self.json_file).decode('utf-8'))
        except (ValueError, UnicodeDecodeError):
            raise UserError(_('The file is not a valid Report Studio JSON export.'))
        if not isinstance(data, dict) or 'elements' not in data or 'model' not in data:
            raise UserError(_('The file is not a valid Report Studio JSON export.'))
        template = self.env['zrs.template'].zrs_create_from_dict(data, name=self.name or data.get('name'))
        return {
            'type': 'ir.actions.act_window',
            'res_model': 'zrs.template',
            'res_id': template.id,
            'view_mode': 'form',
            'target': 'current',
        }
