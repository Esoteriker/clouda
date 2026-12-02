from __future__ import annotations

import pytest

from app.services import email_service as email_module
from app.services.email_service import EmailService, EmailType
from app.utils.tasks import wait_for_background_tasks
from tests.conftest import Mailbox, make_settings

ACCENTS = {
    EmailType.JOB_COMPLETED: "#27ae60",
    EmailType.JOB_FAILURE: "#e74c3c",
    EmailType.JOB_STARTED: "#7B7BE1",
    EmailType.REGISTRATION: "#4A90E2",
    EmailType.PASSWORD_RESET: "#E94E77",
}


@pytest.fixture
def service(tmp_path):
    mailbox = Mailbox()
    return EmailService(make_settings(tmp_path, smtp_username="clouda@example.com"), transport=mailbox.send), mailbox


def html_of(service: EmailService, email_type: EmailType, **variables) -> str:
    return service.render_html(email_type, variables)


# ---------------------------------------------------------------------------------------- content
def test_subjects_and_templates_match_the_spring_enum():
    assert [(t.template, t.default_subject) for t in EmailType] == [
        ("register", "Complete Registration"),
        ("reset-password", "Password Reset Code"),
        ("job-completed", "Job Completed"),
        ("job-failure", "Job Failed"),
        ("job-started", "Job Started"),
    ]


@pytest.mark.parametrize("email_type", list(EmailType))
def test_every_template_renders_with_its_accent_colour(service, email_type):
    svc, _ = service
    html = html_of(svc, email_type, actionUrl="https://x.test/go", verificationCode="123456")
    assert html.startswith("<!DOCTYPE html>")
    assert ACCENTS[email_type] in html
    assert "{{" not in html and "{%" not in html  # nothing was left unrendered


@pytest.mark.parametrize(
    "email_type, button",
    [
        (EmailType.JOB_COMPLETED, "View output and logs"),
        (EmailType.JOB_FAILURE, "View details"),
        (EmailType.JOB_STARTED, "View logs"),
        (EmailType.REGISTRATION, "Verify Email"),
    ],
)
def test_action_emails_link_to_the_action_url(service, email_type, button):
    svc, _ = service
    html = html_of(svc, email_type, actionUrl="https://x.test/go?a=1")
    assert button in html
    assert html.count('href="https://x.test/go?a=1"') == 2  # the button and the copy-paste link


def test_default_and_custom_result_messages(service):
    svc, _ = service
    assert "Your job has finished successfully." in html_of(svc, EmailType.JOB_COMPLETED, actionUrl="u")
    assert "Your job has failed." in html_of(svc, EmailType.JOB_FAILURE, actionUrl="u")
    assert "Your job has started successfully." in html_of(svc, EmailType.JOB_STARTED, actionUrl="u")
    assert "All 12 plots done" in html_of(svc, EmailType.JOB_COMPLETED, actionUrl="u", resultMessage="All 12 plots done")


def test_reset_code_email_shows_the_code_and_the_configured_expiry(service):
    svc, _ = service
    html = html_of(svc, EmailType.PASSWORD_RESET, verificationCode="482913", expirationMinutes=7)
    assert "482913" in html and "7 minutes" in html
    assert "3 minutes" in html_of(svc, EmailType.PASSWORD_RESET, verificationCode="1")  # falls back to the default


def test_values_are_html_escaped(service):
    svc, _ = service
    html = html_of(svc, EmailType.JOB_COMPLETED, actionUrl='https://x.test/?a=1&b="2"<script>')
    assert "<script>" not in html and "&amp;" in html and "&lt;script&gt;" in html
    reset = html_of(svc, EmailType.PASSWORD_RESET, verificationCode="<b>boom</b>")
    assert "<b>boom</b>" not in reset and "&lt;b&gt;boom&lt;/b&gt;" in reset


def test_plain_text_fallbacks():
    assert EmailService.plain_text(EmailType.PASSWORD_RESET, {"verificationCode": "123456"}) == (
        "Your password reset code is: 123456"
    )
    for email_type in (EmailType.REGISTRATION, EmailType.JOB_COMPLETED, EmailType.JOB_FAILURE, EmailType.JOB_STARTED):
        assert EmailService.plain_text(email_type, {"actionUrl": "https://x.test"}) == "Please visit: https://x.test"
        assert EmailService.plain_text(email_type, {}) == email_type.default_subject


# ---------------------------------------------------------------------------------------- message + sending
def test_message_is_multipart_with_text_and_html(service):
    svc, _ = service
    message = svc.build_message(EmailType.JOB_STARTED, "user@x.com", {"actionUrl": "https://x.test"})
    assert message["To"] == "user@x.com"
    assert message["From"] == "clouda@example.com"  # defaults to the SMTP account
    assert message["Subject"] == "Job Started"
    assert message.get_content_type() == "multipart/alternative"
    assert message.get_body(preferencelist=("plain",)).get_content().strip() == "Please visit: https://x.test"
    assert "View logs" in message.get_body(preferencelist=("html",)).get_content()


def test_explicit_from_address_wins(tmp_path):
    svc = EmailService(make_settings(tmp_path, smtp_username="login@x.com", smtp_from="noreply@x.com"))
    assert svc.build_message(EmailType.JOB_STARTED, "u@x.com", {})["From"] == "noreply@x.com"


async def test_send_email_uses_the_transport(service):
    svc, mailbox = service
    await svc.send_email(EmailType.REGISTRATION, "new@x.com", {"actionUrl": "https://x.test"})
    assert [m["To"] for m in mailbox.messages] == ["new@x.com"]


async def test_background_sending_never_raises_into_the_caller(tmp_path, caplog):
    async def broken_transport(message):
        raise ConnectionError("smtp is down")

    svc = EmailService(make_settings(tmp_path), transport=broken_transport)
    svc.send_email_in_background(EmailType.JOB_COMPLETED, "u@x.com", {"actionUrl": "https://x.test"})
    await wait_for_background_tasks()  # completes normally; the failure is only logged
    assert any("Failed to send JOB_COMPLETED email to u@x.com" in r.getMessage() for r in caplog.records)


async def test_without_smtp_credentials_nothing_is_sent(tmp_path, monkeypatch):
    async def must_not_be_called(*args, **kwargs):
        raise AssertionError("SMTP must not be contacted without credentials")

    monkeypatch.setattr(email_module.aiosmtplib, "send", must_not_be_called)
    svc = EmailService(make_settings(tmp_path))  # default (real) transport, no username/password
    await svc.send_email(EmailType.JOB_STARTED, "u@x.com", {"actionUrl": "https://x.test"})


async def test_smtp_transport_uses_starttls_and_the_configured_account(tmp_path, monkeypatch):
    captured = {}

    async def fake_send(message, **kwargs):
        captured["message"], captured["kwargs"] = message, kwargs

    monkeypatch.setattr(email_module.aiosmtplib, "send", fake_send)
    settings = make_settings(tmp_path, smtp_username="clouda@example.com", smtp_password="app-password")
    await EmailService(settings).send_email(EmailType.JOB_FAILURE, "u@x.com", {"actionUrl": "https://x.test"})

    assert captured["message"]["Subject"] == "Job Failed"
    kwargs = captured["kwargs"]
    assert (kwargs["hostname"], kwargs["port"]) == ("smtp.gmail.com", 587)
    assert kwargs["start_tls"] is True  # smtp.starttls.required=true
    assert (kwargs["username"], kwargs["password"]) == ("clouda@example.com", "app-password")
