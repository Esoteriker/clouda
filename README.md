# ClouDA Backend (FastAPI)

A rewrite of the ClouDA Spring Boot backend in Python / FastAPI.

It is meant as a **drop-in replacement**: same URLs (under `/backend`), same JSON, same cookies, same
PostgreSQL tables, same RabbitMQ queue, same JWT format. The Nuxt frontend and the nginx config work unchanged.

| | Spring Boot version | this version |
|---|---|---|
| Web | Spring MVC + WebFlux client | FastAPI + httpx |
| Persistence | JPA / Hibernate | SQLAlchemy 2 (async) + asyncpg |
| Auth | Spring Security + jjwt | PyJWT + bcrypt (tokens and hashes are interchangeable) |
| Messaging | Spring AMQP | aio-pika |
| Mail | JavaMail + Thymeleaf | aiosmtplib + Jinja2 |
| API docs | springdoc (`/swagger-ui`) | FastAPI OpenAPI, same URLs |

## What it does

- user accounts: invitation-only registration, login with HttpOnly cookies, refresh tokens, password reset by emailed code, roles (`ADMIN`/`GUEST`), CPU credit
- projects: create / save / incremental save / rename / copy / delete / reboot, list with filters and paging
- jobs: start a run on an external tools service (`xtalk`, `bw-opt`, `p2`), follow its logs live (SSE), pick up the result when it ends, SVG output
- emails when a job starts / completes / fails

## Quick start

Requires Python 3.11+, PostgreSQL, and (for job logs) RabbitMQ.

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt            # or requirements-dev.txt to run the tests
cp .env.example .env                       # then edit: database, JWT_SECRET, ...
python -m app                              # http://localhost:8080/backend/swagger-ui
```

With Docker (PostgreSQL + RabbitMQ + backend, same names/ports as the Spring compose file):

```bash
docker network create clouda-shared-net    # once; nginx joins the same network
cp .env.example .env                       # set DB_PASSWORD, RABBITMQ_PASSWORD, JWT_SECRET, ROOT_PASSWORD, TOOLS_BASE_URL ...
docker compose up -d --build
```

> Stop the Spring stack first: both use the container names `clouda-backend`, `b-postgres`, `b-rabbitmq` and ports 8080/5672/54323.

Useful URLs (prefix `/backend`, or `/backend-test` with `APP_ENV=test`):

- `/backend/swagger-ui` – interactive API docs (Swagger UI assets come from a CDN, so the browser needs internet)
- `/backend/v3/api-docs` – OpenAPI JSON
- `/backend/health` – liveness check

## Configuration

Everything is an environment variable (or a line in `.env`). The Spring variable names
(`SPRING_DATASOURCE_URL`, `SPRING_EMAIL_USERNAME`, `SPRING_RABBITMQ_*`, `SPRING_PROFILES_ACTIVE`, `POSTGRES_*` ...)
are accepted as aliases, so the existing `.env`/`stack.env` can be reused. `.env.example` lists them all.

| Variable | Default | Meaning |
|---|---|---|
| `JWT_SECRET` | – (required) | HS256 key, ≥ 32 bytes. Use the Spring value to keep existing sessions valid. |
| `DB_HOST` `DB_PORT` `DB_NAME` `DB_USER` `DB_PASSWORD` | – / 5432 / spring_db / postgres / – | PostgreSQL. Alternatives: `DATABASE_URL`, or the legacy `SPRING_DATASOURCE_*`. |
| `APP_ENV` | `dev` | `dev`/`prod` → URL prefix `/backend`, `test` → `/backend-test`. Override with `CONTEXT_PATH`. |
| `SQL_INIT_MODE` | `never` | `always` makes sure the administrator exists on start-up (what the Spring app's `data.sql` did): it is created only if missing, and that needs `ROOT_PASSWORD`. |
| `ROOT_EMAIL` `ROOT_PASSWORD` | `root@example.com` / – | e-mail and password of that administrator. There is deliberately **no default password**: it must be set (≥ 8 characters) when the administrator has to be created. |
| `FRONTEND_URL` | – | invitation emails link to `<FRONTEND_URL>?invitationToken=…` |
| `SMTP_USERNAME` `SMTP_PASSWORD` (`SMTP_HOST`, `SMTP_PORT`) | – / – / smtp.gmail.com / 587 | STARTTLS. Without credentials no mail is sent. |
| `RABBITMQ_HOST` `_PORT` `_USERNAME` `_PASSWORD` | localhost / 5672 / guest / guest | job logs; `RABBITMQ_ENABLED=false` runs without a broker. |
| `TOOLS_BASE_URL` | `http://localhost:8081` | the external tools service – set it for any real deployment |
| `JOB_LOG_URL` | `http://localhost:3000/login` | link in the job emails (the frontend's login page) – set it for any real deployment |
| `COOKIE_SECURE` `COOKIE_SAMESITE` | `true` / `none` | as in Spring; relax (`false` / `lax`) for plain-http development |
| `CORS_ORIGINS` | – | only needed without nginx (nginx adds the CORS headers in production) |
| `LOG_STREAM_REQUIRES_LOGIN` | `false` | require a login (and ownership of the job) for the log stream – see *Known issues* |

## API

The 32 endpoints of the three Spring controllers, unchanged (`tests/test_app.py` compares the OpenAPI document with them):

- `/api/auth/*` – register, login, logout, refresh-token, forgot-password, verify-reset-code, invite, update, change-password, users (admin), users/{id}/credit|role (admin), {id}/profile, {id}/update-profile
- `/api/projects/*` – create-project, save-project, delta-save-project, {id}, user/{userId}, {id}/rename, delete, copy, {id}/reboot
- `/api/jobs/*` – {id}, project/{id}/jobs, user/{id}/jobs, openJob/{tool}, jobInfo/{tool}, delete, {id}/logs/stream (SSE), output/svg/preview|download

Public (no token): register, login, forgot-password, verify-reset-code, refresh-token and the log stream (see
`LOG_STREAM_REQUIRES_LOGIN`). Everything else needs `Authorization: Bearer <jwt>` or the `access_token` cookie;
`users`, `users/{id}/credit|role` and `invite` additionally need the `ADMIN` role.

### Who may see what

Every project, job and profile belongs to one user. **Its owner and administrators may use it; nobody else.**

| Request | For somebody else's data |
|---|---|
| a project by id: read, save, delta-save, rename, copy, reboot, delete | `404 Project not found` – the same answer as for an id that does not exist |
| a job by id: read, delete, `jobInfo`, SVG preview/download | `404 Job not found` – a job is visible to whoever started it, to the owner of its project, and to administrators |
| `GET /api/jobs/project/{id}/jobs` | `[]`, as for a project that does not exist |
| a profile: `/api/auth/{id}/profile`, `/update-profile` | `404 User not found with id: …` |
| naming another user: `create-project?userId=`, `/projects/user/{id}`, `/jobs/user/{id}/jobs`, the `userId` of `openJob` | `403 Access Denied` |

A refused request changes nothing and never reaches the tools service. The role is read from the database on every
request, so promoting or demoting someone applies to their running session immediately.

Note for the frontend: if its HTTP client treats *every* 401/403 as “the access token expired” and repeats the request
without a retry limit (the current Nuxt client appears to), a request refused with 403 for a real reason is repeated
forever. That is why refusals about a *resource* are 404. The 403 cases above never happen in a UI's normal flows, but
a retry guard (e.g. an `originalRequest._retry` flag) would make it robust.

Error responses keep the old envelope `{"code": 404, "message": "...", "timestamp": "..."}`.

## Running it properly

- **One worker.** The per-job log buffer, the SSE subscribers and the RabbitMQ consumer live in process memory (as in Spring). Do not use `--workers`.
- Logs are buffered per job (newest 1,000,000 lines) and are lost on restart, as before.
- `SIGTERM` closes open log streams after 5 s so a redeploy is not held up by an open browser tab.
- **Schema:** missing tables are created on start-up (like `ddl-auto=update` for a fresh database). Existing tables are never altered, there are no migrations. Use Alembic if the schema is going to change.
- **Switching from the Spring service:** stop it first (two consumers would split the RabbitMQ messages and every email would be sent twice), keep the same database and `JWT_SECRET`, and keep container name `clouda-backend`, port 8080 and prefix `/backend` – then nginx needs no change. Rolling back is starting the Spring service again (it reads the `$2b$` bcrypt hashes written here). Set `TOOLS_BASE_URL` and `JOB_LOG_URL` explicitly (the Spring app had them hard-coded), and `ROOT_PASSWORD` only if the database has no administrator yet.

## Layout

```
app/
  main.py            application factory, start-up/shutdown, routers, docs
  api/               HTTP layer: auth.py, projects.py, jobs.py, deps.py (authentication)
  services/          business logic: auth, project, job, email, log registry/stream/ingest, RabbitMQ consumer, tools/
  repositories/      query builders (filters, sorting, paging)
  models/ schemas/   SQLAlchemy tables / Pydantic request & response models
  core/              settings, JWT + password hashing, error handling
  db/                engine/session, table creation + seed administrator
  templates/         email templates (Jinja2)
tests/               pytest suite
```

| Spring Boot | here |
|---|---|
| `controller/*` | `app/api/*` |
| `service/**/*Impl`, `service/job/tool/*` | `app/services/*`, `app/services/tools/*` |
| `SecurityConfig`, `JwtAuthFilter`, `JwtUtil` | `app/api/deps.py`, `app/core/security.py` |
| `RabbitMqConfig`, `LogListener` | `app/services/rabbit_consumer.py`, `app/services/log_ingest.py` |
| `GlobalExceptionHandler` | `app/core/errors.py` |
| `data.sql` | `app/db/init_db.py` |
| `application-*.properties` | `app/core/config.py`, `.env` |

## Tests

```bash
pip install -r requirements-dev.txt
pytest
```

The suite runs the real application on a temporary SQLite database, with the tools service and SMTP replaced by fakes
(no PostgreSQL / RabbitMQ / network needed). It covers the endpoints, the log pipeline (SSE replay/live/`done`),
RabbitMQ message handling, JWT/bcrypt interoperability with the Spring service, and the configuration rules.

## Differences from the Spring version

Deliberate, small, and listed so nothing is a surprise:

- **Status codes.** Spring answered almost every failure with 500 and `IllegalArgumentException` with 403. Now: 400 invalid input, 401 not authenticated / wrong password, 403 forbidden, 404 not found, 409 conflict (duplicate email, busy project, running job, project still referenced by jobs). The message texts are the same. (The frontend treats 401/403 as "refresh the token", so business errors no longer use 403.)
- A protected endpoint without a token answers **401** (Spring Security's default was 403). Tokens are only validated on endpoints that require authentication (Spring's filter inspected every request, `/login` included).
- `GET /api/auth/users` without `page` works (Spring: 403 from page index −1). `page`/`size` ≤ 0 are coerced as before. Unknown `sortBy` is a 400 (Spring: 500); `sortBy` takes the Java property names (`excutedAt` …) and snake_case.
- Job list filters: `type` now filters by the tool type (Spring compared the entity name and never matched) and `search` matches tool type or project name. `%` and `_` in `search` are literal. Owner emails / project names come from one join instead of one query per row.
- No more `NullPointerException`s: renaming or copying a project that has no name, delta-saving into a design without `elements`. Starting a job validates project and user *before* calling the tool.
- `save-project` also accepts `designJsonData` as a JSON string (the frontend's client allows it).
- SSE: a client that cannot keep up is disconnected and resumes via `Last-Event-ID`; late clients get `done` after the backlog (Spring's check for that never fired). In both cases the connection stays open, which is what the frontend relies on.
- RabbitMQ: a message whose handling fails is retried once, then dropped (Spring requeued such a message forever - e.g. an `Exit` message without `terminateMessage` crashed the listener in a loop). Unparseable messages are dropped immediately, as before. An `Exit` message without `terminateMessage` now marks the job as failed.
- A 500 caused by the database no longer puts SQL text into the response; the `Authorization` header is no longer logged.
- Emails: the reset-code mail shows the configured expiry (3 min) instead of a hard-coded "10 minutes"; two stale phrases were fixed.
- **Access control tightened** (the only behaviour changes that can make a request fail that used to succeed):
  - `PUT /api/auth/update` is limited to the account's owner and administrators. The password reset keeps working: the token from `verify-reset-code` belongs to the account being reset, and the frontend sends that same email. For anyone else the answer is 403 whether or not the account exists, so it cannot be used to probe registered emails.
  - `POST /api/auth/invite` requires a logged-in administrator; `hostMail` is still verified. The frontend only shows the invite form to admins and sends the logged-in user's own address, so nothing changes for it.
  - **Ownership.** Projects, jobs and profiles can only be used by their owner and by administrators (see *Who may see what*). The frontend only ever uses the logged-in user's own id and no page shows other users' data, so nothing changes for it.
  - `openJob`, `jobInfo` and the two SVG endpoints need a login. The frontend calls `openJob` and the SVG endpoints through its session-aware HTTP client (`jobInfo` is not used by it at all).
- **No built-in credentials or addresses.** There is no default administrator password: with `SQL_INIT_MODE=always`, `ROOT_PASSWORD` must be set when the administrator has to be created (an existing administrator is left alone). `TOOLS_BASE_URL` and `JOB_LOG_URL` default to localhost; set them for a real deployment.
- Added: `/backend/health`, optional CORS, `DB_*` settings, configurable seed administrator.
- Not ported (dead code in Spring): `CADHelper`, `SvgExtractor.saveSvgToFile`, the unused tool parameter builders and `ICrossTalkToolClient`.

## Known limitations

- The log stream (`GET /api/jobs/{id}/logs/stream`) needs no login by default: the frontend's `EventSource` cannot refresh the 30-minute access token, so requiring one would cut a long job's log view off the first time the browser reconnects after the token expired (and it would break `curl` debugging). Job ids are only shown to the job's owner and to administrators, and the tools service chooses them. Where the frontend and the API share an origin (the nginx setup) the browser sends the session cookie, so `LOG_STREAM_REQUIRES_LOGIN=true` works there and also checks that the job is the caller's; a cross-origin development setup would additionally need `new EventSource(url, { withCredentials: true })`.
- Login, `change-password` and the 6-digit reset code (valid for 3 minutes) have no rate limit; login / forgot-password tell whether an email is registered.
- Access and refresh tokens are not distinguishable (an access token works as a refresh token) and there is no server-side revocation.
- A finished `bw-opt` / `p2` job replaces the project's whole design with the tool output, which drops `libraries`.

## License

Apache License 2.0, the same as the Spring version. See [LICENSE](LICENSE).
