# -*- coding: utf-8 -*-
import base64
import logging

from odoo import models

_logger = logging.getLogger(__name__)
KEY_PREFIX = 'zivoit_report_studio.zrs_report_'


class IrActionsReport(models.Model):
    _inherit = 'ir.actions.report'

    def _get_rendering_context(self, report, docids, data):
        data = super()._get_rendering_context(report, docids, data)
        if report.report_name and report.report_name.startswith(KEY_PREFIX):
            report_model = self

            def zrs_barcode(barcode_type, value, width=600, height=150, humanreadable=False):
                if not value:
                    return ''
                try:
                    png = report_model.barcode(barcode_type, value, width=width, height=height,
                                               humanreadable=int(bool(humanreadable)))
                except Exception:  # noqa: BLE001 - invalid values (e.g. bad EAN checksum) must not break the report
                    _logger.info('Report Studio: cannot render %s barcode for %r', barcode_type, value)
                    return ''
                if isinstance(png, str):
                    png = png.encode()
                return 'data:image/png;base64,%s' % base64.b64encode(png).decode()

            def zrs_label_rows(docs, cols, copies=1):
                items = [doc for doc in docs for _i in range(max(1, int(copies or 1)))]
                cols = max(1, int(cols or 1))
                return [items[i:i + cols] for i in range(0, len(items), cols)]

            data['zrs_barcode'] = zrs_barcode
            data['zrs_label_rows'] = zrs_label_rows
        return data
