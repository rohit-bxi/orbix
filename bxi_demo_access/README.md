# Orbix Demo Access

Self-registration for a time-limited demo login (student, teacher or parent), inside
the school's own database. Demo logins see only a made-up demo class; the school never
sees the demo. See "How demo and school are kept apart" below.

## Flow

1. The person opens the demo form (website or app) and asks for an email code.
2. They register with the code: the registration is **pending** and the office is emailed.
3. The office approves (backend: *Demo Registrations* menu, or the API). Approval
   - copies the **sample student** (student demo, or the parent's demo child): section,
     attendance, exam attendance, homework allocation, published results;
   - or creates a teacher with the **sample teacher's** subjects, permissions, sections
     (assigned, class-teacher and timetable sections); the timetable and Subject Mapping stay the sample's;
   - creates the login (username = email unless the office sets one) and emails a
     one-time password, valid for the whole demo, which must be changed at first sign-in.
4. The demo runs for 15 days (setting) from approval. A reminder goes 3 days before the end.
5. At the end the login is refused everywhere (app API on every call, app login, web login).
   The hourly job switches it off and emails the person. The office can extend or end a demo early.
6. 30 days (setting) after the end, the copied people and their data are deleted.
   The same email can then register again.

## How demo and school are kept apart

- **Demo records.** People, classes and what is shown per class or person (homework,
  exams, timetable, notices, notes, messages, tickets... see `SCOPED_MODELS` in
  `models/demo_scope.py`) carry *Demo Record* and *Demo Registration* (0 = the sample
  data every demo shares). Anything made inside a demo, or for a demo class/person by a
  job, is a demo record of that registration.
- **Below every route.** Each app API call of a demo login runs with
  `bxi_demo_scope = <registration id>`: every search and every read (even with sudo)
  sees only shared demo records and its own; reading any other record raises
  AccessError, and only its own records can change. Calls of everyone else run with
  `bxi_hide_demo`: school lists leave demo records out.
- **Allowed routes.** A demo login may call only the routes listed per role in
  `models/demo_routes.py`; anything else answers 403 `demo_not_available` (new routes
  stay closed until listed). Demo logins cannot open the website, portal or backend.
- **Backend.** Record rules: staff see school people/classes only, demo logins demo
  ones only, the demo office (managers) both.
- **Side effects.** No email or app notification goes from a demo to a school person or
  from the school to a demo person; help tickets of demos go to the *Demo Leads* team;
  AI requests are capped per demo per day.

## Setting up

1. Build the made-up demo class (on a copy first):
   `SOURCE_COURSE=<class id> DEMO_UNDO=<file> odoo-bin shell ... < scripts/build_demo_class.py`.
   It takes subjects, timetable times, homework, exams and notes of the source class
   and makes a new class, section, sample teacher and twelve made-up students (no email,
   phone or login). `scripts/undo_demo_class.py` deletes it again.
2. Settings > OpenEduCat > Demo Access:
   - Sample Student and Sample Teacher (set by the script; only demo records are allowed);
   - demo length, delete-after days, limits (running demos, registrations a day, AI a day);
   - New Registration Emails (office addresses);
   - **Open Demo Registration** last. Until it is on, the public routes answer 404 `demo_closed`.
3. Emergency stop: *End All Demos Now* (settings) or `POST /api/v1/admin/demo-registrations/end-all`.

## API

Public (no token, rate limited):

| Method | Route | Body |
|---|---|---|
| GET | `/api/v1/demo/options` | |
| POST | `/api/v1/demo/otp-request` | `{email}` |
| POST | `/api/v1/demo/registrations` | `{role, name, email, code, terms_accepted, phone?, organisation?, city?, designation?, child_name?, child_class?, message?}` |
| POST | `/api/v1/demo/registrations/status` | `{reference, email}` |

Office (Bearer token of a back-office admin, academic manager or administrator):

| Method | Route | Body |
|---|---|---|
| GET | `/api/v1/admin/demo-registrations` | `?state&role&q&limit&offset` |
| GET | `/api/v1/admin/demo-registrations/<id>` | |
| POST | `/api/v1/admin/demo-registrations/<id>/approve` | `{days?, username?}` |
| POST | `/api/v1/admin/demo-registrations/<id>/reject` | `{reason}` |
| POST | `/api/v1/admin/demo-registrations/<id>/extend` | `{days?}` |
| POST | `/api/v1/admin/demo-registrations/<id>/revoke` | |
| POST | `/api/v1/admin/demo-registrations/end-all` | |
| GET | `/api/v1/admin/demo-settings` | |
| POST | `/api/v1/admin/demo-settings/update` | `{registration_open?, demo_days?, purge_days?, max_active?, max_per_day?, ai_calls_per_day?, notify_emails?, template_student_id?, template_teacher_id?}` |

A demo account's `/api/v1/auth/me` (and the login response) carries
`demo: {expires_at, days_left, reference}`. After the end, every app call and the
login answer **403 `demo_expired`**. A wrong password still gets the usual 401.
A route outside the demo answers **403 `demo_not_available`**.
