"""Application factory.

Run with ``uvicorn app.main:create_app --factory --port 8080`` (see README).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.openapi.docs import get_swagger_ui_html

from app.api import auth, jobs, projects
from app.container import Services
from app.core.config import Settings
from app.core.errors import register_exception_handlers
from app.core.logging import configure_logging
from app.core.security import JwtService
from app.db.init_db import init_database
from app.db.session import build_engine, build_session_factory
from app.services.auth_service import AuthService
from app.services.email_service import EmailService, EmailTransport
from app.services.job_service import JobService
from app.services.log_ingest import LogIngestService
from app.services.log_registry import JobLogRegistry
from app.services.log_stream import LogStreamService
from app.services.project_service import ProjectService
from app.services.rabbit_consumer import RabbitLogConsumer
from app.services.tools.registry import ToolClientRegistry
from app.services.verification import VerificationCodeStore
from app.utils.tasks import wait_for_background_tasks

logger = logging.getLogger(__name__)

VERIFICATION_CLEANUP_INTERVAL_SECONDS = 30 * 60  # @Scheduled(fixedRate = 1800000)
SHUTDOWN_TASK_GRACE_SECONDS = 10

# The tools service sits behind something that dislikes the default client signature, so the Spring app
# presented itself as curl; keep doing that.
TOOLS_HEADERS = {"Content-Type": "application/json", "User-Agent": "curl/7.64.1", "Accept": "application/json"}


async def _cleanup_verification_codes(codes: VerificationCodeStore) -> None:
    while True:
        await asyncio.sleep(VERIFICATION_CLEANUP_INTERVAL_SECONDS)
        removed = codes.cleanup_expired()
        if removed:
            logger.debug("Removed %d expired verification codes", removed)


def create_app(
    settings: Settings | None = None,
    *,
    tools_transport: httpx.AsyncBaseTransport | None = None,
    email_transport: EmailTransport | None = None,
) -> FastAPI:
    """Build the application.

    ``tools_transport`` / ``email_transport`` replace the real HTTP / SMTP transports (used by the tests).
    """
    settings = settings or Settings()
    configure_logging(settings.log_level)
    context = settings.resolved_context_path

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        engine = build_engine(settings)
        session_factory = build_session_factory(engine)
        app.state.engine = engine
        app.state.session_factory = session_factory
        try:
            await init_database(engine, session_factory, settings)
        except BaseException:
            await engine.dispose()  # a failed start-up must not leave the connection pool behind
            raise
        if not settings.frontend_url:
            logger.warning("FRONTEND_URL is not set: invitation links will not point to the frontend")

        http = httpx.AsyncClient(
            base_url=settings.tools_base_url,
            headers=TOOLS_HEADERS,
            timeout=settings.tools_timeout_seconds,
            transport=tools_transport,
        )
        codes = VerificationCodeStore()
        email = EmailService(settings, transport=email_transport)
        tools = ToolClientRegistry.default(http)
        log_registry = JobLogRegistry(settings.max_logs_per_job)
        jobs_service = JobService(
            settings=settings, session_factory=session_factory, tools=tools, logs=log_registry, email=email
        )
        app.state.services = Services(
            settings=settings,
            auth=AuthService(
                settings=settings, session_factory=session_factory, jwt=JwtService(settings.jwt_secret),
                email=email, codes=codes,
            ),
            projects=ProjectService(session_factory),
            jobs=jobs_service,
            tools=tools,
            email=email,
            codes=codes,
            log_registry=log_registry,
            log_stream=LogStreamService(log_registry),
            log_ingest=LogIngestService(log_registry, jobs_service),
        )

        consumer: RabbitLogConsumer | None = None
        if settings.rabbitmq_enabled:
            consumer = RabbitLogConsumer(settings, app.state.services.log_ingest.on_log)
            consumer.start()
        else:
            logger.warning("RABBITMQ_ENABLED=false: job logs will not be received")
        cleanup = asyncio.create_task(_cleanup_verification_codes(codes), name="verification-code-cleanup")

        logger.info("Application started (context path '%s')", context or "/")
        try:
            yield
        finally:
            cleanup.cancel()
            if consumer is not None:
                await consumer.stop()
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(wait_for_background_tasks(), timeout=SHUTDOWN_TASK_GRACE_SECONDS)
            await http.aclose()
            await engine.dispose()
            logger.info("Application stopped")

    app = FastAPI(
        title="ClouDA API Documents",
        version="1.0",
        description="API documentation for ClouDA backend application",
        docs_url=None,
        redoc_url=None,
        openapi_url=f"{context}/v3/api-docs",
        lifespan=lifespan,
    )
    app.state.settings = settings

    register_exception_handlers(app)
    if settings.cors_origin_list:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=settings.cors_origin_list,
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
        )

    app.include_router(auth.router, prefix=f"{context}/api/auth")
    app.include_router(projects.router, prefix=f"{context}/api/projects")
    app.include_router(jobs.router, prefix=f"{context}/api/jobs")

    @app.get(f"{context}/swagger-ui", include_in_schema=False)
    @app.get(f"{context}/swagger-ui/index.html", include_in_schema=False)
    async def swagger_ui():  # same URLs as springdoc
        return get_swagger_ui_html(openapi_url=f"{context}/v3/api-docs", title="ClouDA API Documents")

    @app.get(f"{context}/health", include_in_schema=False)
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    return app
