"""Test harness: the real application on a temporary SQLite database, with the tools service and SMTP faked."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from email.message import EmailMessage
from typing import Any

import httpx
import pytest_asyncio
from fastapi import FastAPI

from app.container import Services
from app.core.config import Settings
from app.main import create_app
from app.schemas.log import GelfLogEntry, TerminateMessage
from app.schemas.user import RegisterRequest
from app.utils.tasks import wait_for_background_tasks

JWT_SECRET = "unit-test-secret-unit-test-secret-0123456789"
ROOT_EMAIL = "root@example.com"
ROOT_PASSWORD = "root-password-for-tests"
ROOT_ID = "00000000-0000-0000-0000-000000000000"
BASE = "/backend"  # context path of the "dev" profile


class Mailbox:
    """Collects the emails the application would have sent."""

    def __init__(self) -> None:
        self.messages: list[EmailMessage] = []

    async def send(self, message: EmailMessage) -> None:
        self.messages.append(message)

    def to(self, address: str) -> list[EmailMessage]:
        return [m for m in self.messages if m["To"] == address]

    def html_of(self, message: EmailMessage) -> str:
        part = message.get_body(preferencelist=("html",))
        return part.get_content() if part is not None else ""


@dataclass
class FakeTools:
    """A scriptable stand-in for the external tools service.

    ``routes`` maps ``"METHOD /path"`` to a response (or a callable returning one); ``calls`` records requests.
    By default ``POST /<tool>/openJob`` answers ``{"jobId": "<tool>-job-<n>"}``.
    """

    routes: dict[str, Any] = field(default_factory=dict)
    calls: list[httpx.Request] = field(default_factory=list)
    _counter: int = 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        key = f"{request.method} {request.url.path}"
        route = self.routes.get(key)
        if route is not None:
            return route(request) if callable(route) else route
        if request.method == "POST" and request.url.path.endswith("/openJob"):
            self._counter += 1
            tool = request.url.path.strip("/").split("/")[0]
            return httpx.Response(200, json={"jobId": f"{tool}-job-{self._counter}"})
        return httpx.Response(404, json={"message": f"no fake route for {key}"})

    def body_of(self, index: int = -1) -> Any:
        return json.loads(self.calls[index].content)


@dataclass
class Ctx:
    app: FastAPI
    client: httpx.AsyncClient
    services: Services
    settings: Settings
    mailbox: Mailbox
    tools: FakeTools

    async def login(self, email: str = ROOT_EMAIL, password: str = ROOT_PASSWORD) -> httpx.Response:
        response = await self.client.post(f"{BASE}/api/auth/login", json={"email": email, "password": password})
        assert response.status_code == 200, response.text
        return response

    async def new_client(self) -> httpx.AsyncClient:
        """A second, independent browser (own cookie jar) against the same app."""
        return _client_for(self.app)

    async def create_user(self, email: str, password: str = "pw-123456", username: str = "someone") -> str:
        """Create a GUEST user directly (bypassing the invitation flow) and return its id."""
        result = await self.services.auth.register(RegisterRequest(username=username, email=email, password=password))
        return result.user.id

    async def settle(self) -> None:
        """Wait for fire-and-forget work (emails, job output) to finish."""
        await wait_for_background_tasks()

    # -- scenario helpers (the caller must be logged in, e.g. via the ``admin`` fixture) ----------
    async def create_project(
        self,
        name: str | None = "Project",
        type: str | None = "WRONoc",
        design: dict | None = None,
        user_id: str = ROOT_ID,
    ) -> str:
        created = await self.client.post(api("/api/projects/create-project"), params={"userId": user_id})
        assert created.status_code == 200, created.text
        project_id = created.json()["projectId"]
        if name is not None or type is not None or design is not None:
            body: dict[str, Any] = {"projectId": project_id, "name": name, "type": type}
            if design is not None:
                body["designJsonData"] = design
            saved = await self.client.post(api("/api/projects/save-project"), json=body)
            assert saved.status_code == 200, saved.text
        return project_id

    async def get_project(self, project_id: str) -> dict:
        response = await self.client.get(api(f"/api/projects/{project_id}"))
        assert response.status_code == 200, response.text
        return response.json()

    async def open_job(self, project_id: str, tool: str = "xtalk", user_id: str = ROOT_ID) -> str:
        response = await self.client.post(
            api(f"/api/jobs/openJob/{tool}"), json={"userId": user_id, "projectId": project_id}
        )
        assert response.status_code == 200, response.text
        return response.json()["jobId"]

    async def finish_job(self, job_id: str, failed: bool = False) -> None:
        """Simulate the tool's final "Exit" log message arriving from RabbitMQ."""
        entry = GelfLogEntry(
            tag="Exit",
            terminate_message=TerminateMessage(exit_state=1 if failed else 0, elapsed_time=1234, num_log_entries=3),
        )
        await self.services.log_ingest.on_log(entry, f"logs.jobs.{job_id}")
        await self.settle()


def _client_for(app: FastAPI) -> httpx.AsyncClient:
    """A browser-like client. https, so ``Secure`` cookies are sent back.

    ``raise_app_exceptions=False``: after answering with a 500, Starlette re-raises the exception for the
    server to log; a real server does not hand that to the client, and neither should the test client.
    """
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    return httpx.AsyncClient(transport=transport, base_url="https://test")


def make_settings(tmp_path, **overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "database_url": f"sqlite+aiosqlite:///{tmp_path / 'test.db'}",
        "jwt_secret": JWT_SECRET,
        "sql_init_mode": "always",
        "root_password": ROOT_PASSWORD,
        "rabbitmq_enabled": False,
        "app_env": "dev",
        "frontend_url": "https://frontend.test",
        "tools_base_url": "http://tools.test",
        "job_log_url": "https://clouda.test/login",
        "log_level": "WARNING",
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


@asynccontextmanager
async def running_app(tmp_path, **settings_overrides: Any) -> AsyncIterator[Ctx]:
    """Start the real application (lifespan included) with faked tools service / SMTP."""
    settings = make_settings(tmp_path, **settings_overrides)
    mailbox = Mailbox()
    tools = FakeTools()
    app = create_app(settings, tools_transport=httpx.MockTransport(tools), email_transport=mailbox.send)
    async with app.router.lifespan_context(app):
        async with _client_for(app) as client:
            yield Ctx(app, client, app.state.services, settings, mailbox, tools)


@pytest_asyncio.fixture
async def ctx(tmp_path) -> AsyncIterator[Ctx]:
    async with running_app(tmp_path) as running:
        yield running


@pytest_asyncio.fixture
async def admin(ctx: Ctx) -> Ctx:
    """``ctx`` with the seeded root administrator logged in (cookies live in ``ctx.client``)."""
    await ctx.login()
    return ctx


def api(path: str) -> str:
    return f"{BASE}{path}"


def find_cookie(response: httpx.Response, name: str) -> str | None:
    for header in response.headers.get_list("set-cookie"):
        if header.startswith(f"{name}="):
            return header
    return None


def cookie_attrs(set_cookie_header: str) -> dict[str, str]:
    """``"a=b; HttpOnly; Max-Age=5"`` -> ``{"httponly": "", "max-age": "5"}`` (attribute names lower-cased)."""
    attrs: dict[str, str] = {}
    for part in set_cookie_header.split(";")[1:]:
        name, _, value = part.strip().partition("=")
        attrs[name.lower()] = value
    return attrs
