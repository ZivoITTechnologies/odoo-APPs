# -*- coding: utf-8 -*-
# Part of Zivo IT Technologies. See LICENSE file for full copyright and licensing details.
from odoo import _, api, fields, models
from odoo.exceptions import UserError

PROJECT_TRACKED = {'name', 'description', 'date_start', 'date', 'active'}
TASK_TRACKED = {'name', 'date_deadline', 'clarity_start_date', 'clarity_finish_date', 'parent_id'}


class ProjectProject(models.Model):
    _inherit = 'project.project'

    clarity_instance_id = fields.Many2one('clarity.instance', 'Clarity Connection', index=True, copy=False,
                                          tracking=True)
    clarity_id = fields.Char('Clarity ID', index=True, copy=False, readonly=True)
    clarity_code = fields.Char('Clarity Project ID', copy=False, tracking=True,
                               help='Project code (investment ID) in Clarity.')
    clarity_push = fields.Boolean('Push to Clarity', copy=False,
                                  help='Create / update this Odoo project in Clarity on every sync.')
    clarity_sync_tasks = fields.Boolean('Sync Tasks', default=True)
    clarity_status = fields.Char('Clarity Status', readonly=True, copy=False)
    clarity_stage = fields.Char('Clarity Stage', readonly=True, copy=False)
    clarity_manager_name = fields.Char('Clarity Manager', readonly=True, copy=False)
    clarity_percent_complete = fields.Float('% Complete (Clarity)', readonly=True, copy=False)
    clarity_is_active = fields.Boolean('Active in Clarity', readonly=True, copy=False)
    clarity_last_sync = fields.Datetime('Last Clarity Sync', readonly=True, copy=False)
    clarity_last_task_sync = fields.Datetime(readonly=True, copy=False)
    clarity_dirty = fields.Boolean('Changed in Odoo', copy=False, readonly=True)
    clarity_error = fields.Text('Clarity Error', copy=False, readonly=True)
    clarity_sync_state = fields.Selection([('none', 'Not linked'), ('synced', 'Synced'), ('pending', 'Pending'),
                                           ('error', 'Error')], compute='_compute_clarity_sync_state')

    @api.depends('clarity_id', 'clarity_dirty', 'clarity_error', 'clarity_push')
    def _compute_clarity_sync_state(self):
        for rec in self:
            if rec.clarity_error:
                rec.clarity_sync_state = 'error'
            elif rec.clarity_id and not rec.clarity_dirty:
                rec.clarity_sync_state = 'synced'
            elif rec.clarity_push or rec.clarity_id:
                rec.clarity_sync_state = 'pending'
            else:
                rec.clarity_sync_state = 'none'

    def write(self, vals):
        if not self.env.context.get('clarity_sync') and PROJECT_TRACKED & set(vals) and 'clarity_dirty' not in vals:
            linked = self.sudo().filtered(lambda p: p.clarity_id)  # portal/sharing users can't read it
            res = super().write(vals)
            if linked:
                super(ProjectProject, linked).write({'clarity_dirty': True})
            return res
        return super().write(vals)

    def action_clarity_sync(self):
        done = 0
        for project in self:
            inst = project.clarity_instance_id
            if not inst:
                raise UserError(_('Project "%s" has no Clarity connection.', project.display_name))
            if project.clarity_id and not (project.clarity_dirty and project.clarity_push):
                inst._sync_single_project(project.clarity_id)
            else:
                project.clarity_push = True
                inst._run_sync(steps=['export_projects', 'export_tasks'] if inst.export_tasks else ['export_projects'])
            done += 1
        return {'type': 'ir.actions.client', 'tag': 'display_notification',
                'params': {'title': _('Clarity'), 'message': _('%s project(s) synchronised.', done),
                           'type': 'success', 'next': {'type': 'ir.actions.client', 'tag': 'soft_reload'}}}


class ProjectTask(models.Model):
    _inherit = 'project.task'

    clarity_instance_id = fields.Many2one('clarity.instance', 'Clarity Connection', index=True, copy=False)
    clarity_id = fields.Char('Clarity Task ID', index=True, copy=False, readonly=True)
    clarity_code = fields.Char('Clarity Task Code', copy=False)
    clarity_start_date = fields.Date('Clarity Start', copy=False)
    clarity_finish_date = fields.Date('Clarity Finish', copy=False)
    clarity_percent_complete = fields.Float('% Complete (Clarity)', readonly=True, copy=False)
    clarity_status = fields.Char('Clarity Status', readonly=True, copy=False)
    clarity_is_milestone = fields.Boolean('Clarity Milestone', readonly=True, copy=False)
    clarity_open_for_te = fields.Boolean('Open for Time Entry', default=True, copy=False)
    clarity_dirty = fields.Boolean('Changed in Odoo', copy=False, readonly=True)
    clarity_error = fields.Text(copy=False, readonly=True)

    def write(self, vals):
        if not self.env.context.get('clarity_sync') and TASK_TRACKED & set(vals) and 'clarity_dirty' not in vals:
            linked = self.sudo().filtered(lambda t: t.clarity_id)  # portal/sharing users can't read it
            res = super().write(vals)
            if linked:
                super(ProjectTask, linked).write({'clarity_dirty': True})
            return res
        return super().write(vals)


class HrEmployee(models.Model):
    _inherit = 'hr.employee'

    clarity_instance_id = fields.Many2one('clarity.instance', 'Clarity Connection', copy=False)
    clarity_resource_id = fields.Char('Clarity Resource ID', index=True, copy=False)
    clarity_unique_name = fields.Char('Clarity Resource Code', copy=False)
