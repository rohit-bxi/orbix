# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).

import logging
import re

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError

from odoo.addons.bxi_identity_verification.models.aadhaar import clean_aadhaar, mask_aadhaar, normalize_aadhaar

_logger = logging.getLogger(__name__)

STEP_ORDER = ['basic_info', 'academic_info', 'documents', 'done']
NAME_PARTS = ('first_name', 'middle_name', 'last_name')
# side -> (relationship name, gender of a new parent). "other" is anybody
# else (a grandparent, an uncle): its relationship is chosen on the form.
PARENT_SIDES = {'father': ('Father', 'm'), 'mother': ('Mother', 'f'), 'other': ('Other', 'o')}
OTHER_DETAILS = ('other_relationship_id', 'other_occupation', 'other_phone', 'other_email')
# Who may read the Aadhaar number (everybody else sees it masked).
AADHAAR_GROUPS = 'openeducat_core.group_op_back_office_admin,bxi_identity_verification.group_identity_reviewer'


def split_name(full_name):
    """(first, middle, last) of a full name; a single word is the first name."""
    words = (full_name or '').split()
    return (words[0] if words else '', ' '.join(words[1:-1]), words[-1] if len(words) > 1 else '')


def phone_digits(phone):
    """The last 10 digits, to compare numbers written differently."""
    return re.sub(r'\D', '', phone or '')[-10:]


class BxiStudentOnboarding(models.Model):
    _name = 'bxi.student.onboarding'
    _description = 'Student Onboarding'
    _inherit = ['sttl.image.capture.mixin', 'mail.thread', 'mail.activity.mixin']
    _rec_name = 'full_name'
    _order = 'id desc'

    state = fields.Selection([
        ('basic_info', 'Basic Information'),
        ('academic_info', 'Academic Details'),
        ('documents', 'Upload Documents'),
        ('done', 'Completed'),
    ], string='Step', default='basic_info', copy=False, tracking=True)
    company_id = fields.Many2one('res.company', default=lambda self: self.env.company)
    source = fields.Selection([
        ('office', 'Office'),
        ('website', 'Website'),
    ], string='Source', default='office', required=True, readonly=True, copy=False, index=True,
        help='Website: sent by the family with the admission form on the school website.')
    review_note = fields.Text(
        string='Needs Review', readonly=True, copy=False,
        help='Why this website application was not admitted automatically.')
    application_key = fields.Char(
        copy=False, readonly=True, groups='base.group_system',
        help='Website applications only: the same child cannot be sent twice.')

    # Step 1 - Basic Information
    image_1920 = fields.Image('Photo')
    # Kept the same as the three name fields (see _sync_names).
    full_name = fields.Char('Full Name', tracking=True)
    first_name = fields.Char('First Name')
    middle_name = fields.Char('Middle Name')
    last_name = fields.Char('Last Name')
    gender = fields.Selection([
        ('m', 'Male'),
        ('f', 'Female'),
        ('o', 'Other'),
    ], string='Gender')
    birth_date = fields.Date('Date of Birth')
    email = fields.Char('Email Address')
    phone = fields.Char('Phone Number')
    blood_group = fields.Selection([
        ('A+', 'A+ve'),
        ('B+', 'B+ve'),
        ('O+', 'O+ve'),
        ('AB+', 'AB+ve'),
        ('A-', 'A-ve'),
        ('B-', 'B-ve'),
        ('O-', 'O-ve'),
        ('AB-', 'AB-ve'),
    ], string='Blood Group')
    nationality = fields.Many2one('res.country', 'Nationality')
    # Not tracked: the chatter would show the full number.
    aadhaar_number = fields.Char(
        'Aadhaar Number', copy=False, groups=AADHAAR_GROUPS,
        help="The student's 12-digit Aadhaar number. Completing the onboarding copies it to the student: "
             'as verified when the office typed it, waiting for review when it came from the website form.')
    aadhaar_masked = fields.Char('Aadhaar', compute='_compute_aadhaar_masked', compute_sudo=True)
    street = fields.Char('Street')
    street2 = fields.Char('Street2')
    city = fields.Char('City')
    state_id = fields.Many2one('res.country.state', 'State',
                               domain="[('country_id', '=', country_id)]")
    zip = fields.Char('Zip')
    country_id = fields.Many2one('res.country', 'Country')

    # Step 1 - Parents
    father_name = fields.Char("Father's Name")
    father_occupation = fields.Char("Father's Occupation")
    father_phone = fields.Char("Father's Phone")
    father_email = fields.Char("Father's Email")
    father_match_id = fields.Many2one(
        'op.parent', string='Existing Father Record', compute='_compute_parent_matches', compute_sudo=True,
        groups='openeducat_core.group_op_back_office_admin',
        help='A parent with this phone number is already in the system. Completing the onboarding links the '
             'student to this parent. Correct the phone number if it is not the same person.')
    mother_name = fields.Char("Mother's Name")
    mother_occupation = fields.Char("Mother's Occupation")
    mother_phone = fields.Char("Mother's Phone")
    mother_email = fields.Char("Mother's Email")
    mother_match_id = fields.Many2one(
        'op.parent', string='Existing Mother Record', compute='_compute_parent_matches', compute_sudo=True,
        groups='openeducat_core.group_op_back_office_admin',
        help='A parent with this phone number is already in the system. Completing the onboarding links the '
             'student to this parent. Correct the phone number if it is not the same person.')
    other_name = fields.Char("Other Person's Name")
    other_relationship_id = fields.Many2one(
        'op.parent.relationship', "Other Person's Relationship", ondelete='restrict',
        help='What this person is to the student: grandfather, uncle... "Other" when left empty.')
    other_occupation = fields.Char("Other Person's Occupation")
    other_phone = fields.Char("Other Person's Phone")
    other_email = fields.Char("Other Person's Email")
    other_match_id = fields.Many2one(
        'op.parent', string='Existing Record of the Other Person', compute='_compute_parent_matches',
        compute_sudo=True, groups='openeducat_core.group_op_back_office_admin',
        help='A person with this phone number, and the same name or relationship, is already in the system. '
             'Completing the onboarding links the student to this person. Correct the phone number if it is not '
             'the same person.')

    # Step 2 - Academic Details
    admission_number = fields.Char(
        'Admission Number', copy=False, tracking=True, readonly=True)
    admission_date = fields.Date('Admission Date', default=fields.Date.context_today)
    course_id = fields.Many2one('op.course', 'Class', tracking=True)
    batch_id = fields.Many2one('op.batch', 'Section', tracking=True,
                               domain="[('course_id', '=', course_id)]")
    roll_number = fields.Char('Roll Number')
    enrollment_status = fields.Selection([
        ('new_admission', 'New Admission'),
        ('active', 'Active'),
        ('transferred', 'Transferred'),
        ('alumni', 'Alumni'),
        ('dropped', 'Dropped'),
    ], string='Status', default='new_admission', tracking=True)
    parent_id = fields.Many2one(
        'op.parent', 'Parent/Guardian', tracking=True,
        help='Search to link an existing parent, or use "Create and edit..." '
             'to add a new Parent/Guardian.')

    # Step 3 - Upload Documents
    medical_record_ids = fields.Many2many(
        comodel_name='ir.attachment',
        relation='bxi_onboarding_medical_record_rel',
        column1='onboarding_id', column2='attachment_id',
        string='Medical Records')
    birth_certificate_ids = fields.Many2many(
        comodel_name='ir.attachment',
        relation='bxi_onboarding_birth_certificate_rel',
        column1='onboarding_id', column2='attachment_id',
        string='Birth Certificate')
    transfer_certificate_ids = fields.Many2many(
        comodel_name='ir.attachment',
        relation='bxi_onboarding_transfer_certificate_rel',
        column1='onboarding_id', column2='attachment_id',
        string='Transfer Certificate')
    previous_school_certificate_ids = fields.Many2many(
        comodel_name='ir.attachment',
        relation='bxi_onboarding_prev_school_cert_rel',
        column1='onboarding_id', column2='attachment_id',
        string='Previous School Certificate')
    aadhaar_card_ids = fields.Many2many(
        comodel_name='ir.attachment',
        relation='bxi_onboarding_aadhaar_card_rel',
        column1='onboarding_id', column2='attachment_id',
        string='Aadhaar Card')
    previous_marksheet_ids = fields.Many2many(
        comodel_name='ir.attachment',
        relation='bxi_onboarding_marksheet_rel',
        column1='onboarding_id', column2='attachment_id',
        string='Previous School Marksheet')

    # Result
    student_id = fields.Many2one('op.student', 'Student', readonly=True,
                                 copy=False, tracking=True)

    _unique_admission_number = models.Constraint(
        'unique(admission_number)',
        'Admission Number must be unique per onboarding record!')
    _unique_application_key = models.Constraint(
        'unique(application_key)',
        'An application for this child has already been sent.')

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            self._clean_aadhaar_vals(vals)
            if not vals.get('admission_number'):
                vals['admission_number'] = self.env['ir.sequence'].next_by_code(
                    'bxi.student.onboarding.admission') or '/'
            self._sync_names(vals)
        return super().create(vals_list)

    def write(self, vals):
        vals = dict(vals)
        self._clean_aadhaar_vals(vals)
        if any(part in vals for part in NAME_PARTS):
            # The full name follows the parts, which may differ per record.
            for record in self:
                parts = {part: vals[part] if part in vals else record[part] for part in NAME_PARTS}
                super(BxiStudentOnboarding, record).write(dict(vals, full_name=self._join_name(parts)))
            return True
        if 'full_name' in vals and any(record.full_name != vals['full_name'] for record in self):
            # Unchanged: keep the parts, "Mary Ann" may be one first name.
            self._sync_names(vals)
        return super().write(vals)

    @api.model
    def _join_name(self, parts):
        return ' '.join(filter(None, ((parts.get(part) or '').strip() for part in NAME_PARTS))) or False

    @api.model
    def _sync_names(self, vals):
        """Full name from the name parts when one is given, else the parts
        from the full name."""
        if any(vals.get(part) for part in NAME_PARTS):
            vals['full_name'] = self._join_name(vals)
        elif 'full_name' in vals:
            vals.update(zip(NAME_PARTS, split_name(vals['full_name'])))

    # -- Aadhaar number -----------------------------------------------------------

    @api.model
    def _clean_aadhaar_vals(self, vals):
        """Stored as 12 digits, without the spaces or dashes typed."""
        if 'aadhaar_number' in vals:
            vals['aadhaar_number'] = clean_aadhaar(vals['aadhaar_number']) or False

    @api.depends('aadhaar_number')
    def _compute_aadhaar_masked(self):
        for record in self:
            digits = normalize_aadhaar(record.aadhaar_number)
            record.aadhaar_masked = mask_aadhaar(digits[-4:]) if digits else False

    @api.constrains('aadhaar_number')
    def _check_aadhaar_number(self):
        for record in self:
            if record.sudo().aadhaar_number and not normalize_aadhaar(record.sudo().aadhaar_number):
                raise ValidationError(_(
                    'Enter a valid 12-digit Aadhaar number (it cannot start with 0 or 1, and the last digit is a '
                    'check digit).'))

    def _aadhaar_holder(self, number=None):
        """The student, parent or teacher already holding the Aadhaar
        number (`number`, else this onboarding's), other than the student
        this onboarding created; None when nobody does."""
        self.ensure_one()
        digits = normalize_aadhaar(number if number is not None else self.sudo().aadhaar_number)
        if not digits:
            return None
        for holder in self.env['op.student']._bxi_aadhaar_holders(digits):
            if not (holder._name == 'op.student' and holder.id == self.student_id.id):
                return holder
        return None

    def _aadhaar_other_application(self):
        """Another onboarding not completed yet with the same number."""
        self.ensure_one()
        digits = normalize_aadhaar(self.sudo().aadhaar_number)
        if not digits:
            return self.browse()
        return self.sudo().search([('id', '!=', self.id), ('state', '!=', 'done'),
                                   ('aadhaar_number', '=', digits)], limit=1)

    def _copy_identity(self, student):
        """The Aadhaar number and the Aadhaar card files to the student. The
        office alone may read them there; a teacher may complete the
        onboarding, hence sudo."""
        self.ensure_one()
        student = student.sudo()
        number = self.sudo().aadhaar_number
        if number:
            if self.source == 'website':
                student._submit_aadhar(number)  # the family's own: an Identity Reviewer checks it
            else:
                student.write({'aadhar_card': number})  # typed by the school office: verified
        files = self.aadhaar_card_ids.sudo()
        if not files:
            return
        student.bxi_aadhaar_card_ids = [(6, 0, files.ids)]
        if not student.id_document_ids:
            # Also the student's ID proof for review (Account & Security). Own
            # copies: replacing the ID proof deletes the files replaced.
            copies = self.env['ir.attachment'].sudo()
            for file in files:
                copies |= file.copy({'res_model': 'op.student', 'res_id': student.id})
            student.write({
                'id_document_ids': [(6, 0, copies.ids)],
                'id_document_type': 'aadhaar',
                'id_document_status': 'pending',
                'id_document_submitted_at': fields.Datetime.now(),
            })

    @api.onchange(*NAME_PARTS)
    def _onchange_name_parts(self):
        self.full_name = self._join_name({part: self[part] for part in NAME_PARTS})

    @api.onchange('course_id')
    def _onchange_course_id(self):
        self.batch_id = False

    # -- website applications -----------------------------------------------------

    @api.model
    def _application_key(self, first_name, last_name, birth_date, family_phone):
        """What makes two applications the same child's."""
        names = [' '.join((name or '').lower().split()) for name in (first_name, last_name)]
        return '|'.join(names + [fields.Date.to_string(birth_date) or '', phone_digits(family_phone)])

    @api.model
    def _family_phone(self, values):
        """The phone of the first person given: the father's, else the
        mother's, else the other person's. `values` is a dict or a record."""
        phones = [values.get(key) if isinstance(values, dict) else values[key]
                  for key in ('%s_phone' % side for side in PARENT_SIDES)]
        return next(filter(None, phones), '')

    @api.model
    def _find_application(self, key, birth_date):
        """A record of that child, from the website or the office."""
        return self.sudo().search([('birth_date', '=', birth_date)]).filtered(
            lambda r: r._application_key(r.first_name, r.last_name, r.birth_date, r._family_phone(r)) == key)[:1]

    # -- parents ----------------------------------------------------------------

    @api.constrains('other_relationship_id')
    def _check_other_relationship(self):
        for record in self:
            if record._is_own_parent_relationship(record.other_relationship_id):
                raise ValidationError(_(
                    'Enter the father and the mother in their own fields. Choose another relationship for the '
                    'other person.'))

    @api.model
    def _is_own_parent_relationship(self, relationship):
        """Father or Mother, which have their own fields."""
        return (relationship.sudo().name or '').strip().lower() in ('father', 'mother')

    @api.depends('father_phone', 'mother_phone', 'other_phone', 'father_name', 'mother_name', 'other_name',
                 'other_relationship_id', 'student_id')
    def _compute_parent_matches(self):
        for record in self:
            for side in PARENT_SIDES:
                record['%s_match_id' % side] = (
                    record._existing_parent(side) if record['%s_name' % side] and not record.student_id else False)

    def _parent_relationship(self, side):
        if side == 'other' and self.other_relationship_id:
            return self.other_relationship_id.sudo()
        return self.env['op.parent.relationship'].sudo().search(
            [('name', '=ilike', PARENT_SIDES[side][0])], limit=1)

    def _existing_parent(self, side):
        """The parent already in the system with this side's phone number.
        One recorded as the other side's relationship is never taken (a
        couple may share one number). The other person must also have the
        same relationship or the same name: a whole family may share one."""
        Parent = self.env['op.parent'].sudo()
        digits = phone_digits(self['%s_phone' % side])
        if len(digits) < 7:
            return Parent
        relationship_name, gender = PARENT_SIDES[side]
        other_names = {name.lower() for key, (name, _gender) in PARENT_SIDES.items() if key not in (side, 'other')}
        if side == 'other':
            relationship_name = self._parent_relationship(side).name or relationship_name
        found = Parent
        for parent in Parent.search([('mobile', 'ilike', digits[-4:])]):
            if phone_digits(parent.mobile) != digits:
                continue
            relationship = (parent.relationship_id.name or '').strip().lower()
            if relationship == relationship_name.strip().lower():
                return parent
            if side == 'other':
                if self._same_name(parent.name.name, self.other_name):
                    found = found or parent
            elif relationship not in other_names and parent.gender == gender and not found:
                found = parent
        return found

    @api.model
    def _same_name(self, first, second):
        return (first or '').lower().split() == (second or '').lower().split()

    @api.model
    def _email_owner(self, email):
        """The contact already using this email address."""
        email = (email or '').strip().lower()
        if not email:
            return self.env['res.partner']
        return self.env['res.partner'].sudo().with_context(active_test=False).search(
            [('email', 'ilike', email)]).filtered(lambda p: (p.email or '').strip().lower() == email)[:1]

    def _student_email(self):
        """(email, note) for the new student. Each person needs an email of
        their own; families often type one for everybody: it stays with
        the parent."""
        email = (self.email or '').strip()
        family = [self['%s_email' % side] for side in PARENT_SIDES]
        family += [self._existing_parent(side).email for side in PARENT_SIDES if self['%s_name' % side]]
        if email.lower() in [(other or '').strip().lower() for other in family if other]:
            return False, _("The student's email %s is also a parent's: it was kept on the parent only.", email)
        owner = self._email_owner(email)
        if owner:
            raise ValidationError(_(
                'The email %(email)s already belongs to %(name)s. Go back and change or clear the email of the '
                'student.', email=email, name=owner.name))
        return email or False, None

    def _link_parent(self, side, student):
        """Link the student to the father / mother / other person of the
        application: an existing parent with the same phone number, else a
        new one. Returns what the office should know about it, if anything."""
        self.ensure_one()
        name = (self['%s_name' % side] or '').strip()
        if not name:
            return None
        note = None
        phone, email = self['%s_phone' % side], self['%s_email' % side]
        occupation = self['%s_occupation' % side]
        address = {
            'street': self.street, 'street2': self.street2, 'city': self.city, 'zip': self.zip,
            'state_id': self.state_id.id, 'country_id': self.country_id.id,
        }
        relationship_name, gender = PARENT_SIDES[side]
        parent = self._existing_parent(side)
        if side == 'other' and parent and any(
                self['%s_name' % own] and parent == self._existing_parent(own) for own in ('father', 'mother')):
            return _('%s was also entered as the other person: kept once, as the father or mother.', parent.name.name)
        relationship = self._parent_relationship(side) or self.env['op.parent.relationship'].sudo().create(
            {'name': relationship_name})
        if side == 'other' and parent and not self.other_relationship_id \
                and not self._is_own_parent_relationship(parent.relationship_id):
            relationship = parent.relationship_id  # nothing better was chosen
        if not parent:
            owner = self._email_owner(email)
            if owner:
                note = _('The email %(email)s of %(name)s already belongs to %(owner)s: it was not saved for this '
                         'parent.', email=email, name=name, owner=owner.name)
                email = False
            partner = self.env['res.partner'].sudo().create(dict(
                address, name=name, phone=phone, email=email, function=occupation, is_parent=True))
            self.env['op.parent'].sudo().create(dict(
                address, name=partner.id, mobile=phone, email=email, gender=gender,
                relationship_id=relationship.id, student_ids=[(6, 0, student.ids)]))
            return note
        # Only blanks are filled in: the office's details win. Never the
        # email from the website form - login codes are sent to it.
        if student not in parent.student_ids:
            parent.write({'student_ids': [(4, student.id)]})
        if hasattr(parent, '_bxi_set_relationship'):
            parent._bxi_set_relationship(student, relationship)
        if not (parent.street or parent.city or parent.zip):
            parent.write(address)
        if occupation and not parent.name.function:
            parent.name.function = occupation
        if email and self.source == 'office' and not parent.email and not self._email_owner(email):
            parent.email = email
        return _('Linked to %(name)s, already in the system with this phone number (%(relationship)s).',
                 name=parent.name.name, relationship=relationship.name)

    def _step_fields(self, step):
        """{field: label} that must be filled to leave `step`."""
        if step == 'basic_info':
            return {
                'full_name': _('Student Name'),
                'gender': _('Gender'),
                'birth_date': _('Date of Birth'),
            }
        if step == 'academic_info':
            return {
                'admission_number': _('Admission Number'),
                'admission_date': _('Admission Date'),
                'course_id': _('Class'),
                'enrollment_status': _('Status'),
            }
        return {}

    def _missing_fields(self):
        """[(field, label, step)] still empty that completing needs: those of
        every step, also one already passed and cleared afterwards."""
        self.ensure_one()
        return [(fname, label, step) for step in STEP_ORDER
                for fname, label in self._step_fields(step).items() if not self[fname]]

    def _check_required(self, fields_map):
        missing = [label for fname, label in fields_map.items() if not self[fname]]
        if missing:
            raise ValidationError(_(
                'Please fill in the following required field(s): %s'
            ) % ', '.join(missing))

    def _check_not_done(self):
        if self.state == 'done' or self.student_id:
            raise ValidationError(_('This onboarding is already completed.'))

    def action_next(self):
        self.ensure_one()
        self._check_not_done()
        if self.state in ('basic_info', 'academic_info'):
            self._check_required(self._step_fields(self.state))
            self.state = STEP_ORDER[STEP_ORDER.index(self.state) + 1]

    def action_back(self):
        self.ensure_one()
        # The student exists: going back would let it be completed again.
        self._check_not_done()
        index = STEP_ORDER.index(self.state)
        if index > 0:
            self.state = STEP_ORDER[index - 1]

    def _get_student_vals(self):
        self.ensure_one()
        first_name, middle_name, last_name = (self[part] or '' for part in NAME_PARTS)
        vals = {
            'first_name': first_name,
            'middle_name': middle_name,
            'last_name': last_name,
            'gender': self.gender,
            'birth_date': self.birth_date,
            'email': self.email,
            'phone': self.phone,
            'blood_group': self.blood_group,
            'nationality': self.nationality.id,
            'street': self.street,
            'street2': self.street2,
            'city': self.city,
            'state_id': self.state_id.id,
            'zip': self.zip,
            'country_id': self.country_id.id,
            'image_1920': self.image_1920,
            'gr_no': self.admission_number,
            'admission_date': self.admission_date,
            'enrollment_status': self.enrollment_status,
            'course_detail_ids': [(0, 0, {
                'course_id': self.course_id.id,
                'batch_id': self.batch_id.id,
                'roll_number': self.roll_number,
            })],
            'medical_record_ids': [(6, 0, self.medical_record_ids.ids)],
            'birth_certificate_ids': [(6, 0, self.birth_certificate_ids.ids)],
            'transfer_certificate_ids': [(6, 0, self.transfer_certificate_ids.ids)],
            'previous_school_certificate_ids':
                [(6, 0, self.previous_school_certificate_ids.ids)],
            'bxi_marksheet_ids': [(6, 0, self.previous_marksheet_ids.ids)],
        }
        if self.parent_id:
            vals['parent_ids'] = [(6, 0, [self.parent_id.id])]
        return vals

    def action_complete_onboarding(self):
        self.ensure_one()
        self._check_not_done()
        # From any step: what the steps ask for is checked here all at once.
        self._check_required({fname: label for fname, label, _step in self._missing_fields()})
        if self._aadhaar_holder():
            raise ValidationError(_(
                'The Aadhaar number %s is already registered to another person. Correct or clear it before '
                'completing.', self.aadhaar_masked))
        email, note = self._student_email()
        student = self.env['op.student'].create(dict(self._get_student_vals(), email=email))
        notes = [note]
        self._copy_identity(student)
        notes += [self._link_parent(side, student) for side in PARENT_SIDES]
        self.student_id = student
        self.state = 'done'
        self.review_note = False
        for text in filter(None, notes):
            self.message_post(body=text)

    def _website_review_reasons(self):
        """What a person must look at before this website application can
        become a student: a phone number already in the system under
        another name (linking it would show the child in that family's
        app), or an email used by somebody else."""
        self.ensure_one()
        reasons = []
        for side, (label, _gender) in PARENT_SIDES.items():
            name = self['%s_name' % side]
            parent = self._existing_parent(side) if name else False
            if parent and not self._same_name(parent.name.name, name):
                reasons.append(_(
                    '%(person)s: the phone number %(phone)s is already %(parent)s\'s in the system, under another '
                    'name. Check it is the same person before completing (they will be linked).',
                    person=self._parent_relationship(side).name if side == 'other' else label,
                    phone=self['%s_phone' % side], parent=parent.name.name))
        try:
            self._student_email()
        except ValidationError as exc:
            reasons.append(exc.args[0])
        if self._aadhaar_holder():
            reasons.append(_(
                'The Aadhaar number %s is already registered to another person. Check it with the family before '
                'completing.', self.aadhaar_masked))
        other = self._aadhaar_other_application()
        if other:
            reasons.append(_('Application %(number)s (%(name)s) has the same Aadhaar number %(aadhaar)s.',
                             number=other.admission_number, name=other.full_name, aadhaar=self.aadhaar_masked))
        return reasons

    def _auto_admit(self):
        """A website application: create the student now, unless something
        needs the office or the school switched it off. Otherwise it waits
        on the Upload Documents step, with the reason in review_note.
        Returns True when admitted."""
        self.ensure_one()
        if not (self.company_id or self.env.company).bxi_onboarding_auto_admit:
            return False
        reasons = self._website_review_reasons()
        if not reasons:
            try:
                with self.env.cr.savepoint():
                    self.action_complete_onboarding()
                self.message_post(body=_('Admitted automatically from the website admission form.'))
                return True
            except (UserError, ValidationError) as exc:
                reasons = [exc.args[0] if exc.args else str(exc)]
            except Exception as exc:  # the family's form is kept whatever happens
                _logger.exception('Onboarding %s: automatic admission failed', self.id)
                reasons = [_('Could not be admitted automatically: %s', exc)]
            self.env.invalidate_all()
        note = '\n'.join(reasons)
        self.write({'state': 'documents', 'review_note': note})
        self.message_post(body=_('Not admitted automatically, the office must check it: %s', note))
        return False

    def action_view_student(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': _('Student'),
            'res_model': 'op.student',
            'view_mode': 'form',
            'res_id': self.student_id.id,
            'target': 'current',
        }
