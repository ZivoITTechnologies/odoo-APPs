# -*- coding: utf-8 -*-
import json
import re

from werkzeug.exceptions import BadRequest, NotFound

from odoo import http
from odoo.http import content_disposition, request

SAFE_NAME = re.compile(r'[^\w\- .()]+', re.UNICODE)


def _parse_ids(value):
    try:
        ids = [int(v) for v in (value or '').split(',') if v.strip()]
    except ValueError:
        raise BadRequest('Invalid ids')
    if len(ids) > 5000:
        raise BadRequest('Too many records')
    return ids


class ZrsController(http.Controller):

    def _template(self, template_id):
        template = request.env['zrs.template'].browse(int(template_id)).exists()
        if not template:
            raise NotFound()
        template.check_access('read')
        return template

    def _records(self, template, ids):
        records = request.env[template.model_name].browse(ids).exists()
        records.check_access('read')
        return records

    @http.route('/zivoit_report_studio/preview/<int:template_id>', type='http', auth='user')
    def preview(self, template_id, res_id=None, **kwargs):
        template = self._template(template_id)
        ids = _parse_ids(res_id) if res_id else template._zrs_sample_record().ids
        records = self._records(template, ids)
        if not records:
            return request.make_response(
                '<html><body style="font-family:sans-serif;padding:40px;color:#555">'
                'No record to preview yet.</body></html>', headers=[('Content-Type', 'text/html')])
        html = template.render_html(records.ids)
        return request.make_response(html, headers=[('Content-Type', 'text/html; charset=utf-8'),
                                                    ('X-Frame-Options', 'SAMEORIGIN')])

    @http.route('/zivoit_report_studio/xlsx/<int:template_id>', type='http', auth='user')
    def xlsx(self, template_id, res_ids=None, **kwargs):
        template = self._template(template_id)
        records = self._records(template, _parse_ids(res_ids))
        content = template.render_xlsx(records)
        name = SAFE_NAME.sub('', template.name or 'report').strip() or 'report'
        return request.make_response(content, headers=[
            ('Content-Type', 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'),
            ('Content-Disposition', content_disposition('%s.xlsx' % name)),
        ])

    @http.route('/zivoit_report_studio/export/<int:template_id>', type='http', auth='user')
    def export(self, template_id, **kwargs):
        template = self._template(template_id)
        data = json.dumps(template.export_json_dict(), indent=2, ensure_ascii=False)
        name = SAFE_NAME.sub('', template.name or 'template').strip() or 'template'
        return request.make_response(data, headers=[
            ('Content-Type', 'application/json; charset=utf-8'),
            ('Content-Disposition', content_disposition('%s.zrs.json' % name)),
        ])
