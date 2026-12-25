import base64
import json
from datetime import date, datetime

from odoo import _, api, fields, models
from odoo.exceptions import UserError

from ..services import statement


class FastagImport(models.TransientModel):
    _name = 'zivoit.fastag.import'
    _description = 'Import FASTag Statement'

    account_id = fields.Many2one('zivoit.fastag.account', string='FASTag Account', required=True)
    file = fields.Binary(string='Statement', attachment=False)
    filename = fields.Char()
    state = fields.Selection([
        ('upload', 'Choose File'), ('map', 'Check Columns'), ('done', 'Result')], default='upload')
    header_row = fields.Integer(readonly=True)
    row_count = fields.Integer(string='Rows Found', readonly=True)
    column_ids = fields.One2many('zivoit.fastag.import.column', 'import_id', string='Columns')
    log_id = fields.Many2one('zivoit.fastag.sync.log', readonly=True)
    result_message = fields.Char(related='log_id.message')
    result_state = fields.Selection(related='log_id.state', string='Import Result')
    result_created = fields.Integer(related='log_id.created')
    result_known = fields.Integer(related='log_id.known')
    result_skipped = fields.Integer(related='log_id.skipped')
    result_errors = fields.Integer(related='log_id.errors')
    result_details = fields.Text(related='log_id.details')
    review_count = fields.Integer(string='Alerts Found', compute='_compute_review_count')

    @api.depends('log_id')
    def _compute_review_count(self):
        for wizard in self:
            wizard.review_count = len(wizard.log_id.transaction_ids.filtered(
                lambda line: line.review_state == 'to_review'))

    def _rows(self):
        self.ensure_one()
        try:
            return statement.read_rows(self.filename, base64.b64decode(self.file))
        except statement.StatementError as error:
            raise UserError(str(error)) from error

    def _reopen(self):
        return {'type': 'ir.actions.act_window', 'name': _('Import Statement'), 'res_model': self._name,
                'view_mode': 'form', 'res_id': self.id, 'target': 'new'}

    def action_read(self):
        """Find the heading row and propose what each column means."""
        self.ensure_one()
        if not self.file:
            raise UserError(_('Choose a statement file first.'))
        rows = self._rows()
        try:
            index = statement.find_header(rows)
        except statement.StatementError as error:
            raise UserError(str(error)) from error
        header = rows[index]
        targets = statement.guess_mapping(header)
        try:
            saved = json.loads(self.account_id.statement_mapping or '{}')
        except ValueError:
            saved = {}
        data = rows[index + 1:]
        columns = [(5, 0, 0)]
        for position, heading in enumerate(header):
            if heading in (None, ''):
                continue
            title = str(heading).strip()
            sample = next((row[position] for row in data[:50]
                           if position < len(row) and row[position] not in (None, '')), '')
            columns.append((0, 0, {
                'position': position, 'name': title, 'sample': self._text(sample),
                'target': saved.get(title, targets[position])}))
        self.write({'header_row': index, 'row_count': len(data), 'column_ids': columns, 'state': 'map'})
        return self._reopen()

    @staticmethod
    def _text(value):
        if isinstance(value, datetime):
            return value.strftime('%d-%m-%Y %H:%M:%S')
        if isinstance(value, date):
            return value.strftime('%d-%m-%Y')
        return str(value)[:60]

    def action_back(self):
        self.state = 'upload'
        return self._reopen()

    def action_import(self):
        self.ensure_one()
        chosen = self.column_ids.filtered(lambda column: column.target != 'ignore')
        targets = chosen.mapped('target')
        labels = dict(statement.TARGETS)
        repeated = {target for target in targets if targets.count(target) > 1}
        if repeated:
            raise UserError(_('Use each meaning once. Repeated: %s.',
                              ', '.join(sorted(labels[target] for target in repeated))))
        if 'date' not in targets:
            raise UserError(_('Choose the column that holds the date.'))
        if not {'amount', 'debit', 'credit'} & set(targets):
            raise UserError(_('Choose the column that holds the amount.'))
        data = self._rows()[self.header_row + 1:]
        places = {column.target: column.position for column in chosen}
        rows = []
        for cells in data:
            row = {target: cells[position] if position < len(cells) else None
                   for target, position in places.items()}
            # Totals and notes under the table have no date.
            if row.get('date') in (None, '') and self._is_footer(row):
                continue
            rows.append(row)
        log = self.account_id._ingest(rows, 'file')
        self.account_id.sudo().statement_mapping = json.dumps(
            {**json.loads(self.account_id.sudo().statement_mapping or '{}'),
             **{column.name: column.target for column in self.column_ids}})
        self.account_id._check_low_balance()
        self.write({'state': 'done', 'log_id': log.id})
        return self._reopen()

    @staticmethod
    def _is_footer(row):
        return not any(row.get(key) not in (None, '') for key in ('reference', 'plaza_name', 'plaza_code'))

    def action_view_result(self):
        self.ensure_one()
        return self.log_id.action_view_transactions()


class FastagImportColumn(models.TransientModel):
    _name = 'zivoit.fastag.import.column'
    _description = 'Statement Column'
    _order = 'position'

    import_id = fields.Many2one('zivoit.fastag.import', required=True, ondelete='cascade')
    position = fields.Integer(readonly=True)
    name = fields.Char(string='Column in the File', readonly=True)
    sample = fields.Char(string='Example', readonly=True)
    target = fields.Selection(statement.TARGETS, string='Import As', required=True, default='ignore')
