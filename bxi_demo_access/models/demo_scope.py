# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""Demo logins live in the school's own database, so demo and school
records are kept apart here, below every route.

A record of a scoped model is either a school record (is_demo off) or a
demo record (is_demo on). A demo record belongs to one demo
registration (demo_owner = its id) or is shared by every demo (the
sample class, its made-up students and teacher: demo_owner = 0).

Every app API call carries one of two context keys (set by
res.users._bxi_api_context):
- bxi_demo_scope = <registration id> for a demo login: every search,
  and every read (Odoo reads through _search, even with sudo), sees only
  shared demo records and that registration's own; any other record
  raises AccessError. Writing is allowed on its own records only.
- bxi_hide_demo = True for everyone else: demo records are left out.

Cron jobs, the backend and the demo office flows carry neither key and
see everything (the backend is covered by record rules instead)."""
from odoo import _, api, fields, models
from odoo.exceptions import AccessError
from odoo.fields import Domain

SCOPE_KEY = 'bxi_demo_scope'
HIDE_KEY = 'bxi_hide_demo'

# The models whose records are demo or school records. People and classes
# first, then what is shown per class or per person.
PEOPLE_MODELS = ('op.student', 'op.faculty', 'op.parent', 'hr.employee')
SCOPED_MODELS = PEOPLE_MODELS + (
    'op.course', 'op.batch', 'bxi.timetable', 'op.session',
    'bxi.notice', 'bxi.announcement', 'event.event',
    'op.assignment', 'op.exam.session', 'op.exam', 'op.attendance.register', 'op.attendance.sheet',
    'bxi.lesson.plan', 'bxi.study.note', 'bxi.visual.content', 'bxi.exam', 'bxi.assessment.session',
    'bxi.exam.schedule', 'bxi.ptm.meeting',
    'bxi.student.doubt', 'bxi.message.thread', 'bxi.community.post', 'bxi.ai.conversation',
    'helpdesk.ticket',
    # A person's rows in a class (enrolment, attendance, exam attendance,
    # marks, results, homework submissions): every demo student sits in
    # the shared sample class, so without the mark a class list inside one
    # demo would reach another visitor's student.
    'op.student.course', 'hr.attendance', 'op.attendance.line', 'op.exam.attendees', 'op.marksheet.line',
    'op.result.line', 'op.assignment.sub.line',
)


# Many2one fields through which a new record belongs to a demo record.
LINK_FIELDS = ('course_id', 'batch_id', 'student_id', 'faculty_id', 'teacher_id', 'employee_id', 'session_id',
               'register_id', 'exam_session_id', 'timetable_id', 'parent_id')


def _by_id(domain):
    """Whether `domain` only selects records by id (a read of known records)."""
    try:
        conditions = list(Domain(domain).iter_conditions())
        normalized = Domain(domain)
    except Exception:  # noqa: BLE001 - anything unusual is a real search
        return False
    return len(conditions) == 1 and conditions[0].field_expr == 'id' and conditions[0].operator in ('in', '=') \
        and normalized == conditions[0]


def demo_scope(env):
    """The demo registration id the current call is limited to, or 0."""
    return env.context.get(SCOPE_KEY) or 0


class BxiDemoScoped(models.AbstractModel):
    _name = 'bxi.demo.scoped'
    _description = 'Demo or school record'

    is_demo = fields.Boolean(
        string='Demo Record', index=True, copy=False, default=lambda self: bool(demo_scope(self.env)),
        help='Part of the demo: never shown to the school, and the only records a demo login sees.')
    demo_owner = fields.Integer(
        string='Demo Registration', index=True, copy=False, default=lambda self: demo_scope(self.env),
        help='The demo registration this record belongs to; 0 for the sample data every demo shares.')

    @api.model
    def _bxi_demo_domain(self, domain):
        scope = demo_scope(self.env)
        if scope:
            return Domain([('is_demo', '=', True), ('demo_owner', 'in', [0, scope])])
        if self.env.context.get(HIDE_KEY) and not _by_id(domain):
            # The school's lists leave demo records out; a demo record
            # reached by id (a row of a school report pointing at a demo
            # student) still reads, so no school screen breaks on one.
            return Domain('is_demo', '!=', True)
        return None

    def _search(self, domain, offset=0, limit=None, order=None, *, active_test=True, bypass_access=False):
        extra = self._bxi_demo_domain(domain)
        if extra is not None:
            domain = Domain(domain) & extra
        return super()._search(domain, offset=offset, limit=limit, order=order, active_test=active_test,
                               bypass_access=bypass_access)

    @api.model_create_multi
    def create(self, vals_list):
        if not demo_scope(self.env):
            for vals in vals_list:
                if 'is_demo' not in vals:
                    self._bxi_demo_inherit(vals)
        return super().create(vals_list)

    @api.model
    def _bxi_demo_inherit(self, vals):
        """A record made outside a demo (a cron job, the office) for a demo
        class, student or teacher is a demo record too: same owner."""
        plain = self.sudo().with_context(**{SCOPE_KEY: False, HIDE_KEY: False})
        owners = []
        for name in LINK_FIELDS:
            field = self._fields.get(name)
            if not field or field.type != 'many2one' or field.comodel_name not in SCOPED_MODELS or not vals.get(name):
                continue
            linked = plain.env[field.comodel_name].browse(vals[name]).exists()
            if linked and linked.is_demo:
                owners.append(linked.demo_owner)
        if owners:
            vals['is_demo'] = True
            vals.setdefault('demo_owner', max(owners))

    def _bxi_demo_check_own(self):
        """Inside a demo, only the demo's own records may change: never a
        school record, and never the sample data the other demos share."""
        scope = demo_scope(self.env)
        if not scope or not self:
            return
        flags = self.sudo().with_context(**{SCOPE_KEY: False, HIDE_KEY: False}).read(['is_demo', 'demo_owner'])
        if any(not row['is_demo'] or row['demo_owner'] != scope for row in flags):
            raise AccessError(_('The demo cannot change this record.'))

    def write(self, vals):
        self._bxi_demo_check_own()
        return super().write(vals)

    def unlink(self):
        self._bxi_demo_check_own()
        return super().unlink()


def _scoped(model_name):
    """Add BxiDemoScoped to `model_name` (one class per model, as Odoo
    needs a class with _inherit to extend a model)."""
    return type('BxiDemoScoped_%s' % model_name.replace('.', '_'), (models.Model,), {
        '__module__': __name__,
        '_name': model_name,
        '_inherit': [model_name, 'bxi.demo.scoped'],
    })


for _model in SCOPED_MODELS:
    globals()['BxiDemoScoped_%s' % _model.replace('.', '_')] = _scoped(_model)


class HrEmployeePublic(models.Model):
    """The public employee profile (what non-HR users read) carries the
    demo mark too, so reading an employee never trips on it."""
    _inherit = 'hr.employee.public'

    is_demo = fields.Boolean(string='Demo Record', readonly=True)
    demo_owner = fields.Integer(string='Demo Registration', readonly=True)
