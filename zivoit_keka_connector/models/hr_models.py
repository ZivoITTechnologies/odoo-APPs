# -*- coding: utf-8 -*-
from odoo import api, fields, models
from odoo.exceptions import UserError

PUSH_FIELDS = {
    'name', 'work_phone', 'private_email', 'birthday', 'sex', 'private_street',
    'private_street2', 'private_city', 'private_zip', 'private_country_id', 'private_state_id',
    'job_id', 'work_location_id', 'parent_id', 'keka_attendance_number',
    'keka_first_name', 'keka_last_name',
}


class KekaLinkMixin(models.AbstractModel):
    _name = 'keka.link.mixin'
    _description = 'Keka Link Mixin'

    keka_id = fields.Char(string='Keka ID', copy=False, index=True, readonly=True)
    keka_connection_id = fields.Many2one(
        'keka.connection', string='Keka Connection', copy=False, index=True, readonly=True,
        ondelete='set null')

    _keka_link_uniq = models.Constraint(
        'UNIQUE (keka_connection_id, keka_id)',
        'This Keka record is already linked to another Odoo record.')


class HrEmployee(models.Model):
    _name = 'hr.employee'
    _inherit = ['hr.employee', 'keka.link.mixin']

    keka_employee_number = fields.Char(string='Keka Employee Number', copy=False, groups='hr.group_hr_user')
    keka_attendance_number = fields.Char(string='Keka Attendance Number', copy=False, groups='hr.group_hr_user',
                                         help='Used to push biometric/Odoo punches to Keka.')
    keka_first_name = fields.Char(string='Keka First Name', copy=False, groups='hr.group_hr_user')
    keka_last_name = fields.Char(string='Keka Last Name', copy=False, groups='hr.group_hr_user')
    keka_joining_date = fields.Date(string='Keka Joining Date', copy=False, groups='hr.group_hr_user')
    keka_exit_date = fields.Date(string='Keka Exit Date', copy=False, groups='hr.group_hr_user')
    keka_employment_status = fields.Selection(
        [('working', 'Working'), ('relieved', 'Relieved')], string='Keka Status', copy=False,
        groups='hr.group_hr_user')
    keka_last_sync = fields.Datetime(string='Last Keka Sync', copy=False, readonly=True,
                                     groups='hr.group_hr_user')
    keka_create_in_keka = fields.Boolean(
        string='Create in Keka', copy=False, groups='hr.group_hr_user',
        help='Create this employee in Keka at the next sync.')
    keka_push_pending = fields.Boolean(string='Changes to Push', copy=False, groups='hr.group_hr_user')
    keka_push_error = fields.Text(string='Keka Push Error', copy=False, readonly=True,
                                  groups='hr.group_hr_user')

    def write(self, vals):
        res = super().write(vals)
        if not self.env.context.get('keka_sync') and PUSH_FIELDS & set(vals):
            linked = self.sudo().filtered(
                lambda e: e.keka_id and e.keka_connection_id.employee_sync in ('export', 'both'))
            if linked:
                super(HrEmployee, linked).write({'keka_push_pending': True})
        return res

    def _keka_connection(self):
        self.ensure_one()
        conn = self.keka_connection_id or self.env['keka.connection'].search(
            [('company_id', '=', self.company_id.id), ('state', '=', 'connected')], limit=1)
        if not conn:
            raise UserError(self.env._('No connected Keka connection for company %s.',
                                       self.company_id.name))
        return conn

    def action_keka_push(self):
        """Create the employee in Keka or push the pending changes now."""
        for employee in self:
            conn = employee._keka_connection()._sync_env()
            log_ids = []
            with conn._sync_step('employee', 'export', log_ids) as stats:
                conn._export_employees(conn._get_client(), stats, employees=employee.sudo())
            logs = self.env['keka.sync.log'].sudo().browse(log_ids)
            if logs.state in ('failed', 'partial'):
                message = logs.message or '\n'.join(logs.line_ids.mapped('message'))
                raise UserError(message)
        return True

    def action_keka_refresh(self):
        """Re-read this employee from Keka."""
        for employee in self.filtered('keka_id'):
            conn = employee.keka_connection_id._sync_env()
            client = conn._get_client()
            data = client.get_employee(employee.keka_id)
            if not data:
                raise UserError(self.env._('Employee not found in Keka.'))
            maps = {
                'job': conn._map('hr.job', active_test=False),
                'department': conn._map('hr.department', active_test=False),
                'location': conn._map('hr.work.location', active_test=False),
            }
            vals, _status = conn._employee_vals(data, maps)
            vals.update({'keka_last_sync': fields.Datetime.now(), 'keka_push_pending': False})
            changed = conn._diff(employee.sudo(), vals)
            employee.sudo().with_context(keka_sync=True).write(changed)
        return True


class HrDepartment(models.Model):
    _name = 'hr.department'
    _inherit = ['hr.department', 'keka.link.mixin']


class HrJob(models.Model):
    _name = 'hr.job'
    _inherit = ['hr.job', 'keka.link.mixin']


class HrWorkLocation(models.Model):
    _name = 'hr.work.location'
    _inherit = ['hr.work.location', 'keka.link.mixin']


class HrLeaveType(models.Model):
    _name = 'hr.leave.type'
    _inherit = ['hr.leave.type', 'keka.link.mixin']

    keka_is_paid = fields.Boolean(string='Paid in Keka', default=True)


class HrLeave(models.Model):
    _name = 'hr.leave'
    _inherit = ['hr.leave', 'keka.link.mixin']

    keka_status = fields.Selection([
        ('pending', 'Pending'),
        ('approved', 'Approved'),
        ('rejected', 'Rejected'),
        ('cancelled', 'Cancelled'),
        ('in_approval', 'In Approval Process'),
    ], string='Keka Status', copy=False, readonly=True)
    keka_push_state = fields.Selection([
        ('pending', 'To Push'),
        ('done', 'Synced'),
        ('failed', 'Failed'),
    ], string='Keka Push', copy=False, readonly=True)
    keka_push_error = fields.Text(string='Keka Error', copy=False, readonly=True)
    keka_last_sync = fields.Datetime(string='Last Keka Sync', copy=False, readonly=True)

    @api.model_create_multi
    def create(self, vals_list):
        leaves = super().create(vals_list)
        if not self.env.context.get('keka_sync'):
            to_push = leaves.sudo().filtered(
                lambda l: not l.keka_id and l.employee_id.keka_id
                and l.employee_id.keka_connection_id.leave_sync in ('export', 'both'))
            if to_push:
                to_push.with_context(leave_skip_state_check=True).write({'keka_push_state': 'pending'})
        return leaves

    def action_keka_push(self):
        for leave in self:
            if leave.keka_id:
                raise UserError(self.env._('This time off is already in Keka.'))
            conn = leave.employee_id.keka_connection_id
            if not conn:
                raise UserError(self.env._('The employee is not linked to Keka.'))
            conn = conn._sync_env()
            log_ids = []
            with conn._sync_step('leave', 'export', log_ids) as stats:
                conn._export_leaves(conn._get_client(), stats, leaves=leave.sudo())
            logs = self.env['keka.sync.log'].sudo().browse(log_ids)
            if logs.state in ('failed', 'partial'):
                raise UserError(logs.message or '\n'.join(logs.line_ids.mapped('message')))
        return True


class HrAttendance(models.Model):
    _name = 'hr.attendance'
    _inherit = ['hr.attendance', 'keka.link.mixin']

    keka_day_type = fields.Selection([
        ('working', 'Working Day'), ('holiday', 'Holiday'), ('weekly_off', 'Weekly Off'),
    ], string='Keka Day Type', readonly=True)
    keka_effective_hours = fields.Float(string='Keka Effective Hours', readonly=True)
    keka_gross_hours = fields.Float(string='Keka Gross Hours', readonly=True)
    keka_in_pushed = fields.Boolean(string='Check-in Sent to Keka', copy=False, readonly=True)
    keka_out_pushed = fields.Boolean(string='Check-out Sent to Keka', copy=False, readonly=True)

    def write(self, vals):
        if not self.env.context.get('keka_sync'):
            if 'check_in' in vals:
                vals = dict(vals, keka_in_pushed=False)
            if 'check_out' in vals:
                vals = dict(vals, keka_out_pushed=False)
        return super().write(vals)
