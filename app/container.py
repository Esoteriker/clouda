"""The object graph of one running application (what Spring's IoC container wired up)."""

from __future__ import annotations

from dataclasses import dataclass

from app.core.config import Settings
from app.services.auth_service import AuthService
from app.services.email_service import EmailService
from app.services.job_service import JobService
from app.services.log_ingest import LogIngestService
from app.services.log_registry import JobLogRegistry
from app.services.log_stream import LogStreamService
from app.services.project_service import ProjectService
from app.services.tools.registry import ToolClientRegistry
from app.services.verification import VerificationCodeStore


@dataclass
class Services:
    settings: Settings
    auth: AuthService
    projects: ProjectService
    jobs: JobService
    tools: ToolClientRegistry
    email: EmailService
    codes: VerificationCodeStore
    log_registry: JobLogRegistry
    log_stream: LogStreamService
    log_ingest: LogIngestService
