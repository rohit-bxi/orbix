# Orbix Demo Access

Self-registration for a time-limited demo login (student, teacher or parent).
**Install it only on the demo database, never on a school's live one.**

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

## Setting up the demo database

1. Create a separate database (for example `orbix_demo`) with made-up school data only:
   classes, sections, subjects, one well-filled sample student (attendance, homework,
   published marksheet) and one sample teacher (subjects, sections or timetable).
2. Install `bxi_demo_access` on that database only.
3. Settings > OpenEduCat > Demo Access:
   - Sample Student and Sample Teacher;
   - demo length and delete-after days;
   - New Registration Emails (office addresses);
   - an outgoing mail server and the company email (codes and passwords go by email);
   - **Open Demo Registration** last. Until it is on, the public routes answer 404 `demo_closed`.
4. Serve the database on its own host name (for example `demo.orbixschools.com`) with
   `dbfilter` so that host reaches only the demo database.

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
| GET | `/api/v1/admin/demo-settings` | |
| POST | `/api/v1/admin/demo-settings/update` | `{registration_open?, demo_days?, purge_days?, notify_emails?, template_student_id?, template_teacher_id?}` |

A demo account's `/api/v1/auth/me` (and the login response) carries
`demo: {expires_at, days_left, reference}`. After the end, every app call and the
login answer **403 `demo_expired`**. A wrong password still gets the usual 401.
