"""Transactional emails (port of ``EmailServiceImpl``): Jinja2 HTML + plain-text fallback over SMTP."""

from __future__ import annotations

import enum
import logging
from collections.abc import Awaitable, Callable, Mapping
from email.message import EmailMessage
from pathlib import Path
from typing import Any

import aiosmtplib
from jinja2 import Environment, FileSystemLoader, select_autoescape

from app.core.config import Settings
from app.utils.tasks import spawn

logger = logging.getLogger(__name__)

TEMPLATE_DIR = Path(__file__).resolve().parent.parent / "templates"

EmailTransport = Callable[[EmailMessage], Awaitable[None]]


class EmailType(enum.Enum):
    """Email kinds: (template name, default subject)."""

    REGISTRATION = ("register", "Complete Registration")
    PASSWORD_RESET = ("reset-password", "Password Reset Code")
    JOB_COMPLETED = ("job-completed", "Job Completed")
    JOB_FAILURE = ("job-failure", "Job Failed")
    JOB_STARTED = ("job-started", "Job Started")

    def __init__(self, template: str, default_subject: str) -> None:
        self.template = template
        self.default_subject = default_subject


class EmailService:
    def __init__(self, settings: Settings, transport: EmailTransport | None = None) -> None:
        self._settings = settings
        self._templates = Environment(
            loader=FileSystemLoader(str(TEMPLATE_DIR)),
            autoescape=select_autoescape(["html"]),
        )
        self._transport: EmailTransport = transport or self._send_via_smtp

    # -- building -------------------------------------------------------------------------------
    @staticmethod
    def plain_text(email_type: EmailType, variables: Mapping[str, Any]) -> str:
        if email_type is EmailType.PASSWORD_RESET:
            return f"Your password reset code is: {variables.get('verificationCode')}"
        action_url = variables.get("actionUrl")
        return f"Please visit: {action_url}" if action_url is not None else email_type.default_subject

    def render_html(self, email_type: EmailType, variables: Mapping[str, Any]) -> str:
        template = self._templates.get_template(f"{email_type.template}.html")
        return template.render(title=email_type.default_subject, **variables)

    def build_message(self, email_type: EmailType, to: str, variables: Mapping[str, Any]) -> EmailMessage:
        message = EmailMessage()
        sender = self._settings.smtp_from or self._settings.smtp_username
        if sender:
            message["From"] = sender
        message["To"] = to
        message["Subject"] = email_type.default_subject
        message.set_content(self.plain_text(email_type, variables))
        message.add_alternative(self.render_html(email_type, variables), subtype="html")
        return message

    # -- sending --------------------------------------------------------------------------------
    async def send_email(self, email_type: EmailType, to: str, variables: Mapping[str, Any]) -> None:
        await self._transport(self.build_message(email_type, to, variables))

    def send_email_in_background(self, email_type: EmailType, to: str, variables: Mapping[str, Any]) -> None:
        """Fire and forget (``@Async``): the caller never waits for, or fails because of, the mail server."""
        spawn(self._send_logged(email_type, to, variables), name=f"email-{email_type.name}")

    async def _send_logged(self, email_type: EmailType, to: str, variables: Mapping[str, Any]) -> None:
        try:
            await self.send_email(email_type, to, variables)
        except Exception:
            logger.exception("Failed to send %s email to %s", email_type.name, to)

    async def _send_via_smtp(self, message: EmailMessage) -> None:
        s = self._settings
        if not s.smtp_username or not s.smtp_password:
            logger.warning("SMTP is not configured; not sending '%s' to %s", message["Subject"], message["To"])
            return
        await aiosmtplib.send(
            message,
            hostname=s.smtp_host,
            port=s.smtp_port,
            username=s.smtp_username,
            password=s.smtp_password,
            start_tls=True,  # smtp.starttls.required=true in the Spring config
            timeout=30,
        )
