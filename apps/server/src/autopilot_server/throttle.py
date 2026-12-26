"""Limits on guessing passwords and codes.

Attempts are recorded before the check runs, so parallel guesses count too.
"""

from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from autopilot_server.security import digest


@dataclass(frozen=True)
class Limits:
    per_subject_and_ip: int
    per_subject: int
    per_ip: int
    minutes: int = 15


PASSWORD = Limits(per_subject_and_ip=10, per_subject=50, per_ip=100)
ENROLL = Limits(per_subject_and_ip=300, per_subject=300, per_ip=300)
MFA = Limits(per_subject_and_ip=10, per_subject=10, per_ip=100)


async def begin_attempt(
    engine: AsyncEngine, kind: str, subject: str, ip: str, limits: Limits
) -> UUID | None:
    """Record an attempt. Returns None if the caller must wait."""
    key = {"kind": kind, "subject": digest(subject), "ip": ip}
    async with engine.begin() as conn:
        # Attempts hold IP addresses, so they are kept for one day only.
        await conn.execute(
            text("DELETE FROM login_attempts WHERE occurred_at < now() - interval '1 day'")
        )
        attempt_id: UUID = (
            await conn.execute(
                text(
                    "INSERT INTO login_attempts (kind, subject_hash, ip) "
                    "VALUES (:kind, :subject, :ip) RETURNING id"
                ),
                key,
            )
        ).scalar_one()
    async with engine.begin() as conn:
        both, subject_total, ip_total = (
            await conn.execute(
                text(
                    """
                    SELECT count(*) FILTER (WHERE subject_hash = :subject AND ip = :ip),
                        count(*) FILTER (WHERE subject_hash = :subject),
                        count(*) FILTER (WHERE ip = :ip)
                    FROM login_attempts
                    WHERE kind = :kind AND NOT succeeded
                        AND (subject_hash = :subject OR ip = :ip)
                        AND occurred_at > now() - make_interval(mins => :minutes)
                    """
                ),
                {**key, "minutes": limits.minutes},
            )
        ).one()
        if (
            both > limits.per_subject_and_ip
            or subject_total > limits.per_subject
            or ip_total > limits.per_ip
        ):
            # Refused attempts do not count, so waiting always helps.
            await conn.execute(
                text("DELETE FROM login_attempts WHERE id = :id"), {"id": attempt_id}
            )
            return None
    return attempt_id


async def succeed(engine: AsyncEngine, attempt_id: UUID) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            text("UPDATE login_attempts SET succeeded = true WHERE id = :id"), {"id": attempt_id}
        )
