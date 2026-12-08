# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""Student onboarding: the public admission form of the school website
(/onboarding/apply and its dropdown lists) and the office's own steps.

The public form only ever creates an application. It returns nothing but
the new application number, and what was uploaded can be opened by staff
alone."""
import base64
import binascii
import re

import psycopg2.errors

from odoo import SUPERUSER_ID, fields, http
from odoo.http import request
from odoo.tools import email_normalize
from odoo.tools.mimetypes import guess_mimetype

from odoo.addons.bxi_api.controllers.auth import (
    api_error, api_file_response, api_response, call_action, parse_int, rate_limit, require_auth,
)
from odoo.addons.bxi_student_onboarding.models.student_onboarding import PARENT_SIDES

from .academic import _screen_date
from .common import check_selection, date_str, parse_pagination, ref, resolve_record
from .people_account import PeopleError, parse_aadhaar, transaction
from .people_fields import apply_document_sets

ADMIN_GROUP = 'openeducat_core.group_op_back_office_admin'
FACULTY_GROUP = 'openeducat_core.group_op_faculty'

MAX_FILE_MB = 5
MAX_FILE_BYTES = MAX_FILE_MB * 1024 * 1024
MAX_FILES = 3  # per document: front and back, several pages
FILE_TYPES = {'application/pdf': 'pdf', 'image/jpeg': 'jpg', 'image/png': 'png'}

# document name in the API -> field
DOCUMENTS = {
    'aadhaar_card': 'aadhaar_card_ids',
    'birth_certificate': 'birth_certificate_ids',
    'marksheet': 'previous_marksheet_ids',
    'transfer_certificate': 'transfer_certificate_ids',
    'previous_school_certificate': 'previous_school_certificate_ids',
    'medical_record': 'medical_record_ids',
}
# What the website form asks for. The last two are skipped for a class
# with "TC and Marksheet Optional" (nobody has them for Nursery).
FORM_DOCUMENTS = ('aadhaar_card', 'birth_certificate', 'marksheet', 'transfer_certificate')
PREVIOUS_SCHOOL_DOCUMENTS = ('marksheet', 'transfer_certificate')
DOCUMENT_LABELS = {
    'aadhaar_card': 'Aadhaar Card', 'birth_certificate': 'Birth Certificate',
    'marksheet': 'Previous School Marksheet', 'transfer_certificate': 'TC of Last School',
    'previous_school_certificate': 'Previous School Certificate', 'medical_record': 'Medical Record',
}

# Plain text -> longest value accepted.
TEXT_FIELDS = {
    'first_name': 64, 'middle_name': 64, 'last_name': 64, 'full_name': 200,
    'street': 200, 'street2': 200, 'city': 100, 'zip': 12,
    'father_name': 128, 'father_occupation': 100, 'mother_name': 128, 'mother_occupation': 100,
    'other_name': 128, 'other_occupation': 100,
}
OFFICE_TEXT_FIELDS = {'admission_number': 64, 'roll_number': 32}
EMAIL_FIELDS = ('email', 'father_email', 'mother_email', 'other_email')
PHONE_FIELDS = ('phone', 'father_phone', 'mother_phone', 'other_phone')
SELECTION_FIELDS = ('gender', 'blood_group')
RECORD_FIELDS = {'course_id': 'op.course', 'state_id': 'res.country.state', 'country_id': 'res.country',
                 'other_relationship_id': 'op.parent.relationship'}
OFFICE_RECORD_FIELDS = {'batch_id': 'op.batch', 'parent_id': 'op.parent', 'nationality': 'res.country'}
# Other names the same value may be sent under.
ALIASES = {'class_id': 'course_id', 'section_id': 'batch_id'}

# The starred fields of the website form, in the order it shows them.
FORM_REQUIRED = (
    'first_name', 'last_name', 'gender', 'birth_date', 'class_id',
    'street', 'city', 'zip', 'state_id', 'country_id',
)


def _person_fields(side):
    """The fields of the father, the mother or the other person, in the
    order of the form."""
    return ['%s_name' % side] + (['other_relationship_id'] if side == 'other' else []) + [
        '%s_%s' % (side, name) for name in ('occupation', 'phone', 'email')]


# Father, mother, other person: at least one of the three, and each one
# given with at least these two.
PERSON_REQUIRED = ('name', 'phone')
FORM_FIELDS = (set(FORM_REQUIRED) | {'middle_name', 'email', 'phone', 'blood_group', 'street2', 'aadhaar_number'}
               | {key for side in PARENT_SIDES for key in _person_fields(side)})


def _is_onboarding_admin(user):
    return user.has_group(ADMIN_GROUP)


def _can_manage_onboarding(user):
    return _is_onboarding_admin(user) or user.has_group(FACULTY_GROUP)


def _tell_office(record, admitted):
    """Inbox entry and push for the office about a website application."""
    env = request.env
    group = env.ref(ADMIN_GROUP, raise_if_not_found=False)
    users = group.sudo().all_user_ids.filtered(lambda u: u.active and not u.share) if group else env['res.users']
    if admitted:
        title = 'New admission: %s' % record.full_name
        body = '%s, %s, admitted from the website form (admission no. %s).' % (
            record.full_name, record.course_id.name, record.admission_number)
    else:
        title = 'Admission to check: %s' % record.full_name
        body = record.review_note or 'Waiting for the office: complete it after checking the details.'
    env['bxi.notification'].sudo()._notify(users, title, body, category='admission', record=record)


# -- reading what was sent --------------------------------------------------------


def _invalid(key, message):
    return api_error(message, status=400, code='invalid_%s' % key)


def _label(key):
    return request.env['bxi.student.onboarding']._fields[ALIASES.get(key, key)].string


def _blank(value):
    return value in (None, False) or (isinstance(value, str) and not value.strip())


def _read_body():
    """(payload, uploads, error): a form (uploads = {field name: [{name,
    content}]}) or JSON (uploads = None)."""
    httprequest = request.httprequest
    if httprequest.mimetype in ('multipart/form-data', 'application/x-www-form-urlencoded'):
        uploads = {}
        for key in httprequest.files:
            for storage in httprequest.files.getlist(key):
                # A file input left empty arrives without a name.
                if storage.filename:
                    uploads.setdefault(key, []).append(
                        {'name': storage.filename, 'content': storage.read(MAX_FILE_BYTES + 1)})
        return httprequest.form.to_dict(), uploads, None
    if not httprequest.get_data():
        return {}, None, None
    try:
        payload = request.get_json_data()
    except ValueError:
        payload = None
    if not isinstance(payload, dict):
        return None, None, api_error('Send a JSON object or multipart/form-data.', status=400, code='invalid_body')
    return payload, None, None


def _base64_file(entry, key):
    """({name, content}, error) from a base64 string (or data: URL), or
    {"filename", "data"}."""
    name = None
    if isinstance(entry, dict):
        name = entry.get('filename') or entry.get('name')
        entry = entry.get('data') or entry.get('file')
    if not isinstance(entry, str) or not entry:
        return None, _invalid(key, '%s must be a base64 file.' % key)
    if entry.startswith('data:') and ';base64,' in entry:
        entry = entry.split(';base64,', 1)[1]
    try:
        content = base64.b64decode(''.join(entry.split()), validate=True)
    except (binascii.Error, ValueError):
        return None, _invalid(key, '%s must be a base64 file.' % key)
    return {'name': name if isinstance(name, str) else None, 'content': content}, None


def _check_file(file, key, label, types=tuple(FILE_TYPES)):
    """({name, content, mimetype}, error). The type is read from the file
    itself, not from its name."""
    content = file['content']
    if not content:
        return None, _invalid(key, '%s: the file is empty.' % label)
    if len(content) > MAX_FILE_BYTES:
        return None, api_error('%s: each file must be %s MB or smaller.' % (label, MAX_FILE_MB), status=413,
                               code='file_too_large')
    mimetype = guess_mimetype(content)
    if mimetype not in types:
        return None, api_error('%s must be a %s file.' % (label, ', '.join(FILE_TYPES[t].upper() for t in types)),
                               status=400, code='invalid_file_type')
    extension = FILE_TYPES[mimetype]
    name = re.split(r'[\\/]', (file['name'] or '').replace('\x00', ''))[-1].strip()[-100:] or key
    if not re.search(r'\.(jpe?g)$' if extension == 'jpg' else r'\.%s$' % extension, name, re.I):
        name = '%s.%s' % (name, extension)
    return {'name': name, 'content': content, 'mimetype': mimetype}, None


def _image_vals(payload, uploads):
    """({'image_1920': base64 or False} or {}, error) for the photo."""
    if uploads is None:
        if 'image' not in payload:
            return {}, None
        if not payload['image']:
            return {'image_1920': False}, None
        file, error = _base64_file(payload['image'], 'image')
        if error:
            return None, error
    elif uploads.get('image'):
        file = uploads['image'][0]
    else:
        return {}, None
    file, error = _check_file(file, 'image', 'Profile Image', types=('image/jpeg', 'image/png'))
    if error:
        return None, error
    return {'image_1920': base64.b64encode(file['content'])}, None


def _document_sets(payload, uploads, keys, record=None):
    """({field: [attachment ids and files]}, error). JSON: "documents":
    {name: file or list of files and ids to keep} makes the document exactly
    that list. Multipart: the files sent under the document's name are added."""
    sets = {}
    if uploads is None:
        documents = payload.get('documents')
        if _blank(documents):
            return {}, None
        if not isinstance(documents, dict):
            return None, _invalid('documents', 'documents must be an object: {"aadhaar_card": [...]}.')
        unknown = sorted(set(documents) - set(keys))
        if unknown:
            return None, _invalid('documents', 'documents: %s is not one of %s.' % (unknown[0], ', '.join(keys)))
    else:
        documents = {key: uploads[key] for key in keys if uploads.get(key)}
    for key, entries in documents.items():
        label = DOCUMENT_LABELS[key]
        kept = record[DOCUMENTS[key]].ids if record and uploads is not None else []
        if not isinstance(entries, list):
            entries = [] if _blank(entries) else [entries]
        if len(kept) + len(entries) > MAX_FILES:
            return None, api_error('%s: at most %s files.' % (label, MAX_FILES), status=400, code='too_many_files')
        checked = list(kept)
        for entry in entries:
            if isinstance(entry, int) and not isinstance(entry, bool):
                checked.append(entry)
                continue
            file, error = (entry, None) if uploads is not None else _base64_file(entry, key)
            if not error:
                file, error = _check_file(file, key, label)
            if error:
                return None, error
            checked.append(file)
        sets[DOCUMENTS[key]] = checked
    return sets, None


def _text(value, key, longest):
    if isinstance(value, (dict, list, bool)):
        return None, _invalid(key, '%s must be text.' % _label(key))
    value = ' '.join(str(value).replace('\x00', '').split())
    if len(value) > longest:
        return None, _invalid(key, '%s can have at most %s characters.' % (_label(key), longest))
    return value, None


def _phone(value, key):
    value, error = _text(value, key, 24)
    if error:
        return None, error
    if not re.fullmatch(r'\+?[\d\s().-]+', value) or not 7 <= len(re.sub(r'\D', '', value)) <= 15:
        return None, _invalid(key, '%s must be a phone number.' % _label(key))
    return value, None


def _email(value, key):
    value, error = _text(value, key, 254)
    if error:
        return None, error
    normalized = email_normalize(value)
    if not normalized or not re.fullmatch(r'[^@\s]+@[^@\s]+\.[^@\s]+', value):
        return None, _invalid(key, '%s must be an email address.' % _label(key))
    return normalized, None


def _date(payload, key):
    if not isinstance(payload[key], str):
        return None, _invalid(key, '%s must be DD/MM/YYYY or YYYY-MM-DD.' % _label(key))
    value, error = _screen_date(payload, key)
    if error:
        return None, error
    if key == 'birth_date' and not 1900 <= value.year:
        return None, _invalid(key, 'Date of Birth is not valid.')
    if key == 'birth_date' and value > fields.Date.context_today(request.env['bxi.student.onboarding']):
        return None, _invalid(key, 'Date of Birth cannot be in the future.')
    return value, None


def _parse_fields(payload, office=False, record=None):
    """({field: value}, error) for the keys sent; a blank value clears the
    field. `office` also takes the Academic Details of the second step."""
    env = request.env
    Onboarding = env['bxi.student.onboarding']
    text_fields = dict(TEXT_FIELDS, **(OFFICE_TEXT_FIELDS if office else {}))
    record_fields = dict(RECORD_FIELDS, **(OFFICE_RECORD_FIELDS if office else {}))
    date_fields = ('birth_date', 'admission_date') if office else ('birth_date',)
    selection_fields = SELECTION_FIELDS + (('enrollment_status',) if office else ())
    vals = {}
    for sent, value in payload.items():
        key = ALIASES.get(sent, sent)
        error = None
        if key in text_fields:
            vals[key], error = (False, None) if _blank(value) else _text(value, sent, text_fields[key])
        elif key in EMAIL_FIELDS:
            vals[key], error = (False, None) if _blank(value) else _email(value, sent)
        elif key in PHONE_FIELDS:
            vals[key], error = (False, None) if _blank(value) else _phone(value, sent)
        elif key in date_fields:
            vals[key], error = (False, None) if _blank(value) else _date(payload, sent)
        elif key in selection_fields:
            vals[key] = False if _blank(value) else value
            error = None if _blank(value) else check_selection(Onboarding, key, value, sent)
        elif key == 'aadhaar_number':
            # 12 digits, spaces or dashes allowed; blank clears it; the masked
            # value the details show, sent back, leaves it as it is.
            aadhaar, error = parse_aadhaar(payload)
            if aadhaar is not None:
                vals[key] = aadhaar['digits']
        elif key in record_fields:
            found, error = resolve_record(env, record_fields[key], None if _blank(value) else value, sent)
            vals[key] = found.id if found else False
            if not error and key == 'other_relationship_id' and Onboarding._is_own_parent_relationship(found):
                error = _invalid(sent, 'Use the father_ and mother_ fields for the father and the mother.')
        if error:
            return None, error
    if not vals.get('admission_number', True):
        vals.pop('admission_number')  # never blank: numbered automatically
    error = _check_links(vals, record)
    if error:
        return None, error
    return vals, None


def _check_links(vals, record=None):
    """The state belongs to the country and the section to the class. One
    left over from the country / class before is cleared."""
    env = request.env
    for child, model, parent, code, message in (
            ('state_id', 'res.country.state', 'country_id', 'state_not_in_country',
             'This state is not in the chosen country.'),
            ('batch_id', 'op.batch', 'course_id', 'section_not_in_class', 'This section is not in the chosen class.')):
        parent_id = vals[parent] if parent in vals else (record[parent].id if record else False)
        child_id = vals[child] if child in vals else (record[child].id if record else False)
        if not child_id or not parent_id or env[model].sudo().browse(child_id)[parent].id == parent_id:
            continue
        if vals.get(child):
            return api_error(message, status=400, code=code)
        vals[child] = False
    return None


# -- answers ----------------------------------------------------------------------


def _file_dict(record, attachment):
    return {
        'id': attachment.id, 'name': attachment.name, 'mimetype': attachment.mimetype or None,
        'size': attachment.file_size,
        'url': '/api/v1/onboarding/%s/documents/%s' % (record.id, attachment.id),
    }


def _parent_dict(record, side, show_match):
    match = record['%s_match_id' % side] if show_match else None
    return {
        'name': record['%s_name' % side] or None, 'occupation': record['%s_occupation' % side] or None,
        'phone': record['%s_phone' % side] or None, 'email': record['%s_email' % side] or None,
        # Already in the system with this phone number: will be linked.
        'existing_parent': {'id': match.id, 'name': match.name.name} if match else None,
    }


def _onboarding_row(record):
    return {
        'id': record.id,
        'state': record.state,
        'source': record.source,
        'full_name': record.full_name,
        'first_name': record.first_name or None,
        'middle_name': record.middle_name or None,
        'last_name': record.last_name or None,
        'gender': record.gender,
        'birth_date': record.birth_date and record.birth_date.isoformat(),
        'email': record.email,
        'phone': record.phone,
        'admission_number': record.admission_number,
        'course': record.course_id.display_name,
        'batch': record.batch_id.display_name,
        'class_ref': ref(record.course_id),
        'section_ref': ref(record.batch_id),
        'roll_number': record.roll_number,
        'enrollment_status': record.enrollment_status,
        'parent': record.parent_id.display_name,
        'father_name': record.father_name or None,
        'father_phone': record.father_phone or None,
        'mother_name': record.mother_name or None,
        'mother_phone': record.mother_phone or None,
        'other_name': record.other_name or None,
        'other_phone': record.other_phone or None,
        'submitted_on': date_str(record.create_date),
        'student_id': record.student_id.id or None,
        # A website application not admitted automatically: why.
        'review_note': record.review_note or None,
    }


def _missing_documents(record):
    """The form's documents not there yet."""
    return [key for key in FORM_DOCUMENTS
            if not record[DOCUMENTS[key]]
            and not (key in PREVIOUS_SCHOOL_DOCUMENTS and record.course_id.bxi_previous_docs_optional)]


# model field -> the key the API takes it under
API_KEYS = {'course_id': 'class_id', 'batch_id': 'section_id'}


def _missing_fields(record):
    """What /complete still needs, with the step of the app's form it is on."""
    if record.state == 'done':
        return []
    return [{'key': API_KEYS.get(fname, fname), 'label': label, 'step': step}
            for fname, label, step in record._missing_fields()]


def _onboarding_dict(record):
    show_match = _is_onboarding_admin(request.env.user)
    missing_fields = _missing_fields(record)
    return dict(
        _onboarding_row(record),
        blood_group=record.blood_group or None,
        nationality=ref(record.nationality),
        # Always masked (XXXX XXXX 9012); the full number is never sent back.
        aadhaar_number=record.aadhaar_masked or None,
        admission_date=date_str(record.admission_date),
        address={
            'street': record.street or None, 'street2': record.street2 or None, 'city': record.city or None,
            'zip': record.zip or None, 'state': ref(record.state_id), 'country': ref(record.country_id),
        },
        father=_parent_dict(record, 'father', show_match),
        mother=_parent_dict(record, 'mother', show_match),
        other=dict(_parent_dict(record, 'other', show_match), relationship=ref(record.other_relationship_id)),
        guardian=ref(record.parent_id),
        photo_url='/api/v1/onboarding/%s/photo' % record.id if record.image_1920 else None,
        documents={key: [_file_dict(record, a) for a in record[field]] for key, field in DOCUMENTS.items()},
        missing_documents=_missing_documents(record),
        # Empty: /complete works now, from whichever step (documents are not
        # needed for it: missing_documents is for the office to chase).
        missing_fields=missing_fields,
        can_complete=record.state != 'done' and not missing_fields,
    )


def _parent_types(env):
    """Father, Mother and Other: the fields of each in the form, the ones
    needed when that person is given (none of the three is required on its
    own: at least one of them is), and the matching relationship record
    (null when the school has none yet; the office's Complete creates it)."""
    Relationship = env['op.parent.relationship'].sudo()
    rows = []
    for key, (label, _gender) in PARENT_SIDES.items():
        relationship = Relationship.search([('name', '=ilike', label)], limit=1)
        rows.append({
            'key': key, 'label': label, 'required': False, 'fields': _person_fields(key),
            'required_fields': ['%s_%s' % (key, name) for name in PERSON_REQUIRED],
            'relationship': {'id': relationship.id, 'name': relationship.name} if relationship else None,
        })
    return rows


def _check_people(payload):
    """Error unless the father, the mother or the other person is given,
    each one given with a name and a phone number."""
    given = [side for side in PARENT_SIDES if any(not _blank(payload.get(key)) for key in _person_fields(side))]
    if not given:
        return api_error('Enter the details of at least one parent: the father, the mother or another person.',
                         status=400, code='missing_parent')
    for side in given:
        for key in ('%s_%s' % (side, name) for name in PERSON_REQUIRED):
            if _blank(payload.get(key)):
                return api_error('%s is required.' % _label(key), status=400, code='missing_%s' % key)
    return None


class BxiApiSupportOnboardingController(http.Controller):

    # -- the website's admission form (no login) ------------------------------------

    @http.route('/api/v1/onboarding/form-options', type='http', auth='public', methods=['GET'], csrf=False)
    @rate_limit('onboarding_form_options', limit=60)
    def form_options(self, country_id=None, **kwargs):
        """The dropdowns of the website's admission form. `states` are those
        of ?country_id (the school's own country without it)."""
        env = request.env
        country, error = resolve_record(env, 'res.country', country_id, 'country_id')
        if error:
            return error
        country = country or env.company.sudo().country_id
        Onboarding = env['bxi.student.onboarding'].sudo()

        def options(field):
            return [{'key': key, 'label': label} for key, label in Onboarding._fields[field]._description_selection(
                Onboarding.env)]

        return api_response({
            'classes': [{'id': course.id, 'name': course.name,
                         'previous_documents_required': not course.bxi_previous_docs_optional}
                        for course in env['op.course'].sudo().search([], order='name')],
            'genders': options('gender'),
            'blood_groups': options('blood_group'),
            # The three people of the form: at least one of them is required.
            'parent_types': _parent_types(env),
            'min_parent_types': 1,
            # For other_relationship_id: father and mother have their own fields.
            'relationships': [{'id': r.id, 'name': r.name}
                              for r in env['op.parent.relationship'].sudo().search([], order='name')
                              if not Onboarding._is_own_parent_relationship(r)],
            'countries': [{'id': c.id, 'name': c.name, 'code': c.code or None, 'phone_code': c.phone_code or None}
                          for c in env['res.country'].sudo().search([], order='name')],
            'country_id': country.id or None,
            'states': [{'id': state.id, 'name': state.name, 'code': state.code or None}
                       for state in env['res.country.state'].sudo().search(
                           [('country_id', '=', country.id)], order='name')] if country else [],
            'documents': [{'key': key, 'label': DOCUMENT_LABELS[key],
                           'only_if_previous_documents_required': key in PREVIOUS_SCHOOL_DOCUMENTS}
                          for key in FORM_DOCUMENTS],
            'files': {'types': list(FILE_TYPES.values()), 'max_mb': MAX_FILE_MB, 'max_per_document': MAX_FILES},
            # True: a form sent is normally admitted at once ("state": "done"
            # in the answer of /apply); false: the office checks each one.
            'auto_admit': env.company.sudo().bxi_onboarding_auto_admit,
        })

    @http.route('/api/v1/onboarding/apply', type='http', auth='public', methods=['POST'], csrf=False)
    @rate_limit('onboarding_apply', limit=5)
    def apply(self, **kwargs):
        """The website's admission form. multipart/form-data: the fields,
        plus the files `image`, `aadhaar_card`, `birth_certificate`,
        `marksheet` and `transfer_certificate` (PDF, JPG or PNG, 5 MB each,
        up to 3 per document); or JSON with base64 in `image` and
        `documents`. The father, the mother and a person other than them
        (`other_relationship_id`): at least one of the three, each with
        `<side>_name` and `<side>_phone`; occupation and email if known.
        `aadhaar_number` (optional): the child's 12 digits, spaces allowed;
        it goes to the student waiting for an Identity Reviewer.
        Admitted at once (the student and parents created, state done)
        unless the school switched it off or the office must check it: a
        phone already in the system under another name, an email used by
        somebody else, an Aadhaar number already registered (state
        documents, the reason in review_note). 400 missing_parent /
        missing_<field> / invalid_<field> / invalid_aadhaar; 409
        already_applied for the same child and parent's phone. Answers only
        the application number."""
        payload, uploads, error = _read_body()
        if error:
            return error
        env = request.env
        payload = {key: value for key, value in payload.items() if key in FORM_FIELDS | {'image', 'documents'}}
        for key in FORM_REQUIRED:
            # Not every country has states to choose from.
            if _blank(payload.get(key)) and key != 'state_id':
                return api_error('%s is required.' % _label(key), status=400, code='missing_%s' % key)
        error = _check_people(payload)
        if error:
            return error
        vals, error = _parse_fields(payload)
        if error:
            return error
        if not vals.get('state_id') and env['res.country.state'].sudo().search_count(
                [('country_id', '=', vals['country_id'])], limit=1):
            return api_error('State is required.', status=400, code='missing_state_id')
        course = env['op.course'].sudo().browse(vals['course_id'])
        if not course.active:
            return _invalid('class_id', 'This class is not open for admission.')
        image, error = _image_vals(payload, uploads)
        if error:
            return error
        sets, error = _document_sets(payload, uploads, FORM_DOCUMENTS)
        if error:
            return error
        for key in FORM_DOCUMENTS:
            if key in PREVIOUS_SCHOOL_DOCUMENTS and course.bxi_previous_docs_optional:
                continue
            # A new application has no files to keep: an id is not a file.
            if not any(isinstance(entry, dict) for entry in sets.get(DOCUMENTS[key], [])):
                return api_error('%s is required.' % DOCUMENT_LABELS[key], status=400, code='missing_%s' % key)

        Onboarding = env['bxi.student.onboarding'].with_user(SUPERUSER_ID)
        key = Onboarding._application_key(vals['first_name'], vals['last_name'], vals['birth_date'],
                                          Onboarding._family_phone(vals))
        already = PeopleError('An application for this child has already been sent. Please contact the school office.',
                              'already_applied', 409)
        if Onboarding._find_application(key, vals['birth_date']):
            return already.to_response()

        def submit():
            try:
                record = Onboarding.create(dict(vals, **image, source='website', application_key=key))
            except psycopg2.errors.UniqueViolation as exc:
                if 'application_key' in (exc.diag.constraint_name or ''):
                    # The button pressed twice: the other request was first.
                    raise already from exc
                raise
            apply_document_sets(record, sets)
            # The documents first: the student takes them over.
            return record, record._auto_admit()

        result, error = transaction(submit)
        if error:
            return error
        record, admitted = result
        _tell_office(record, admitted)
        # done: admitted, the student exists; documents: the office checks
        # it first (basic_info when the school admits none automatically).
        return api_response({'admission_number': record.admission_number, 'state': record.state,
                             'admitted': admitted}, status=201)

    # -- the office -------------------------------------------------------------------

    @http.route('/api/v1/onboarding', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def list_onboarding(self, **kwargs):
        """Newest first; the office sees all, a teacher their own. Filters:
        ?state, ?source (website / office), ?class_id, ?needs_review=1 (website
        applications not admitted automatically) and ?q (student name,
        application number, parent name or phone)."""
        user = request.env.user
        if not _can_manage_onboarding(user):
            return api_error('Not authorized to view onboarding records.', status=403, code='forbidden')
        limit, offset, error = parse_pagination(kwargs)
        if error:
            return error
        domain = [] if _is_onboarding_admin(user) else [('create_uid', '=', user.id)]
        Onboarding = request.env['bxi.student.onboarding'].sudo()
        if str(kwargs.get('needs_review', '')).lower() in ('1', 'true'):
            domain += [('review_note', '!=', False), ('state', '!=', 'done')]
        for key in ('state', 'source'):
            if kwargs.get(key):
                error = check_selection(Onboarding, key, kwargs[key])
                if error:
                    return error
                domain.append((key, '=', kwargs[key]))
        if kwargs.get('class_id'):
            course, error = resolve_record(request.env, 'op.course', kwargs['class_id'], 'class_id')
            if error:
                return error
            domain.append(('course_id', '=', course.id))
        q = (kwargs.get('q') or '').replace('\x00', '').strip()
        if q:
            domain += ['|'] * 7 + [(field, 'ilike', q) for field in (
                'full_name', 'admission_number', 'father_name', 'father_phone', 'mother_name', 'mother_phone',
                'other_name', 'other_phone')]
        total = Onboarding.search_count(domain)
        records = Onboarding.search(domain, limit=limit, offset=offset, order='id desc')
        return api_response(
            {'onboarding': [_onboarding_row(r) for r in records]},
            meta={'total': total, 'limit': limit, 'offset': offset})

    @http.route('/api/v1/onboarding/<int:onboarding_id>', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def get_onboarding(self, onboarding_id, **kwargs):
        record, error = self._authorized(onboarding_id)
        if error:
            return error
        return api_response(_onboarding_dict(record))

    @http.route('/api/v1/onboarding', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def create_onboarding(self, **kwargs):
        """Start an onboarding with any of the form's fields, none required
        yet; JSON or multipart like /onboarding/apply."""
        if not _can_manage_onboarding(request.env.user):
            return api_error('Not authorized to start onboarding.', status=403, code='forbidden')
        vals, sets, error = self._office_values()
        if error:
            return error

        def create():
            record = request.env['bxi.student.onboarding'].sudo().create(vals)
            apply_document_sets(record, sets)
            return record

        record, error = transaction(create)
        if error:
            return error
        return api_response(_onboarding_dict(record), status=201)

    @http.route('/api/v1/onboarding/<int:onboarding_id>/update', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def update_onboarding(self, onboarding_id, **kwargs):
        """Change the fields sent; a blank value clears. JSON "documents":
        {"aadhaar_card": [ids to keep and new base64 files]} makes that
        document exactly the list; multipart files are added to it."""
        record, error = self._authorized(onboarding_id)
        if error:
            return error
        vals, sets, error = self._office_values(record)
        if error:
            return error
        if sets and record.state == 'done':
            # The same files now belong to the student.
            return api_error('This onboarding is completed: change the documents on the student.', status=409,
                             code='already_completed')
        if 'aadhaar_number' in vals and record.state == 'done' \
                and vals['aadhaar_number'] != (record.sudo().aadhaar_number or False):
            return api_error('This onboarding is completed: change the Aadhaar number on the student.',
                             status=409, code='already_completed')

        def update():
            record.write(vals)
            apply_document_sets(record, sets)
            return record

        _, error = transaction(update)
        if error:
            return error
        return api_response(_onboarding_dict(record))

    @http.route('/api/v1/onboarding/<int:onboarding_id>/documents/<int:file_id>', type='http', auth='public',
                methods=['GET'], csrf=False)
    @require_auth
    def document(self, onboarding_id, file_id, **kwargs):
        """One uploaded file (its `url` in the details)."""
        record, error = self._authorized(onboarding_id)
        if error:
            return error
        attachment = request.env['ir.attachment'].sudo()
        for field in DOCUMENTS.values():
            attachment |= record[field].filtered(lambda a: a.id == file_id)
        if not attachment or attachment.type != 'binary':
            return api_error('File not found.', status=404, code='not_found')
        return api_file_response(attachment.raw, attachment.name, attachment.mimetype or 'application/octet-stream')

    @http.route('/api/v1/onboarding/<int:onboarding_id>/photo', type='http', auth='public', methods=['GET'],
                csrf=False)
    @require_auth
    def photo(self, onboarding_id, **kwargs):
        record, error = self._authorized(onboarding_id)
        if error:
            return error
        if not record.image_1920:
            return api_error('This record has no photo.', status=404, code='not_found')
        content = base64.b64decode(record.image_1920)
        mimetype = guess_mimetype(content)
        return api_file_response(content, 'photo.%s' % FILE_TYPES.get(mimetype, mimetype.split('/')[-1]), mimetype)

    @http.route('/api/v1/onboarding/<int:onboarding_id>/next', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def next_step(self, onboarding_id, **kwargs):
        """basic_info -> academic_info -> documents, once the step's fields
        are filled (400 invalid_transition names those missing); stays put
        on documents."""
        return self._transition(onboarding_id, 'action_next')

    @http.route('/api/v1/onboarding/<int:onboarding_id>/back', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def back_step(self, onboarding_id, **kwargs):
        return self._transition(onboarding_id, 'action_back')

    @http.route('/api/v1/onboarding/<int:onboarding_id>/complete', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def complete_onboarding(self, onboarding_id, **kwargs):
        """Creates the student, from any step: 400 invalid_transition lists
        the fields still empty (missing_fields of the details)."""
        return self._transition(onboarding_id, 'action_complete_onboarding')

    def _transition(self, onboarding_id, method):
        record, error = self._authorized(onboarding_id)
        if error:
            return error
        if record.state == 'done':
            return api_error('This onboarding is already completed.', status=409, code='already_completed')
        _, error = call_action(record, method)
        if error:
            return error
        return api_response(_onboarding_dict(record))

    def _office_values(self, record=None):
        """(vals, document sets, error) of a create or update."""
        payload, uploads, error = _read_body()
        if error:
            return None, None, error
        vals, error = _parse_fields(payload, office=True, record=record)
        if error:
            return None, None, error
        if vals.get('aadhaar_number'):
            holder = (record or request.env['bxi.student.onboarding'].sudo().new({}))._aadhaar_holder(
                vals['aadhaar_number'])
            if holder:
                return None, None, api_error('This Aadhaar number is already registered to another person.',
                                             status=409, code='aadhaar_in_use')
        image, error = _image_vals(payload, uploads)
        if error:
            return None, None, error
        sets, error = _document_sets(payload, uploads, tuple(DOCUMENTS), record)
        if error:
            return None, None, error
        return dict(vals, **image), sets, None

    def _authorized(self, onboarding_id):
        user = request.env.user
        if not _can_manage_onboarding(user):
            return None, api_error('Not authorized for onboarding records.', status=403, code='forbidden')
        record = request.env['bxi.student.onboarding'].sudo().browse(onboarding_id)
        if not record.exists():
            return None, api_error('Onboarding record not found.', status=404, code='not_found')
        if not _is_onboarding_admin(user) and record.create_uid.id != user.id:
            return None, api_error('Not authorized for this onboarding record.', status=403, code='forbidden')
        return record, None
