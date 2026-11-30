# -*- coding: utf-8 -*-
"""Excel (xlsx) rendering of a Report Studio template."""
import ast
import datetime
import io
import re

import xlsxwriter

from odoo.tools import html2plaintext

from . import zrs_tools as T

SHEET_BAD_CHARS = re.compile(r'[\[\]\:\*\?\/\\]')


def read_value(record, path):
    """Follow ``path`` on ``record`` and return a python value suitable for Excel."""
    current = record
    segments = path.split('.')
    for segment in segments[:-1]:
        current = current[segment][:1] if current else current
        if not current:
            return ''
    if not current:
        return ''
    field = current._fields[segments[-1]]
    value = current[segments[-1]]
    if field.type in T.NUMERIC_TYPES:
        return value or 0
    if field.type == 'boolean':
        return 'Yes' if value else 'No'
    if field.type in ('date', 'datetime'):
        return value or ''
    if field.type == 'many2one':
        return value.display_name or ''
    if field.type in T.X2MANY_TYPES:
        return ', '.join(value.mapped('display_name'))
    if field.type == 'selection':
        return dict(field._description_selection(current.env)).get(value, value) or ''
    if field.type == 'html':
        return html2plaintext(value or '')
    if field.type in T.BINARY_TYPES:
        return ''
    return value or ''


def text_value(record, path):
    value = read_value(record, path)
    if isinstance(value, datetime.datetime):
        return value.strftime('%Y-%m-%d %H:%M')
    if isinstance(value, datetime.date):
        return value.strftime('%Y-%m-%d')
    if isinstance(value, float):
        return '%.2f' % value
    return str(value) if value not in (False, None) else ''


def render_text(record, text):
    out = []
    for kind, value in T.split_placeholders(text or ''):
        out.append(value if kind == 'text' else text_value(record, value))
    return ''.join(out)


class XlsxBuilder:
    MAX_SHEETS = 200

    def __init__(self, template):
        self.template = template
        self.env = template.env
        self.model_name = template.model_name
        self.primary = template.primary_color or '#1F3B73'

    def _formats(self, wb):
        return {
            'title': wb.add_format({'bold': True, 'font_size': 16, 'font_color': self.primary}),
            'bold': wb.add_format({'bold': True}),
            'label': wb.add_format({'bold': True, 'font_color': self.primary}),
            'head': wb.add_format({'bold': True, 'font_color': '#FFFFFF', 'bg_color': self.primary,
                                   'border': 1, 'text_wrap': True, 'valign': 'vcenter'}),
            'cell': wb.add_format({'border': 1, 'valign': 'top', 'text_wrap': True}),
            'num': wb.add_format({'border': 1, 'num_format': '#,##0.00'}),
            'int': wb.add_format({'border': 1, 'num_format': '0'}),
            'date': wb.add_format({'border': 1, 'num_format': 'yyyy-mm-dd'}),
            'datetime': wb.add_format({'border': 1, 'num_format': 'yyyy-mm-dd hh:mm'}),
            'total': wb.add_format({'bold': True, 'top': 2, 'num_format': '#,##0.00'}),
            'total_label': wb.add_format({'bold': True, 'top': 2}),
            'section': wb.add_format({'bold': True, 'bg_color': '#EAF0FA', 'border': 1}),
            'text': wb.add_format({'text_wrap': True, 'valign': 'top'}),
        }

    def _write(self, ws, row, col, value, fmt, field_type=None):
        if isinstance(value, datetime.datetime):
            ws.write_datetime(row, col, value, fmt['datetime'])
        elif isinstance(value, datetime.date):
            ws.write_datetime(row, col, datetime.datetime.combine(value, datetime.time()), fmt['date'])
        elif isinstance(value, bool):
            ws.write(row, col, 'Yes' if value else 'No', fmt['cell'])
        elif isinstance(value, int) and field_type == 'integer':
            ws.write_number(row, col, value, fmt['int'])
        elif isinstance(value, (int, float)):
            ws.write_number(row, col, value, fmt['num'])
        else:
            ws.write(row, col, value or '', fmt['cell'])

    def build(self, records):
        output = io.BytesIO()
        wb = xlsxwriter.Workbook(output, {'in_memory': True})
        fmt = self._formats(wb)
        elements = self.template.element_ids.sorted(lambda e: (e.sequence, e.id))
        if self.template.excel_mode == 'list':
            self._build_list(wb, fmt, elements, records)
        else:
            used = set()
            for record in records[:self.MAX_SHEETS]:
                name = SHEET_BAD_CHARS.sub('-', record.display_name or str(record.id))[:28] or str(record.id)
                base, index = name, 1
                while name.lower() in used:
                    index += 1
                    name = ('%s (%s)' % (base[:24], index))
                used.add(name.lower())
                ws = wb.add_worksheet(name)
                self._build_document(ws, fmt, elements, record)
            if not records:
                wb.add_worksheet('Empty')
        wb.close()
        return output.getvalue()

    def _list_columns(self, elements):
        columns = []
        for el in elements:
            if el.element_type in ('field', 'barcode') and el.field_path:
                field, _o, _c = T.resolve_path(self.env, self.model_name, el.field_path)
                columns.append((el.label or field.string, el.field_path, field.type))
            elif el.element_type == 'address' and el.field_path:
                field, _o, _c = T.resolve_path(self.env, self.model_name, el.field_path)
                columns.append((el.content or field.string, el.field_path, field.type))
            elif el.element_type == 'fields_block':
                for line in el.line_ids.sorted('sequence'):
                    field, _o, _c = T.resolve_path(self.env, self.model_name, line.field_path)
                    columns.append((line.label or field.string, line.field_path, field.type))
        return columns

    def _build_list(self, wb, fmt, elements, records):
        ws = wb.add_worksheet((SHEET_BAD_CHARS.sub('-', self.template.name or 'Export'))[:31])
        columns = self._list_columns(elements)
        row = 0
        headings = [el for el in elements if el.element_type == 'heading']
        if headings:
            ws.write(row, 0, render_text(records[:1], headings[0].content or '') if records else
                     headings[0].content or '', fmt['title'])
            row += 2
        for col, (label, _path, _type) in enumerate(columns):
            ws.write(row, col, label, fmt['head'])
            ws.set_column(col, col, max(12, min(45, len(label) + 6)))
        header_row = row
        row += 1
        for record in records:
            for col, (_label, path, ftype) in enumerate(columns):
                self._write(ws, row, col, read_value(record, path), fmt, ftype)
            row += 1
        if records:
            if columns and columns[0][2] not in T.NUMERIC_TYPES:
                ws.write(row, 0, 'Total', fmt['total_label'])
            for col, (_label, _path, ftype) in enumerate(columns):
                if ftype in ('float', 'monetary'):
                    cell_from = xlsxwriter.utility.xl_rowcol_to_cell(header_row + 1, col)
                    cell_to = xlsxwriter.utility.xl_rowcol_to_cell(row - 1, col)
                    ws.write_formula(row, col, '=SUM(%s:%s)' % (cell_from, cell_to), fmt['total'])
        ws.freeze_panes(header_row + 1, 0)
        if columns:
            ws.autofilter(header_row, 0, max(header_row, row - 1), len(columns) - 1)

    def _build_document(self, ws, fmt, elements, record):
        ws.set_column(0, 0, 28)
        ws.set_column(1, 12, 16)
        row = 0
        for el in elements:
            if el.condition_domain:
                domain = T.parse_domain(self.env, self.model_name, el.condition_domain)
                if domain and not record.filtered_domain(ast.literal_eval(domain)):
                    continue
            etype = el.element_type
            if etype == 'heading':
                ws.write(row, 0, render_text(record, el.content), fmt['title'])
                row += 2
            elif etype == 'text':
                for part in render_text(record, el.content).split('\n'):
                    ws.write(row, 0, part, fmt['text'])
                    row += 1
            elif etype in ('field', 'barcode') and el.field_path:
                field, _o, _c = T.resolve_path(self.env, self.model_name, el.field_path)
                ws.write(row, 0, el.label or field.string, fmt['label'])
                self._write(ws, row, 1, read_value(record, el.field_path), fmt, field.type)
                row += 1
            elif etype == 'address' and el.field_path:
                ws.write(row, 0, el.content or 'Address', fmt['label'])
                partner = record
                for segment in el.field_path.split('.'):
                    partner = partner[segment][:1]
                address = ''
                if partner and partner._name == 'res.partner':
                    address = partner._display_address(without_company=False) if hasattr(partner, '_display_address') else partner.display_name
                    address = '%s\n%s' % (partner.name or '', address)
                for part in [p for p in (address or text_value(record, el.field_path)).split('\n') if p.strip()]:
                    ws.write(row, 1, part)
                    row += 1
                row += 1
            elif etype == 'fields_block':
                for line in el.line_ids.sorted('sequence'):
                    field, _o, _c = T.resolve_path(self.env, self.model_name, line.field_path)
                    ws.write(row, 0, line.label or field.string, fmt['label'])
                    self._write(ws, row, 1, read_value(record, line.field_path), fmt, field.type)
                    row += 1
                row += 1
            elif etype == 'table' and el.field_path:
                row = self._write_table(ws, fmt, el, record, row) + 1
            elif etype == 'signature':
                row += 1
                ws.write(row, 0, render_text(record, el.content or 'Authorised Signatory') + ': ______________',
                         fmt['bold'])
                row += 2
            elif etype == 'html':
                text = text_value(record, el.field_path) if el.field_path else html2plaintext(el.content_html or '')
                if el.content:
                    ws.write(row, 0, el.content, fmt['label'])
                    row += 1
                for part in [p for p in (text or '').split('\n') if p.strip()]:
                    ws.write(row, 0, part, fmt['text'])
                    row += 1
                row += 1
            elif etype in ('separator', 'spacer', 'page_break'):
                row += 1

    def _write_table(self, ws, fmt, el, record, row):
        field, _o, _c = T.resolve_path(self.env, self.model_name, el.field_path)
        comodel = field.comodel_name
        lines = record
        for segment in el.field_path.split('.'):
            lines = lines[segment]
        domain = T.parse_domain(self.env, comodel, el.line_domain)
        if domain:
            lines = lines.filtered_domain(ast.literal_eval(domain))
        columns = el.line_ids.sorted('sequence')
        offset = 1 if el.show_row_number else 0
        if el.show_row_number:
            ws.write(row, 0, '#', fmt['head'])
        col_types = []
        for index, col in enumerate(columns):
            cfield, _o, _c = T.resolve_path(self.env, comodel, col.field_path)
            col_types.append(cfield.type)
            ws.write(row, index + offset, col.label or cfield.string, fmt['head'])
        header_row = row
        row += 1
        has_display = 'display_type' in self.env[comodel]._fields and el.handle_sections
        number = 0
        for line in lines:
            if has_display and line.display_type in ('line_section', 'line_subsection', 'line_note'):
                ws.merge_range(row, 0, row, len(columns) + offset - 1, line.name or '', fmt['section'])
                row += 1
                continue
            number += 1
            if el.show_row_number:
                ws.write_number(row, 0, number, fmt['int'])
            for index, col in enumerate(columns):
                self._write(ws, row, index + offset, read_value(line, col.field_path), fmt, col_types[index])
            row += 1
        if any(c.sum_total for c in columns):
            ws.write(row, 0, el.total_label or 'Total', fmt['total_label'])
            for index, col in enumerate(columns):
                if col.sum_total and col_types[index] in T.NUMERIC_TYPES:
                    cell_from = xlsxwriter.utility.xl_rowcol_to_cell(header_row + 1, index + offset)
                    cell_to = xlsxwriter.utility.xl_rowcol_to_cell(max(header_row + 1, row - 1), index + offset)
                    ws.write_formula(row, index + offset, '=SUM(%s:%s)' % (cell_from, cell_to), fmt['total'])
            row += 1
        return row
