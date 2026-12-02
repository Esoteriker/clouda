"""Application-level behaviour: API contract, docs, error envelope, CORS, context path, database bootstrap."""

from __future__ import annotations

import re
from contextlib import asynccontextmanager

import pytest
from sqlalchemy import select

from app.db.init_db import ROOT_USER_ID, create_tables, seed_root_user
from app.models.enums import UserRole
from app.models.user import User
from tests.conftest import ROOT_EMAIL, ROOT_PASSWORD, Ctx, api, cookie_attrs, find_cookie, running_app

# Every route of the three Spring controllers (path variables normalised to "{}").
EXPECTED_ENDPOINTS = {
    # AuthController
    ("POST", "/api/auth/register"), ("POST", "/api/auth/login"), ("POST", "/api/auth/logout"),
    ("PUT", "/api/auth/update"), ("PUT", "/api/auth/change-password"), ("POST", "/api/auth/forgot-password"),
    ("POST", "/api/auth/refresh-token"), ("POST", "/api/auth/verify-reset-code"), ("POST", "/api/auth/invite"),
    ("GET", "/api/auth/users"), ("PUT", "/api/auth/users/{}/credit"), ("PUT", "/api/auth/users/{}/role"),
    ("PUT", "/api/auth/{}/update-profile"), ("GET", "/api/auth/{}/profile"),
    # ProjectController
    ("POST", "/api/projects/create-project"), ("POST", "/api/projects/save-project"),
    ("POST", "/api/projects/delta-save-project"), ("PUT", "/api/projects/{}/rename"), ("GET", "/api/projects/{}"),
    ("GET", "/api/projects/user/{}"), ("DELETE", "/api/projects/delete"), ("POST", "/api/projects/copy"),
    ("POST", "/api/projects/{}/reboot"),
    # JobController
    ("GET", "/api/jobs/{}"), ("GET", "/api/jobs/project/{}/jobs"), ("GET", "/api/jobs/user/{}/jobs"),
    ("POST", "/api/jobs/openJob/{}"), ("GET", "/api/jobs/jobInfo/{}"), ("DELETE", "/api/jobs/delete"),
    ("GET", "/api/jobs/{}/logs/stream"), ("GET", "/api/jobs/output/svg/preview"),
    ("GET", "/api/jobs/output/svg/download"),
}

# The only endpoints that work without a login: the sign-in flow and the log stream (public by default because the
# browser's EventSource cannot refresh the access token - see LOG_STREAM_REQUIRES_LOGIN). Everything else, in
# particular invite, openJob, jobInfo and the two SVG endpoints, needs a login.
PUBLIC_ENDPOINTS = {
    ("POST", "/api/auth/register"), ("POST", "/api/auth/login"),
    ("POST", "/api/auth/forgot-password"), ("POST", "/api/auth/verify-reset-code"),
    ("POST", "/api/auth/refresh-token"),
    ("GET", "/api/jobs/{}/logs/stream"),
}

HTTP_METHODS = {"get", "put", "post", "delete", "patch"}


def _normalise(path: str) -> str:
    return re.sub(r"\{[^}]+\}", "{}", path.removeprefix("/backend"))


async def _openapi(ctx: Ctx) -> dict:
    response = await ctx.client.get(api("/v3/api-docs"))
    assert response.status_code == 200
    return response.json()


# ---------------------------------------------------------------------------------------- contract
async def test_the_api_has_exactly_the_endpoints_of_the_spring_controllers(ctx: Ctx):
    doc = await _openapi(ctx)
    actual = {(m.upper(), _normalise(p)) for p, ops in doc["paths"].items() for m in ops if m in HTTP_METHODS}
    assert actual == EXPECTED_ENDPOINTS
    assert len(EXPECTED_ENDPOINTS) == 32


async def test_only_the_sign_in_endpoints_and_the_log_stream_are_public(ctx: Ctx):
    doc = await _openapi(ctx)
    secured = {
        (m.upper(), _normalise(p))
        for p, ops in doc["paths"].items()
        for m, op in ops.items()
        if m in HTTP_METHODS and op.get("security")
    }
    assert EXPECTED_ENDPOINTS - secured == PUBLIC_ENDPOINTS


async def test_swagger_ui_and_openapi_live_at_the_springdoc_urls(ctx: Ctx):
    for path in ("/swagger-ui", "/swagger-ui/index.html"):
        response = await ctx.client.get(api(path))
        assert response.status_code == 200, path
        assert response.headers["content-type"].startswith("text/html")
        assert "/backend/v3/api-docs" in response.text

    doc = await _openapi(ctx)
    assert doc["info"]["title"] == "ClouDA API Documents"
    assert doc["components"]["securitySchemes"]["bearer-jwt"] == {
        "type": "http", "scheme": "bearer", "bearerFormat": "JWT",
    }


async def test_health_endpoint(ctx: Ctx):
    assert (await ctx.client.get(api("/health"))).json() == {"status": "ok"}


# ---------------------------------------------------------------------------------------- errors
async def test_unknown_routes_and_methods_use_the_error_envelope(ctx: Ctx):
    missing = await ctx.client.get(api("/api/nothing-here"))
    assert missing.status_code == 404 and set(missing.json()) == {"code", "message", "timestamp"}
    wrong_method = await ctx.client.get(api("/api/auth/login"))
    assert wrong_method.status_code == 405 and wrong_method.json()["code"] == 405
    assert (await ctx.client.get("/api/auth/login")).status_code == 404  # nothing lives outside the context path


async def test_unexpected_errors_become_a_500_that_carries_the_message(admin: Ctx, monkeypatch):
    async def boom(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(admin.services.projects, "get_by_id", boom)
    response = await admin.client.get(api("/api/projects/anything"))
    assert response.status_code == 500
    body = response.json()
    assert body["code"] == 500 and body["message"] == "Server error: boom" and "timestamp" in body


async def test_database_errors_do_not_leak_sql_to_clients(admin: Ctx, monkeypatch):
    from sqlalchemy.exc import OperationalError

    async def broken(*args, **kwargs):
        raise OperationalError("SELECT secret FROM users WHERE password = 'hunter2'", {}, Exception("driver details"))

    monkeypatch.setattr(admin.services.projects, "get_by_id", broken)
    response = await admin.client.get(api("/api/projects/anything"))
    assert response.status_code == 500
    assert response.json()["message"] == "Server error: database operation failed"
    assert "hunter2" not in response.text and "SELECT" not in response.text


# ---------------------------------------------------------------------------------------- CORS
async def _preflight(client, origin: str):
    return await client.options(
        api("/api/projects/p"),
        headers={"Origin": origin, "Access-Control-Request-Method": "GET", "Access-Control-Request-Headers": "content-type"},
    )


async def test_cors_is_not_enabled_by_default(ctx: Ctx):
    # nginx adds the CORS headers in production; the app must not add a second set
    response = await _preflight(ctx.client, "https://a.test")
    assert "access-control-allow-origin" not in response.headers


async def test_cors_can_be_enabled_for_local_development(tmp_path):
    async with running_app(tmp_path, cors_origins="https://a.test,http://localhost:3000") as ctx:
        allowed = await _preflight(ctx.client, "http://localhost:3000")
        assert allowed.status_code == 200
        assert allowed.headers["access-control-allow-origin"] == "http://localhost:3000"
        assert allowed.headers["access-control-allow-credentials"] == "true"

        actual = await ctx.client.get(api("/health"), headers={"Origin": "https://a.test"})
        assert actual.headers["access-control-allow-origin"] == "https://a.test"

        denied = await _preflight(ctx.client, "https://evil.test")
        assert "access-control-allow-origin" not in denied.headers


# ---------------------------------------------------------------------------------------- context path
async def test_test_profile_lives_under_backend_test(tmp_path):
    async with running_app(tmp_path, app_env="test") as ctx:
        login = {"email": ROOT_EMAIL, "password": ROOT_PASSWORD}
        response = await ctx.client.post("/backend-test/api/auth/login", json=login)
        assert response.status_code == 200
        assert cookie_attrs(find_cookie(response, "refresh_token"))["path"] == "/backend-test/api/auth/refresh-token"
        assert (await ctx.client.get("/backend-test/swagger-ui")).status_code == 200
        assert (await ctx.client.post("/backend/api/auth/login", json=login)).status_code == 404


async def test_the_context_path_can_be_removed(tmp_path):
    async with running_app(tmp_path, context_path="") as ctx:
        response = await ctx.client.post("/api/auth/login", json={"email": ROOT_EMAIL, "password": ROOT_PASSWORD})
        assert response.status_code == 200
        assert cookie_attrs(find_cookie(response, "refresh_token"))["path"] == "/api/auth/refresh-token"
        assert (await ctx.client.get("/v3/api-docs")).status_code == 200
        assert (await ctx.client.get("/health")).status_code == 200


async def test_cookie_flags_can_be_relaxed_for_plain_http_development(tmp_path):
    async with running_app(tmp_path, cookie_secure=False, cookie_samesite="lax") as ctx:
        response = await ctx.login()
        access = cookie_attrs(find_cookie(response, "access_token"))
        assert "secure" not in access and access["samesite"].lower() == "lax" and "httponly" in access


# ---------------------------------------------------------------------------------------- database bootstrap
async def _all_users(ctx: Ctx) -> list[User]:
    async with ctx.app.state.session_factory() as session:
        return list((await session.scalars(select(User))).all())


async def test_the_default_administrator_is_seeded_like_data_sql(ctx: Ctx):
    [root] = await _all_users(ctx)
    assert (root.id, root.email, root.username, root.role, root.cpu_credit) == (
        ROOT_USER_ID, "root@example.com", "root", UserRole.ADMIN, 100,
    )
    assert root.password.startswith("$2b$10$") and ROOT_PASSWORD not in root.password


async def test_the_administrator_is_only_created_with_an_explicit_password(tmp_path):
    """There is no built-in default password."""
    (tmp_path / "none").mkdir()
    with pytest.raises(RuntimeError, match="ROOT_PASSWORD"):
        async with running_app(tmp_path / "none", root_password=None):
            pass
    (tmp_path / "short").mkdir()
    with pytest.raises(RuntimeError, match="at least 8"):
        async with running_app(tmp_path / "short", root_password="short"):
            pass


async def test_an_existing_administrator_needs_no_password_on_later_starts(tmp_path):
    async with running_app(tmp_path):  # the first start creates the administrator
        pass
    async with running_app(tmp_path, root_password=None) as ctx:  # restart: SQL_INIT_MODE=always, no password given
        await ctx.login()  # the administrator from before is still there


async def test_seeding_is_idempotent(ctx: Ctx):
    await seed_root_user(ctx.app.state.session_factory, ctx.settings)
    await create_tables(ctx.app.state.engine)  # create_all must not mind existing tables either
    assert len(await _all_users(ctx)) == 1
    await ctx.login()


async def test_nothing_is_seeded_unless_asked_to(tmp_path):
    async with running_app(tmp_path, sql_init_mode="never") as ctx:
        assert await _all_users(ctx) == []
        response = await ctx.client.post(api("/api/auth/login"), json={"email": ROOT_EMAIL, "password": ROOT_PASSWORD})
        assert response.status_code == 404


async def test_the_seeded_administrator_is_configurable(tmp_path):
    async with running_app(tmp_path, root_email="boss@clouda.test", root_password="a-better-secret") as ctx:
        ok = await ctx.client.post(api("/api/auth/login"), json={"email": "boss@clouda.test", "password": "a-better-secret"})
        assert ok.status_code == 200 and ok.json()["role"] == "ADMIN"
        old = await ctx.client.post(api("/api/auth/login"), json={"email": ROOT_EMAIL, "password": ROOT_PASSWORD})
        assert old.status_code == 404


async def test_seeding_does_not_trip_over_an_existing_user_with_the_same_email(tmp_path):
    async with running_app(tmp_path, sql_init_mode="never") as ctx:
        await ctx.create_user(ROOT_EMAIL)
        await seed_root_user(ctx.app.state.session_factory, ctx.settings)  # must neither crash nor add a second user
        [only] = await _all_users(ctx)
        assert only.role == UserRole.GUEST


class _FlakyEngine:
    """Fails to connect ``failures`` times, then behaves."""

    def __init__(self, failures: int) -> None:
        self.failures, self.attempts = failures, 0

    @asynccontextmanager
    async def begin(self):
        self.attempts += 1
        if self.attempts <= self.failures:
            raise ConnectionRefusedError("database is not accepting connections yet")

        class _Connection:
            async def run_sync(self, fn):
                return None

        yield _Connection()


async def test_table_creation_waits_for_a_database_that_is_still_starting():
    engine = _FlakyEngine(failures=2)
    await create_tables(engine, attempts=5, delay=0)
    assert engine.attempts == 3


async def test_table_creation_gives_up_eventually():
    engine = _FlakyEngine(failures=99)
    with pytest.raises(ConnectionRefusedError):
        await create_tables(engine, attempts=3, delay=0)
    assert engine.attempts == 3
