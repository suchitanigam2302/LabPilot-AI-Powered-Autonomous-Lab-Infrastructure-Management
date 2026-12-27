"""Limits on guessing passwords and codes.

Attempts are recorded before the check runs, so parallel guesses count too.

A college often shares one public address, so many failures from an address only
slow it down. Refusing it would let one person lock out everybody else there.
"""

from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from autopilot_server.security import digest

# After too many failures, an address gets one attempt in this many seconds.
SLOW_SECONDS = 2


@dataclass(frozen=True)
class Limits:
    """How many failures are allowed. Past `per_ip`, attempts are only slowed down."""

    per_subject_and_ip: int
    per_subject: int
    per_ip: int | None = None
    minutes: int = 15


PASSWORD = Limits(per_subject_and_ip=10, per_subject=50, per_ip=100)
# A browser that this account signed in with before. Failures elsewhere do not affect it.
DEVICE = Limits(per_subject_and_ip=10, per_subject=10)
REAUTH = Limits(per_subject_and_ip=10, per_subject=10)
ENROLL = Limits(per_subject_and_ip=300, per_subject=300, per_ip=300)
# Emails to one address, whoever asks for them.
MAIL = Limits(per_subject_and_ip=3, per_subject=5, per_ip=100, minutes=60)
MFA = Limits(per_subject_and_ip=10, per_subject=10, per_ip=100)


class TooManyAttempts(Exception):
    def __init__(self, retry_after: int) -> None:
        super().__init__("too many attempts")
        self.retry_after = retry_after


async def begin_attempt(
    conn: AsyncConnection, kind: str, subject: str, ip: str, limits: Limits
) -> UUID:
    """Record an attempt, or raise TooManyAttempts.

    The caller must commit before it checks the password or code. Refused
    attempts are not recorded, so waiting always helps.
    """
    # Attempts hold IP addresses, so they are kept for one day only.
    await conn.execute(
        text(
            """
            DELETE FROM login_attempts WHERE id IN (SELECT id FROM login_attempts
                WHERE occurred_at < now() - interval '1 day' FOR UPDATE SKIP LOCKED)
            """
        )
    )
    hashed = digest(subject)
    key = {"kind": kind, "subject": hashed, "ip": ip}
    # One at a time, always in this order, so parallel guesses cannot slip through together.
    for lock in (f"ip:{kind}:{ip}", f"subject:{kind}:{hashed.hex()}"):
        await conn.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:lock, 0))"),
            {"lock": f"attempt:{lock}"},
        )
    both, subject_total, ip_total, recent = (
        await conn.execute(
            text(
                """
                SELECT count(*) FILTER (WHERE failed AND subject_hash = :subject AND ip = :ip),
                    count(*) FILTER (WHERE failed AND subject_hash = :subject),
                    count(*) FILTER (WHERE failed AND ip = :ip),
                    count(*) FILTER (WHERE ip = :ip AND occurred_at
                        > clock_timestamp() - make_interval(secs => :slow))
                FROM (
                    SELECT *, NOT succeeded AS failed FROM login_attempts
                    WHERE kind = :kind AND (subject_hash = :subject OR ip = :ip)
                        AND occurred_at > now() - make_interval(mins => :minutes)
                ) a
                """
            ),
            {**key, "minutes": limits.minutes, "slow": SLOW_SECONDS},
        )
    ).one()
    if both >= limits.per_subject_and_ip or subject_total >= limits.per_subject:
        raise TooManyAttempts(limits.minutes * 60)
    if limits.per_ip is not None and ip_total >= limits.per_ip and recent:
        raise TooManyAttempts(SLOW_SECONDS)
    attempt_id: UUID = (
        await conn.execute(
            text(
                "INSERT INTO login_attempts (kind, subject_hash, ip, occurred_at) "
                "VALUES (:kind, :subject, :ip, clock_timestamp()) RETURNING id"
            ),
            key,
        )
    ).scalar_one()
    return attempt_id


async def succeed(conn: AsyncConnection, attempt_id: UUID) -> None:
    """The attempt was right, so it does not count against anyone."""
    await conn.execute(
        text("UPDATE login_attempts SET succeeded = true WHERE id = :id"), {"id": attempt_id}
    )


async def forget(conn: AsyncConnection, kind: str, subject: str) -> None:
    """Start over, once the person has proved who they are in another way."""
    await conn.execute(
        text("DELETE FROM login_attempts WHERE kind = :kind AND subject_hash = :subject"),
        {"kind": kind, "subject": digest(subject)},
    )
