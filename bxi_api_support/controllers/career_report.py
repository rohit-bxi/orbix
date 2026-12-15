# -*- coding: utf-8 -*-
# Copyright (c) 2026 BXI Technology Pvt. Ltd. All Rights Reserved.
# License OPL-1 (Odoo Proprietary License v1.0, see LICENSE file for full text).
"""The Career Pathway report: daily screen time, apps used, productivity
score, primary interest, app category analysis and careers matched from
the student's app usage and their own results.

App usage is opt-in (bxi_student_learning.bxi.device.usage): a parent or
the school office records consent first; the student's app then sends
daily minutes per app category - never app names. Without consent the
report still recommends careers from the student's results.

Skills come from the career self-assessment (/student/career-assessment)
blended with results; each career gets a skills match (skill profile and
subject results) and an interest match (interest answers and app usage)."""
from collections import defaultdict
from datetime import timedelta

from odoo import fields, http
from odoo.http import request

from odoo.addons.bxi_api.controllers.auth import (
    api_error, api_file_response, api_response, parse_int, require_auth,
)
from odoo.addons.bxi_student_learning.models.career import DEMAND
from odoo.addons.bxi_student_learning.models.career_pathway import mean
from odoo.addons.bxi_student_learning.models.device_usage import (
    INTEREST_LABELS, MAX_DAY_MINUTES, PRODUCTIVE_CATEGORIES, USAGE_CATEGORIES,
)

# Usage data is private: the family and office staff, and - read only,
# while the parent's consent is on - the student's class teacher; not every
# teacher of the section.
from .career_assessment import _family_or_office, assessment_status
from .common import STUDENT_STAFF_GROUPS, date_str, get_app_student, get_viewable_student, json_body, school_context
from .student_report_card import _current_year, _header

CATEGORY_LABELS = dict(USAGE_CATEGORIES)
DEMAND_LABELS = dict(DEMAND)
UPLOAD_BACK_DAYS = 7
MAX_REPORT_DAYS = 30
FULL_MATCH_SHARE = 0.4  # this share of screen time in a career's categories = 100 %
TOP_CAREERS = 5
OVERALL_LABELS = ((90, 'Excellent performance across all areas'), (75, 'Strong performance across most areas'),
                  (60, 'Good performance with room to grow'), (0, 'Keep building your skills'))
DEVELOP_BELOW = 85  # skills under this % get a Skill Development tip
MAX_TIPS = 3


def _is_office(env):
    return any(env.user.has_group(group) for group in STUDENT_STAFF_GROUPS)


def _is_parent_of(env, student):
    return bool(env['op.parent'].sudo().search_count([('user_id', '=', env.user.id), ('student_ids', 'in', student.id)]))


def _consent_dict(student):
    student = student.sudo()
    return {
        'consent': student.bxi_usage_consent,
        'given_by': {'id': student.bxi_usage_consent_by.id, 'name': student.bxi_usage_consent_by.name}
        if student.bxi_usage_consent_by else None,
        'date': date_str(student.bxi_usage_consent_date),
    }


def _usage_summary(rows, days):
    """Screen-time cards and the category analysis from usage rows."""
    total = sum(rows.mapped('minutes'))
    by_category, apps_by_day = defaultdict(int), defaultdict(int)
    for row in rows:
        by_category[row.category] += row.minutes
        apps_by_day[row.date] += row.app_count
    days_with_data = len(set(rows.mapped('date')))
    ranked = sorted(by_category.items(), key=lambda kv: (-kv[1], kv[0]))
    top = next((cat for cat, _m in ranked if cat != 'other'), ranked[0][0] if ranked else None)
    return total, by_category, {
        'days': days,
        'days_with_data': days_with_data,
        'daily_screen_time_hours': round(total / days_with_data / 60, 1) if days_with_data else None,
        'apps_used_per_day': round(sum(apps_by_day.values()) / days_with_data) if days_with_data else None,
        'productivity_score': round(100.0 * sum(by_category[c] for c in PRODUCTIVE_CATEGORIES) / total)
        if total else None,
        'primary_interest': {'key': top, 'label': INTEREST_LABELS.get(top), 'category': CATEGORY_LABELS.get(top)}
        if top else None,
        'category_analysis': [{
            'category': cat, 'label': CATEGORY_LABELS[cat], 'minutes': minutes,
            'percentage': round(100.0 * minutes / total, 1) if total else 0.0,
        } for cat, minutes in ranked],
    }


def _careers(env, student, total, by_category, skills, assessment, limit=TOP_CAREERS):
    """The top careers, best first. Skills match: the career's skill
    profile against the student's skills, and the school's subject rules
    against their results (0 when they have results but none in the
    career's subjects). Interest match: their interest answers and,
    with consent, the share of screen time in the career's app categories
    (its first category is the main one: without time there, usage does
    not point to it). The match is the average of the two."""
    by_results = {row['career'].id: row for row in env['bxi.career'].sudo()._bxi_recommend(student, limit=100)}
    has_results = bool(student._bxi_subject_scores())
    percents = {row['skill']: row['percent'] for row in skills if row['percent'] is not None}
    from_answers = {row['skill'] for row in skills if row['self_percent'] is not None}
    from_results = {row['skill'] for row in skills if row['results_percent'] is not None}
    interests = assessment._bxi_interest_percents() if assessment else {}
    result = []
    for career in env['bxi.career'].sudo().search([]):
        skill_parts, interest_parts, reasons, sources, share = [], [], [], [], 0.0
        fit, best = career._bxi_skills_fit(percents)
        if fit is not None:
            skill_parts.append(fit)
            reasons.append('Your strength in %s' % best.name)
            used = set(career.skill_line_ids.skill_id) & set(percents)
            sources += (['assessment'] if used & from_answers else []) + (['results'] if used & from_results else [])
        rules = by_results.get(career.id)
        if rules:
            skill_parts.append(rules['match'])
            reasons.append('Your results in %s' % ', '.join(rules['matched_subjects']))
            sources.append('results')
        elif has_results and career.subject_line_ids:
            # The student has results, but in none of the subjects this
            # career leans on: that counts against it, or a skill fit alone
            # would put it above careers their results do back.
            skill_parts.append(0)
        if career in interests:
            interest_parts.append(interests[career])
            reasons.append('Your interest answers')
            sources.append('assessment')
        categories = career._bxi_usage_categories()
        if total and categories and by_category.get(categories[0]):
            minutes = sum(by_category.get(cat, 0) for cat in categories)
            share = minutes / total
            interest_parts.append(min(100, round(100.0 * share / FULL_MATCH_SHARE)))
            top = max(categories, key=lambda cat: by_category.get(cat, 0))
            reasons.append('High use of %s apps' % CATEGORY_LABELS.get(top, top).split(' &')[0].lower())
            sources.append('usage')
        if not skill_parts and not interest_parts:
            continue
        skills_match = round(mean(skill_parts)) if skill_parts else None
        interest_match = round(mean(interest_parts)) if interest_parts else None
        match = round(mean([skills_match, interest_match]))
        if best:
            based_on = {'key': best.code, 'label': best.name}
        elif skill_parts:
            based_on = {'key': 'results', 'label': 'Results'}
        else:
            based_on = {'key': 'interests', 'label': 'Interests'}
        result.append({
            'id': career.id, 'name': career.name, 'description': career.description or None,
            'icon': career.icon or None, 'demand': career.demand, 'demand_label': DEMAND_LABELS[career.demand],
            'match': match, 'skills_match': skills_match, 'interest_match': interest_match,
            'based_on': based_on,
            'match_text': '%s%% match based on your %s' % (match, based_on['label'].lower()),
            'reason': '; '.join(reasons), 'sources': list(dict.fromkeys(sources)),
            'matched_subjects': rules['matched_subjects'] if rules else [], '_share': share,
        })
    # Equal matches (e.g. several capped at 100 %): the larger real share of
    # screen time first.
    result.sort(key=lambda row: (-row['match'], -row['_share'], row['name']))
    for row in result:
        del row['_share']
    return result[:limit]


def _usage(env, student, days):
    """(total minutes, minutes by category, usage summary) over the last
    `days` days; (0, {}, None) without the parent's consent."""
    if not student.sudo().bxi_usage_consent:
        return 0, {}, None
    today = fields.Date.context_today(student)
    rows = env['bxi.device.usage'].sudo().search([
        ('student_id', '=', student.id), ('date', '>', today - timedelta(days=days)), ('date', '<=', today)])
    return _usage_summary(rows, days)


def recommend_careers(env, student, limit=TOP_CAREERS):
    """The career recommendations every screen shows (Careers, the
    dashboard card, the Career Pathway report), scored the same way. App
    usage counts only for callers who may see it: the family, the office
    and the class teacher, while the parent's consent is on."""
    total, by_category = 0, {}
    if _family_or_office(env, student) or _class_teacher_of(env, student):
        total, by_category, _summary = _usage(env, student, 7)
    skills, assessment = student._bxi_skill_profile()
    return _careers(env, student, total, by_category, skills, assessment, limit=limit)


def _skill_development(skills):
    """Tips for the weakest skills under DEVELOP_BELOW (at most MAX_TIPS);
    when every skill is strong, one tip for the weakest."""
    scored = sorted([row for row in skills if row['percent'] is not None],
                    key=lambda row: (row['percent'], row['skill'].sequence, row['skill'].id))
    weak = [row for row in scored if row['percent'] < DEVELOP_BELOW][:MAX_TIPS] or scored[:1]
    return [{
        'skill': {'key': row['skill'].code, 'label': row['skill'].name},
        'percent': round(row['percent']),
        'priority': 'high' if row['percent'] < 60 else ('medium' if row['percent'] < 75 else 'low'),
        'title': row['skill'].improvement_title or 'Improve %s Skills' % row['skill'].name,
        'tip': row['skill'].improvement_tip or None,
    } for row in weak]


def _report(env, student, days):
    """The whole Career Pathway report (screen and PDF)."""
    total, by_category, usage = _usage(env, student, days)
    skills, assessment = student._bxi_skill_profile()
    careers = _careers(env, student, total, by_category, skills, assessment)
    scored = [row for row in skills if row['percent'] is not None]
    overall = mean([row['percent'] for row in scored])
    year = _current_year(env)
    grade = student._bxi_report_card(year)['summary']['overall_grade'] if year else None
    return {
        'student': _header(student),
        # The local day: the date the assessment was completed, else today.
        'generated_on': fields.Date.to_string(
            fields.Datetime.context_timestamp(student, assessment.completed_on).date() if assessment
            else fields.Date.context_today(student)),
        'assessment': assessment_status(student),
        'summary': {
            'overall_score': round(overall) if overall is not None else None,
            'overall_label': next(label for minimum, label in OVERALL_LABELS if overall >= minimum)
            if overall is not None else None,
            'career_matches': len(careers),
            'skill_areas': len(scored),
            'grade_level': grade,
            'grade_label': 'Academic performance rating',
        },
        'skills': [{
            'key': row['skill'].code, 'label': row['skill'].name, 'color': row['skill'].color,
            'percent': round(row['percent']),
            'from_answers': round(row['self_percent']) if row['self_percent'] is not None else None,
            'from_results': round(row['results_percent']) if row['results_percent'] is not None else None,
        } for row in scored],
        'careers': careers,
        'skill_development': _skill_development(skills),
        'consent': _consent_dict(student),
        'usage': usage,
        'method': 'rules',
        'pdf_url': '/api/v1/student/career-report/pdf?student_id=%s' % student.id,
    }


def _class_teacher_of(env, student):
    faculty = school_context(env)['faculty']
    return bool(faculty) and any(line.batch_id.class_teacher_id == faculty
                                 for line in student.sudo().course_detail_ids if line.state == 'running')


def _report_student(env, student_id):
    """(student, error): the family and the office; the class teacher (read
    only) when the parent's consent is on - 403 parent_consent_required
    while it is off."""
    if not student_id:
        return get_app_student(env, student_id, allow=_family_or_office)
    student, error = get_viewable_student(env, student_id, allow=lambda _env, _student: True)
    if error or _family_or_office(env, student):
        return student, error
    if not _class_teacher_of(env, student):
        return None, api_error('Not authorized for this student.', status=403, code='forbidden')
    if not student.bxi_usage_consent:
        return None, api_error("The parent has not agreed to share this student's career report.", status=403,
                               code='parent_consent_required')
    return student, None


def _report_args(env, student_id, days):
    student, error = _report_student(env, student_id)
    if error:
        return None, None, error
    days, error = parse_int(days or 7, 'days')
    if error:
        return None, None, error
    if not 1 <= days <= MAX_REPORT_DAYS:
        return None, None, api_error('days must be between 1 and %s.' % MAX_REPORT_DAYS, status=400,
                                     code='invalid_days')
    return student, days, None


class BxiApiSupportCareerReportController(http.Controller):

    @http.route('/api/v1/student/career-report', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def career_report(self, student_id=None, days=None, **kwargs):
        """The Career Pathway report: assessment status, summary cards
        (overall score, career matches, skill areas, grade level), skill
        bars, top careers with skills and interest match, Skill
        Development tips, and opt-in app usage. `days` (1-30, default 7)
        is the usage period. Without consent `usage` is null. The class
        teacher may read it (with ?student_id) while the parent's consent is
        on."""
        student, days, error = _report_args(request.env, student_id, days)
        if error:
            return error
        return api_response(_report(request.env, student, days))

    @http.route('/api/v1/student/career-report/pdf', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def career_report_pdf(self, student_id=None, days=None, **kwargs):
        """Download the Career Pathway report as a PDF."""
        env = request.env
        student, days, error = _report_args(env, student_id, days)
        if error:
            return error
        report = _report(env, student, days)
        if not report['skills'] and not report['careers']:
            return api_error('Take the career assessment first.', status=404, code='no_report')
        pdf, _type = env['ir.actions.report'].sudo()._render_qweb_pdf(
            'bxi_api_support.action_report_career_pathway', student.ids, data={'report': report})
        return api_file_response(pdf, 'Career Report - %s.pdf' % student.name)

    @http.route('/api/v1/student/usage/consent', type='http', auth='public', methods=['GET'], csrf=False)
    @require_auth
    def get_consent(self, student_id=None, **kwargs):
        student, error = get_app_student(request.env, student_id, allow=_family_or_office)
        if error:
            return error
        return api_response(_consent_dict(student))

    @http.route('/api/v1/student/usage/consent', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def set_consent(self, **kwargs):
        """{"student_id", "consent": true|false}. A parent or the office
        gives consent; the student may only withdraw it. Withdrawing
        deletes the usage already stored."""
        env = request.env
        payload = json_body()
        if not isinstance(payload, dict):
            return api_error('Send a JSON object.', status=400, code='invalid_payload')
        student, error = get_app_student(env, payload.get('student_id'), allow=_family_or_office)
        if error:
            return error
        consent = payload.get('consent')
        if not isinstance(consent, bool):
            return api_error('consent must be true or false.', status=400, code='invalid_value')
        if consent and not (_is_parent_of(env, student) or _is_office(env)):
            return api_error('Only a parent or the school office can give consent.', status=403,
                             code='parent_consent_required')
        student._bxi_set_usage_consent(consent, env.user)
        return api_response(_consent_dict(student))

    @http.route('/api/v1/student/usage', type='http', auth='public', methods=['POST'], csrf=False)
    @require_auth
    def upload_usage(self, **kwargs):
        """The student's app sends one day's usage: {"date": "2026-11-24"
        (default today, up to 7 days back), "categories": [{"category":
        "development", "minutes": 95, "app_count": 4}, ...]}. Sending a day
        again replaces it. Category keys: education, reading, productivity,
        development, design, social, entertainment, games, other."""
        env = request.env
        student = env['op.student'].sudo().search([('user_id', '=', env.user.id)], limit=1)
        if not student:
            return api_error('Only a student login can send app usage.', status=403, code='forbidden')
        if not student.bxi_usage_consent:
            return api_error('A parent has not agreed to share app usage yet.', status=403, code='consent_required')
        payload = json_body()
        if not isinstance(payload, dict):
            return api_error('Send a JSON object.', status=400, code='invalid_payload')
        today = fields.Date.context_today(student)
        try:
            day = fields.Date.to_date(payload.get('date')) if payload.get('date') else today
        except ValueError:
            return api_error('date must be YYYY-MM-DD.', status=400, code='invalid_date')
        if not today - timedelta(days=UPLOAD_BACK_DAYS) <= day <= today:
            return api_error('date must be within the last %s days.' % UPLOAD_BACK_DAYS, status=400,
                             code='invalid_date')
        categories = payload.get('categories')
        if not isinstance(categories, list) or not categories:
            return api_error('categories must be a non-empty list.', status=400, code='missing_categories')
        rows, seen = [], set()
        for item in categories:
            if not isinstance(item, dict) or item.get('category') not in CATEGORY_LABELS:
                return api_error('Unknown category: %s.' % (item.get('category') if isinstance(item, dict) else item),
                                 status=400, code='invalid_category')
            if item['category'] in seen:
                return api_error('Each category once per day.', status=400, code='duplicate_category')
            seen.add(item['category'])
            minutes, app_count = item.get('minutes'), item.get('app_count', 0)
            if not isinstance(minutes, int) or isinstance(minutes, bool) or not 0 <= minutes <= MAX_DAY_MINUTES \
                    or not isinstance(app_count, int) or isinstance(app_count, bool) or not 0 <= app_count <= 500:
                return api_error('minutes (0-1440) and app_count (0-500) must be whole numbers.', status=400,
                                 code='invalid_value')
            rows.append({'category': item['category'], 'minutes': minutes, 'app_count': app_count})
        if sum(row['minutes'] for row in rows) > MAX_DAY_MINUTES:
            return api_error('A day has at most 1440 minutes.', status=400, code='invalid_value')
        env['bxi.device.usage'].sudo()._bxi_record_day(student, day, rows)
        return api_response({'date': fields.Date.to_string(day), 'saved': len(rows)})
