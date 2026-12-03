# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""Automatic checks on an uploaded document. They look at the file only -
readable, clear, the student's name on it. They cannot prove that a paper
is genuine: a person decides that."""
import io
import logging
import re
import unicodedata

from PIL import Image, ImageFilter, ImageStat

from odoo.tools.pdf import PdfReader

_logger = logging.getLogger(__name__)

PDF = 'application/pdf'
DOCX = 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'
IMAGES = ('image/jpeg', 'image/png')
ALLOWED_MIMETYPES = (PDF, DOCX) + IMAGES

MAX_TEXT_PAGES = 5
MAX_TEXT = 50000
MIN_IMAGE_SIDE = 600
MAX_PIXELS = 50_000_000
MIN_SHARPNESS = 40.0

# First match wins, so the specific ones come first. Words of the file's
# text, then of its name.
TYPE_WORDS = (
    ('transfer_certificate', ('transfer certificate', 'leaving certificate')),
    ('birth_certificate', ('birth certificate', 'certificate of birth')),
    ('transcript', ('transcript',)),
    ('marksheet', ('marksheet', 'mark sheet', 'statement of marks', 'score report', 'report card')),
    ('id_proof', ('aadhaar', 'passport', 'driving licence', 'identity card', 'id card', 'id document', 'id proof')),
    ('certificate', ('certificate',)),
)


def _plain(text):
    text = unicodedata.normalize('NFKD', text or '')
    text = ''.join(c for c in text if not unicodedata.combining(c)).lower()
    return re.sub(r'[^\w]+', ' ', text, flags=re.UNICODE).replace('_', ' ').strip()


def guess_type(text, filename):
    for source in (text, filename):
        plain = ' %s ' % re.sub(r' +', ' ', _plain(source))
        for key, words in TYPE_WORDS:
            if any(' %s ' % word in plain for word in words):
                return key
    return None


def _read_pdf(content):
    """(pages, text) of a PDF; raises when it cannot be opened."""
    reader = PdfReader(io.BytesIO(content), strict=False)
    if reader.is_encrypted:
        raise ValueError('encrypted')
    pages = len(reader.pages)
    text = []
    for index in range(min(pages, MAX_TEXT_PAGES)):
        try:
            text.append(reader.pages[index].extract_text() or '')
        except Exception:  # noqa: BLE001 - odd fonts: the page is just not readable as text
            _logger.info('No text from page %s of an uploaded PDF', index + 1)
    return pages, '\n'.join(text)[:MAX_TEXT]


def _image_problem(content):
    """What is wrong with a photo, or None."""
    try:
        with Image.open(io.BytesIO(content)) as image:
            width, height = image.size
            if width * height > MAX_PIXELS:
                return 'too_large'
            if min(width, height) < MIN_IMAGE_SIDE:
                return 'too_small'
            grey = image.convert('L')
    except Exception:  # noqa: BLE001 - not an image Pillow can open
        return 'unreadable'
    grey.thumbnail((1200, 1200))
    # Sharp edges give the edge picture a high variance; a blur flattens it.
    edges = grey.filter(ImageFilter.Kernel((3, 3), (0, 1, 0, 1, -4, 1, 0, 1, 0), scale=1, offset=128))
    edges = edges.crop((1, 1, edges.width - 1, edges.height - 1))
    return 'blurry' if ImageStat.Stat(edges).var[0] < MIN_SHARPNESS else None


IMAGE_MESSAGES = {
    'too_large': 'The picture is too large to check.',
    'too_small': 'The picture is too small. Please send a clearer one.',
    'unreadable': 'The picture cannot be opened.',
    'blurry': 'The picture is not clear. Please send a clearer one.',
}


def analyse(content, mimetype, filename, names, birth_date=None):
    """{pages, doc_type (or None), text_found, name_found, birth_date_found,
    checks: [{code, name, result, detail}]}; result: pass, warn (a person
    must look) or skip (nothing to check). `names`: the student's first
    and last name."""
    pages, text, checks = 0, '', []

    def add(code, name, result, detail):
        checks.append({'code': code, 'name': name, 'result': result, 'detail': detail})

    if mimetype == PDF:
        try:
            pages, text = _read_pdf(content)
            add('format', 'File format', 'pass' if pages else 'warn',
                'The PDF opens.' if pages else 'The PDF has no pages.')
        except Exception:  # noqa: BLE001 - damaged, protected or not really a PDF
            add('format', 'File format', 'warn', 'The PDF cannot be opened. It may be damaged or have a password.')
    elif mimetype in IMAGES:
        pages = 1
        problem = _image_problem(content)
        add('format', 'File format', 'warn' if problem == 'unreadable' else 'pass',
            IMAGE_MESSAGES['unreadable'] if problem == 'unreadable' else 'The picture opens.')
        if problem != 'unreadable':
            add('quality', 'Picture quality', 'warn' if problem else 'pass',
                IMAGE_MESSAGES.get(problem, 'The picture is clear.'))
    else:
        add('format', 'File format', 'pass', 'Word document.')

    plain = _plain(text)
    words = set(plain.split())
    wanted = [word for name in names for word in _plain(name).split()]
    name_found = birth_date_found = None
    if not plain:
        add('name', 'Student name', 'skip', 'The text cannot be read by the system. The school will check it.')
    elif not wanted:
        add('name', 'Student name', 'skip', 'The student has no name on record.')
    else:
        name_found = all(word in words for word in wanted)
        add('name', 'Student name', 'pass' if name_found else 'warn',
            "The student's name is on the document." if name_found
            else "The student's name was not found on the document.")
    if plain and birth_date:
        forms = ('%d/%m/%Y', '%d-%m-%Y', '%Y-%m-%d', '%d.%m.%Y', '%d %B %Y', '%d %b %Y', '%B %d %Y', '%B %d, %Y')
        shown = {_plain(birth_date.strftime(form)) for form in forms}
        # "March 5" as well as "March 05".
        shown |= {re.sub(r'\b0(\d)\b', r'\1', form) for form in shown}
        birth_date_found = any(' %s ' % form in ' %s ' % plain for form in shown)
        # Many papers carry no birth date: not finding it is no problem.
        add('birth_date', 'Birth date', 'pass' if birth_date_found else 'skip',
            'The birth date matches the school record.' if birth_date_found
            else 'No matching birth date on the document.')
    return {'pages': pages, 'doc_type': guess_type(text, filename), 'text_found': bool(plain),
            'name_found': name_found, 'birth_date_found': birth_date_found, 'checks': checks}
