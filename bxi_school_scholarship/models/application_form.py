# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""The application form of a scholarship program, as the student app shows
it: Personal Information, Academic Information, Required Documents (slots
the program sets), the essay, and the program's own questions grouped in
sections (e.g. a Project Proposal). Each section reports what is still
missing; together they make the application's progress."""
from odoo import _, api, fields, models
from odoo.exceptions import ValidationError

from .student_scholarship_application import DOCUMENT_TYPES

# File type key -> the content types it covers (read from the bytes).
FILE_TYPES = {
    'pdf': ('application/pdf',),
    'doc': ('application/msword',),
    'docx': ('application/vnd.openxmlformats-officedocument.wordprocessingml.document',),
    'jpg': ('image/jpeg',),
    'png': ('image/png',),
}
QUESTION_TYPES = [
    ('char', 'Short Text'),
    ('text', 'Long Text'),
    ('select', 'Choice'),
    ('number', 'Number'),
    ('money', 'Amount'),
    ('date', 'Date'),
    ('file', 'File Upload'),
]
RESULT_SCALES = [('percent', 'Percentage'), ('cgpa10', 'CGPA (out of 10)'), ('gpa4', 'GPA (out of 4)')]
RESULT_MAX = {'percent': 100.0, 'cgpa10': 10.0, 'gpa4': 4.0}
# (field, label, required, kind) of the two fixed sections, in screen order.
PERSONAL_FIELDS = (
    ('applicant_first_name', 'First Name', True, 'char'),
    ('applicant_last_name', 'Last Name', True, 'char'),
    ('applicant_email', 'Email Address', True, 'email'),
    ('applicant_phone', 'Phone Number', True, 'phone'),
    ('applicant_birth_date', 'Date of Birth', True, 'date'),
    ('applicant_address', 'Full Address', True, 'text'),
)
ACADEMIC_FIELDS = (
    ('acad_school', 'Current School', True, 'char'),
    ('acad_stream', 'Stream / Field of Study', False, 'char'),
    ('acad_class', 'Current Class', True, 'char'),
    ('acad_passing_year', 'Expected Passing Year', True, 'char'),
    ('acad_result', 'Last Result', True, 'number'),
    ('acad_result_scale', 'Result Scale', True, 'select'),
    ('acad_test_score', 'Entrance / Olympiad Score', False, 'char'),
    ('acad_achievements', 'Achievements & Honors', False, 'text'),
)
PROJECT_PROPOSAL = 'Project Proposal'


def word_count(text):
    return len((text or '').split())


def _file_type_keys(value):
    return [key.strip().lower() for key in (value or '').split(',') if key.strip()]


def _check_file_types(records, field):
    for record in records:
        keys = _file_type_keys(record[field])
        unknown = set(keys) - set(FILE_TYPES)
        if not keys or unknown:
            raise ValidationError(_('File types must be a comma-separated list of: %s.', ', '.join(FILE_TYPES)))


class ScholarshipDocumentRequirement(models.Model):
    """A document slot of the program: "Official Transcript", "Letter of
    Recommendation #1"... The family fills each one."""
    _name = 'bxi.scholarship.document.requirement'
    _description = 'Scholarship Required Document'
    _order = 'sequence, id'

    program_id = fields.Many2one('bxi.scholarship.program', required=True, ondelete='cascade', index=True)
    sequence = fields.Integer(default=10)
    name = fields.Char(required=True)
    description = fields.Char(help='The line under the name, e.g. "From academic advisor or professor".')
    required = fields.Boolean(default=True)
    file_types = fields.Char(default='pdf,doc,docx', required=True,
                             help='Accepted types, comma separated: pdf, doc, docx, jpg, png.')
    max_mb = fields.Integer('Max Size (MB)', default=10, required=True)
    max_files = fields.Integer(default=1, required=True)
    legacy_doc_type = fields.Selection(
        [(key, label) for key, (label, _field) in DOCUMENT_TYPES.items() if key != 'other'],
        string='Office Tick Box', help='The "submitted" box of the scholarship this slot ticks.')

    @api.constrains('file_types', 'max_mb', 'max_files')
    def _check_limits(self):
        _check_file_types(self, 'file_types')
        for slot in self:
            if not 1 <= slot.max_mb <= 50 or not 1 <= slot.max_files <= 10:
                raise ValidationError(_('A slot takes 1 to 10 files of 1 to 50 MB.'))

    def unlink(self):
        # A legacy slot removed: its "The Family Must Provide" box goes off too.
        flags = {'income_certificate': 'requires_income_certificate', 'marksheet': 'requires_marksheet',
                 'recommendation': 'requires_recommendation'}
        clear = [(slot.program_id, flags[slot.legacy_doc_type]) for slot in self if slot.legacy_doc_type]
        res = super().unlink()
        for program, field in clear:
            if program.exists() and program[field] and not program.document_requirement_ids.filtered(
                    lambda s: flags.get(s.legacy_doc_type) == field):
                program.with_context(bxi_no_slot_sync=True)[field] = False
        return res


class ScholarshipQuestion(models.Model):
    """A question of the program's own, shown in a section of the form
    (e.g. Project Proposal > Project Summary, 200-300 words)."""
    _name = 'bxi.scholarship.question'
    _description = 'Scholarship Application Question'
    _order = 'section_sequence, sequence, id'

    program_id = fields.Many2one('bxi.scholarship.program', required=True, ondelete='cascade', index=True)
    section = fields.Char(required=True, default='Additional Questions',
                          help='Questions with the same section are shown together, under this title.')
    section_sequence = fields.Integer(default=10, help='Order of the section on the form.')
    sequence = fields.Integer(default=10)
    name = fields.Char('Question', required=True)
    question_type = fields.Selection(QUESTION_TYPES, string='Type', required=True, default='char')
    required = fields.Boolean(default=True)
    help_text = fields.Char(help='Shown under the field.')
    placeholder = fields.Char()
    min_words = fields.Integer(help='Checked when the application is submitted; 0 = none.')
    max_words = fields.Integer(help='0 = none.')
    option_ids = fields.One2many('bxi.scholarship.question.option', 'question_id', string='Choices', copy=True)
    file_types = fields.Char(default='pdf,jpg,png', help='For file questions: pdf, doc, docx, jpg, png.')
    max_mb = fields.Integer('Max Size (MB)', default=25)
    max_files = fields.Integer(default=5)
    active = fields.Boolean(default=True)

    @api.constrains('question_type', 'min_words', 'max_words', 'file_types', 'max_mb', 'max_files')
    def _check_settings(self):
        for question in self:
            if question.min_words < 0 or question.max_words < 0 or (
                    question.max_words and question.min_words > question.max_words):
                raise ValidationError(_('%s: the word limits do not fit.', question.name))
            if question.question_type == 'file':
                _check_file_types(question, 'file_types')
                if not 1 <= question.max_mb <= 50 or not 1 <= question.max_files <= 10:
                    raise ValidationError(_('%s: 1 to 10 files of 1 to 50 MB.', question.name))


class ScholarshipQuestionOption(models.Model):
    _name = 'bxi.scholarship.question.option'
    _description = 'Scholarship Question Choice'
    _order = 'sequence, id'

    question_id = fields.Many2one('bxi.scholarship.question', required=True, ondelete='cascade', index=True)
    sequence = fields.Integer(default=10)
    name = fields.Char(required=True)


class StudentScholarshipAnswer(models.Model):
    _name = 'bxi.student.scholarship.answer'
    _description = 'Scholarship Application Answer'
    _order = 'question_sequence, id'

    scholarship_id = fields.Many2one('bxi.student.scholarship', required=True, ondelete='cascade', index=True)
    question_id = fields.Many2one('bxi.scholarship.question', required=True, ondelete='cascade', index=True)
    question_sequence = fields.Integer(related='question_id.sequence', store=True)
    section = fields.Char(related='question_id.section')
    value_text = fields.Text('Answer')
    value_number = fields.Float()
    value_date = fields.Date()
    option_id = fields.Many2one('bxi.scholarship.question.option', ondelete='set null')
    attachment_ids = fields.Many2many('ir.attachment', 'bxi_scholarship_answer_attachment_rel', 'answer_id',
                                      'attachment_id', string='Files')
    display_value = fields.Char('Value', compute='_compute_display_value')

    _unique_answer = models.UniqueIndex('(scholarship_id, question_id)', 'One answer per question.')

    @api.depends('value_text', 'value_number', 'value_date', 'option_id', 'attachment_ids')
    def _compute_display_value(self):
        for answer in self:
            kind = answer.question_id.question_type
            if kind == 'select':
                value = answer.option_id.name
            elif kind == 'date':
                value = fields.Date.to_string(answer.value_date)
            elif kind == 'file':
                value = ', '.join(answer.attachment_ids.mapped('name'))
            else:
                value = answer.value_text
            answer.display_value = (value or '')[:200]

    def _has_value(self):
        self.ensure_one()
        kind = self.question_id.question_type
        if kind == 'select':
            return bool(self.option_id)
        if kind == 'date':
            return bool(self.value_date)
        if kind == 'file':
            return bool(self.attachment_ids)
        # Numbers keep their text too, so that 0 counts as an answer.
        return bool((self.value_text or '').strip())

    def unlink(self):
        attachments = self.attachment_ids.sudo()
        res = super().unlink()
        attachments.exists().unlink()
        return res


class ScholarshipProgram(models.Model):
    _inherit = 'bxi.scholarship.program'

    form_personal = fields.Boolean('Ask Personal Information', default=True)
    form_academic = fields.Boolean('Ask Academic Information', default=True)
    document_rules = fields.Text(
        'Document Requirements', help='One rule per line, shown in the app under the documents, e.g. "Letters '
                                      'of recommendation must be on official letterhead". Empty = the file '
                                      'types and sizes of the slots.')
    document_requirement_ids = fields.One2many('bxi.scholarship.document.requirement', 'program_id',
                                               string='Required Documents', copy=True)
    question_ids = fields.One2many('bxi.scholarship.question', 'program_id', string='Questions', copy=True)

    @api.model_create_multi
    def create(self, vals_list):
        programs = super().create(vals_list)
        programs._sync_legacy_slots()
        return programs

    def write(self, vals):
        res = super().write(vals)
        if not self.env.context.get('bxi_no_slot_sync') and {
                'requires_income_certificate', 'requires_marksheet', 'requires_recommendation'} & set(vals):
            self._sync_legacy_slots()
        return res

    def _sync_legacy_slots(self):
        """The "The Family Must Provide" boxes and the document slots agree:
        a box ticked adds its slot, unticked removes it."""
        Slot = self.env['bxi.scholarship.document.requirement'].sudo()
        for program in self:
            for key, flag in (('income_certificate', 'requires_income_certificate'),
                              ('marksheet', 'requires_marksheet'), ('recommendation', 'requires_recommendation')):
                slot = program.document_requirement_ids.filtered(lambda s: s.legacy_doc_type == key)
                if program[flag] and not slot:
                    Slot.create({'program_id': program.id, 'name': DOCUMENT_TYPES[key][0], 'legacy_doc_type': key,
                                 'file_types': 'pdf,jpg,png', 'max_mb': 5, 'max_files': 3,
                                 'sequence': len(program.document_requirement_ids) * 10 + 10})
                elif not program[flag] and slot:
                    slot.with_context(bxi_no_slot_sync=True).unlink()

    def action_add_project_proposal(self):
        """The Project Proposal questions of the app's design."""
        Question = self.env['bxi.scholarship.question']
        for program in self:
            if program.question_ids.filtered(lambda q: q.section == PROJECT_PROPOSAL):
                continue
            rows = [
                (_('Project Title'), 'char', True, _('Provide a clear and concise title for your project'),
                 _('Enter your project title'), 0, 0, []),
                (_('Project Category'), 'select', True, False, _('Select a category'), 0, 0,
                 [_('Technology & Software'), _('Science & Research'), _('Environment & Sustainability'),
                  _('Health & Wellbeing'), _('Social Impact'), _('Education'), _('Arts & Design'), _('Other')]),
                (_('Project Summary'), 'text', True, _("Describe what your project aims to achieve and why it's "
                                                       "important"),
                 _('Provide a brief overview of your project (200-300 words)'), 200, 300, []),
                (_('Problem Statement'), 'text', True, _('Clearly define the problem your project will solve'),
                 _('What problem does your project address? (300-500 words)'), 300, 500, []),
                (_('Proposed Solution'), 'text', True, _('Explain your methodology, technologies, and '
                                                         'implementation plan'),
                 _('Describe your proposed solution and approach (500-800 words)'), 500, 800, []),
                (_('Expected Impact'), 'text', True, _('Describe the potential benefits and outcomes of your '
                                                       'project'),
                 _('What impact will your project have? (200-400 words)'), 200, 400, []),
                (_('Project Timeline'), 'select', True, False, _('Select duration'), 0, 0,
                 [_('1 month'), _('3 months'), _('6 months'), _('9 months'), _('12 months')]),
                (_('Estimated Budget'), 'money', True, False, '0.00', 0, 0, []),
                (_('Technologies & Tools'), 'char', True, _('List the main technologies and tools you will use'),
                 _('e.g. Python, TensorFlow, React, AWS'), 0, 0, []),
                (_('Team Members'), 'text', False, False, _('List team members and their roles'), 0, 0, []),
                (_('Supporting Materials'), 'file', False, False,
                 _('Upload diagrams, mockups, or research papers'), 0, 0, []),
            ]
            Question.create([{
                'program_id': program.id, 'section': PROJECT_PROPOSAL, 'section_sequence': 50,
                'sequence': (index + 1) * 10, 'name': name, 'question_type': kind, 'required': required,
                'help_text': help_text or False, 'placeholder': placeholder or False,
                'min_words': min_words, 'max_words': max_words,
                'option_ids': [(0, 0, {'name': option, 'sequence': n}) for n, option in enumerate(options)],
            } for index, (name, kind, required, help_text, placeholder, min_words, max_words, options)
                in enumerate(rows)])
        return True

    def _question_sections(self):
        """[(title, questions)] in form order."""
        self.ensure_one()
        sections = {}
        for question in self.question_ids.filtered('active'):
            sections.setdefault(question.section, self.env['bxi.scholarship.question'])
            sections[question.section] |= question
        return list(sections.items())


class StudentScholarship(models.Model):
    _inherit = 'bxi.student.scholarship'

    # Personal Information: a copy kept with the application; the
    # student's record is not changed by it.
    applicant_first_name = fields.Char('First Name', copy=False)
    applicant_last_name = fields.Char('Last Name', copy=False)
    applicant_email = fields.Char('Email Address', copy=False)
    applicant_phone = fields.Char('Phone Number', copy=False)
    applicant_birth_date = fields.Date('Date of Birth', copy=False)
    applicant_address = fields.Text('Full Address', copy=False)
    # Academic Information
    acad_school = fields.Char('Current School', copy=False)
    acad_stream = fields.Char('Stream / Field of Study', copy=False)
    acad_class = fields.Char('Current Class', copy=False)
    acad_passing_year = fields.Char('Expected Passing Year', copy=False)
    acad_result = fields.Float('Last Result', copy=False)
    acad_result_scale = fields.Selection(RESULT_SCALES, string='Result Scale', default='percent', copy=False)
    acad_test_score = fields.Char('Entrance / Olympiad Score', copy=False)
    acad_achievements = fields.Text('Achievements & Honors', copy=False)
    answer_ids = fields.One2many('bxi.student.scholarship.answer', 'scholarship_id', string='Answers', copy=False)

    @api.depends('approval_status', 'essay', 'application_document_ids.doc_type', 'program_id',
                 'income_certificate_submitted', 'academic_marksheet_submitted', 'recommendation_letter_submitted',
                 'applicant_first_name', 'applicant_last_name', 'applicant_email', 'applicant_phone',
                 'applicant_birth_date', 'applicant_address', 'acad_school', 'acad_class', 'acad_passing_year',
                 'acad_result', 'acad_result_scale', 'answer_ids.value_text', 'answer_ids.option_id',
                 'answer_ids.value_date', 'answer_ids.attachment_ids', 'application_document_ids.requirement_id')
    def _compute_progress(self):
        return super()._compute_progress()

    def _bxi_prefill_form(self):
        """Personal and academic details from the student's records, when
        the application starts."""
        for scholarship in self:
            student = scholarship.student_id.sudo()
            partner = student.partner_id
            address = ', '.join(filter(None, [partner.street, partner.street2, partner.city,
                                              partner.state_id.name, partner.zip, partner.country_id.name]))
            enrollment = student.course_detail_ids.filtered(lambda line: line.state == 'running')[:1]
            vals = {
                'applicant_first_name': ' '.join(filter(None, [student.first_name, student.middle_name])) or False,
                'applicant_last_name': student.last_name or False,
                'applicant_email': student.email or partner.email or False,
                'applicant_phone': student.phone or ('mobile' in student._fields and student.mobile)
                or partner.phone or False,
                'applicant_birth_date': student.birth_date or False,
                'applicant_address': address or False,
                'acad_school': (scholarship.company_id or self.env.company).name,
                'acad_class': ' - '.join(filter(None, [enrollment.course_id.name, enrollment.batch_id.name]))
                or False,
            }
            if 'op.marksheet.line' in self.env:
                last = self.env['op.marksheet.line'].sudo().search(
                    [('student_id', '=', student.id)], order='id desc', limit=1)
                if last.percentage:
                    vals.update(acad_result=round(last.percentage, 2), acad_result_scale='percent')
            scholarship.write({key: value for key, value in vals.items() if value and not scholarship[key]})

    # -- the form's sections ----------------------------------------------------

    def _form_sections(self):
        """[{key, title, items: [(key, label, done)]}] of the program's form,
        in order. `done` says whether the family has given that item."""
        self.ensure_one()
        program = self.program_id
        sections = []
        if not program:
            return sections
        if program.form_personal:
            sections.append({'key': 'personal', 'title': _('Personal Information'), 'items': [
                ('personal:%s' % field, _('Fill in %s', label), bool(self._form_value(field)))
                for field, label, required, _kind in PERSONAL_FIELDS if required]})
        if program.form_academic:
            sections.append({'key': 'academic', 'title': _('Academic Information'), 'items': [
                ('academic:%s' % field, _('Fill in %s', label), bool(self._form_value(field)))
                for field, label, required, _kind in ACADEMIC_FIELDS if required]})
        if program.requires_essay:
            sections.append({'key': 'essay', 'title': _('Essay / Statement'),
                             'items': [('essay', _('Submit essay'), bool((self.essay or '').strip()))]})
        slots = program.document_requirement_ids
        legacy = [] if slots else program._required_document_types()
        if slots or legacy:
            have = set(self.application_document_ids.mapped('doc_type'))
            # A slot of the older form keeps its key and label (the app's next step).
            items = [(
                slot.legacy_doc_type or 'document:%s' % slot.id,
                _('Upload %s', DOCUMENT_TYPES[slot.legacy_doc_type][0].lower() if slot.legacy_doc_type else slot.name),
                bool(self.application_document_ids.filtered(lambda d, s=slot: d.requirement_id == s))
                or bool(slot.legacy_doc_type and (slot.legacy_doc_type in have
                                                  or self[DOCUMENT_TYPES[slot.legacy_doc_type][1]])),
            ) for slot in slots if slot.required]
            # The office may have ticked a paper copy instead.
            items += [(key, _('Upload %s', DOCUMENT_TYPES[key][0].lower()),
                       key in have or bool(self[DOCUMENT_TYPES[key][1]])) for key in legacy]
            sections.append({'key': 'documents', 'title': _('Required Documents'), 'items': items})
        answers = {answer.question_id: answer for answer in self.answer_ids}
        for index, (title, questions) in enumerate(program._question_sections()):
            items = []
            for question in questions.filtered('required'):
                answer = answers.get(question)
                done = bool(answer and answer._has_value())
                label = _('Answer: %s', question.name)
                if done and question.question_type == 'text' and question.min_words and \
                        word_count(answer.value_text) < question.min_words:
                    done, label = False, _('%(question)s: at least %(words)s words',
                                           question=question.name, words=question.min_words)
                items.append(('question:%s' % question.id, label, done))
            sections.append({'key': 'questions-%s' % (index + 1), 'title': title, 'items': items,
                             'questions': questions})
        return sections

    def _form_value(self, field):
        value = self[field]
        if field == 'acad_result':
            return value > 0
        return value.strip() if isinstance(value, str) else value

    def _required_items(self):
        self.ensure_one()
        return [(key, label) for section in self._form_sections() for key, label, _done in section['items']]

    def _missing_items(self):
        self.ensure_one()
        return [(key, label) for section in self._form_sections() for key, label, done in section['items']
                if not done]

    def unlink(self):
        self.answer_ids.unlink()
        return super().unlink()


class StudentScholarshipDocument(models.Model):
    _inherit = 'bxi.student.scholarship.document'

    requirement_id = fields.Many2one('bxi.scholarship.document.requirement', string='Slot', ondelete='set null',
                                     index=True)


def file_type_of(mimetype):
    """The FILE_TYPES key of a content type, or None."""
    return next((key for key, types in FILE_TYPES.items() if mimetype in types), None)


def accepted_types(value):
    return _file_type_keys(value)

