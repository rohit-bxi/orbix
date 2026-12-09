# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""Request numbers move from BR/2026/0001 to REQ-LIB-2026-00001 (the
sequence record is noupdate). Old requests keep their numbers. Requests
approved before access windows existed get the default 30 days from their
approval."""


def migrate(cr, version):
    cr.execute("""
        UPDATE ir_sequence SET prefix = 'REQ-LIB-%(year)s-', padding = 5
         WHERE code = 'bxi.library.book.request' AND prefix = 'BR/%(year)s/'
    """)
    cr.execute("""
        UPDATE bxi_library_book_request
           SET access_days = COALESCE(access_days, 30),
               access_start = reviewed_at,
               access_end = reviewed_at + interval '1 day' * COALESCE(access_days, 30)
         WHERE status = 'approved' AND access_end IS NULL AND reviewed_at IS NOT NULL
    """)
