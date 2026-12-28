"""Which emails exist. The API asks for them, and only the worker can send them."""

from typing import Literal
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncConnection

from autopilot_server.db import jobs

QUEUE = "mail"
# With growing pauses, this covers about 40 minutes without a mail server.
ATTEMPTS = 10
AccountMail = Literal["password_reset", "email_verification", "password_changed"]


async def request_account_mail(
    conn: AsyncConnection, kind: AccountMail, user_id: UUID | None
) -> None:
    """None stands for an unknown address: the same work, but no email."""
    await jobs.enqueue(
        conn,
        queue=QUEUE,
        kind=f"mail.{kind}",
        payload={"user_id": str(user_id) if user_id else None},
        max_attempts=ATTEMPTS,
    )


async def request_invitation_mail(conn: AsyncConnection, org_id: UUID, invitation_id: UUID) -> None:
    await jobs.enqueue(
        conn,
        queue=QUEUE,
        kind="mail.invitation",
        org_id=org_id,
        payload={"invitation_id": str(invitation_id)},
        max_attempts=ATTEMPTS,
    )


async def request_alert_mail(
    conn: AsyncConnection, org_id: UUID, user_id: UUID, batch_id: UUID
) -> None:
    await jobs.enqueue(
        conn,
        queue=QUEUE,
        kind="mail.alerts",
        org_id=org_id,
        payload={"user_id": str(user_id), "batch_id": str(batch_id)},
        max_attempts=ATTEMPTS,
    )


async def request_summary_mail(conn: AsyncConnection, org_id: UUID, user_id: UUID) -> None:
    await jobs.enqueue(
        conn,
        queue=QUEUE,
        kind="mail.summary",
        org_id=org_id,
        payload={"user_id": str(user_id)},
        max_attempts=ATTEMPTS,
    )
