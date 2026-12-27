"""Sends account emails. Links are created here, so they are never stored or logged."""

import asyncio
import smtplib
import ssl
from collections.abc import Callable, Mapping
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid
from uuid import UUID

import structlog
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from autopilot_server.config import WorkerSettings
from autopilot_server.db import jobs
from autopilot_server.db.context import set_organization
from autopilot_server.security import digest, new_token

log = structlog.stdlib.get_logger(__name__)
PRODUCT = "AI Lab Autopilot"
TIMEOUT_SECONDS = 15
Send = Callable[[WorkerSettings, EmailMessage], None]

SUBJECTS: Mapping[str, str] = {
    "password_reset": f"Reset your {PRODUCT} password",
    "email_verification": "Confirm your email address",
    "password_changed": f"Your {PRODUCT} password was changed",
    "invitation": f"You are invited to {PRODUCT}",
}
TEXTS: Mapping[str, str] = {
    "password_reset": """\
Someone asked to reset the password of your account. To choose a new one, open:

{link}

The link works once, for one hour. If you use two-step verification, you still need it.
If this was not you, ignore this email. Your password stays the same.
""",
    "email_verification": """\
Someone created an account with this address. To confirm that it is yours, open:

{link}

The link works for 7 days. If this was not you, ignore this email.
""",
    "password_changed": """\
The password of your account was changed, and other devices were signed out.

If this was not you, choose a new password now with "Forgot your password?" on
{link}
and tell your administrator.
""",
    "invitation": """\
You are invited to join "{organization}". To accept, open:

{link}

The link works once. If you did not expect it, ignore this email.
""",
}
PAGES: Mapping[str, str] = {
    "password_reset": "/reset-password#",
    "email_verification": "/verify-email#",
    "invitation": "/invite#",
}


class MailFailed(Exception):
    """Carries only a short reason, because SMTP errors contain addresses."""


def deliver(settings: WorkerSettings, message: EmailMessage) -> None:
    host, port = settings.smtp_host, settings.smtp_port
    server: smtplib.SMTP
    if settings.smtp_security == "tls":
        context = ssl.create_default_context()
        server = smtplib.SMTP_SSL(host, port, timeout=TIMEOUT_SECONDS, context=context)
    else:
        server = smtplib.SMTP(host, port, timeout=TIMEOUT_SECONDS)
    with server:
        if settings.smtp_security == "starttls":
            server.starttls(context=ssl.create_default_context())
        if settings.smtp_username:
            server.login(settings.smtp_username, settings.smtp_password.get_secret_value())
        server.send_message(message)


def compose(settings: WorkerSettings, kind: str, to: str, **values: str) -> EmailMessage:
    message = EmailMessage()
    message["Subject"] = SUBJECTS[kind]
    message["From"] = formataddr((PRODUCT, settings.mail_from))
    message["To"] = to
    message["Date"] = formatdate()
    message["Message-ID"] = make_msgid(domain=settings.mail_from.rpartition("@")[2])
    # Asks mail servers not to answer with "I am on holiday".
    message["Auto-Submitted"] = "auto-generated"
    message.set_content(TEXTS[kind].format(**values))
    return message


class Mailer:
    def __init__(self, settings: WorkerSettings, send: Send = deliver) -> None:
        self._settings = settings
        self._send = send

    async def handle(self, engine: AsyncEngine, job: jobs.Job) -> None:
        if not self._settings.smtp_host:
            raise MailFailed("not_set_up")
        kind = job.kind.removeprefix("mail.")
        web = self._settings.web_url
        token = new_token()
        link = f"{web}{PAGES[kind]}{token}" if kind in PAGES else f"{web}/sign-in"
        values = {"link": link}
        async with engine.begin() as conn:
            if kind == "invitation":
                if job.org_id is None:
                    raise ValueError("invitation without an organization")
                await set_organization(conn, job.org_id)
                row = (
                    await conn.execute(
                        text("SELECT email, org_name FROM create_invitation_link(:id, :hash)"),
                        {"id": UUID(job.payload["invitation_id"]), "hash": digest(token)},
                    )
                ).one_or_none()
                address = row.email if row else None
                values["organization"] = row.org_name if row else ""
            elif job.payload["user_id"] is None:
                return
            else:
                parameters: dict[str, object] = {"user": UUID(job.payload["user_id"])}
                statement = "SELECT account_address(:user)"
                if kind in PAGES:
                    statement = "SELECT create_account_link(:user, :kind, :hash)"
                    parameters |= {"kind": kind, "hash": digest(token)}
                address = await conn.scalar(text(statement), parameters)
        if address is None:
            return  # Withdrawn, disabled or already done in the meantime.
        message = compose(self._settings, kind, address, **values)
        try:
            await asyncio.to_thread(self._send, self._settings, message)
        except smtplib.SMTPRecipientsRefused as error:
            codes = [code for code, _ in error.recipients.values()]
            if all(code >= 500 for code in codes):
                # The address does not exist. Trying again would only harm our reputation.
                log.warning("mail_refused", job_id=str(job.id), codes=codes)
                return
            raise MailFailed("recipient_deferred") from None
        except (OSError, smtplib.SMTPException) as error:
            raise MailFailed(type(error).__name__) from None
