"""Decides who gets which alert by email, and when.

Critical alerts go out at once, all labs in one email. Everything else waits for one
summary in the morning. People choose; until they do, their role decides.
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from autopilot_server import mail
from autopilot_server.authz import ROLE_ORDER, Role, highest

# At most one email about critical alerts per person in this time. Later ones are collected.
PAUSE = timedelta(minutes=15)
# After an outage of our own, nobody needs news from yesterday.
NEWEST = timedelta(hours=24)
SUMMARY_FROM = time(7)
SUMMARY_UNTIL = time(12)
KEEP_DAYS = 7


def on_by_default(role: Role | None) -> bool:
    """Viewers only look, so they get email only if they ask for it."""
    return role is not None and ROLE_ORDER.index(role) >= ROLE_ORDER.index(Role.TECHNICIAN)


def is_quiet(moment: time, start: time | None, end: time | None) -> bool:
    if start is None or end is None:
        return False
    if start < end:
        return start <= moment < end
    return moment >= start or moment < end  # Over midnight.


@dataclass(frozen=True)
class Person:
    user_id: UUID
    # None: every lab.
    labs: frozenset[UUID] | None
    critical: bool
    summary: bool
    quiet_from: time | None
    quiet_to: time | None
    timezone: str
    critical_sent_at: datetime | None
    summary_sent_on: date | None

    def hears_about(self, lab_id: UUID) -> bool:
        return self.labs is None or lab_id in self.labs

    def wants_critical(self, now: datetime) -> bool:
        return (
            self.critical
            and not is_quiet(self._local(now).time(), self.quiet_from, self.quiet_to)
            and (self.critical_sent_at is None or now - self.critical_sent_at >= PAUSE)
        )

    def summary_day(self, now: datetime) -> date | None:
        """The day whose summary is due now, if any."""
        local = self._local(now)
        if (
            not self.summary
            or not SUMMARY_FROM <= local.time() < SUMMARY_UNTIL
            or is_quiet(local.time(), self.quiet_from, self.quiet_to)
            or self.summary_sent_on == local.date()
        ):
            return None
        return local.date()

    def _local(self, now: datetime) -> datetime:
        return now.astimezone(ZoneInfo(self.timezone))


def describe_person(
    user_id: UUID,
    roles: Iterable[tuple[str, UUID | None]],
    settings: Mapping[str, Any],
    zones: Mapping[UUID, str],
) -> Person:
    """`zones` holds the time zone of every lab, the oldest first."""
    held = list(roles)
    allowed = (
        None if any(lab is None for _, lab in held) else frozenset(lab for _, lab in held if lab)
    )
    chosen = settings.get("lab_ids")
    labs = allowed
    if chosen is not None:
        # The choice is older than the roles, which may have been taken away since.
        labs = frozenset(chosen) if allowed is None else allowed & frozenset(chosen)
    default = on_by_default(highest(*(Role(role) for role, _ in held)))
    zone = next((z for lab, z in zones.items() if allowed is None or lab in allowed), "UTC")

    def choice(name: str) -> bool:
        value = settings.get(name)
        return default if value is None else bool(value)

    return Person(
        user_id=user_id,
        labs=labs,
        critical=choice("critical"),
        summary=choice("summary"),
        quiet_from=settings.get("quiet_from"),
        quiet_to=settings.get("quiet_to"),
        timezone=settings.get("timezone") or zone,
        critical_sent_at=settings.get("critical_sent_at"),
        summary_sent_on=settings.get("summary_sent_on"),
    )


async def people(conn: AsyncConnection) -> list[Person]:
    """Everyone in the current organization who can get email, with today's roles."""
    members = list(await conn.scalars(text("SELECT members_with_email()")))
    roles: dict[UUID, list[tuple[str, UUID | None]]] = {}
    for row in await conn.execute(text("SELECT user_id, role, lab_id FROM role_assignments")):
        roles.setdefault(row.user_id, []).append((row.role, row.lab_id))
    settings = {
        row["user_id"]: row
        for row in (await conn.execute(text("SELECT * FROM notification_settings"))).mappings()
    }
    zones: dict[UUID, str] = {
        row.id: row.timezone
        for row in await conn.execute(
            text("SELECT id, timezone FROM labs WHERE archived_at IS NULL ORDER BY id")
        )
    }
    return [
        describe_person(user, roles[user], dict(settings.get(user, {})), zones)
        for user in members
        if user in roles
    ]


async def send_due(conn: AsyncConnection, org_id: UUID, now: datetime | None = None) -> None:
    """Queue the emails that are due. The caller has set the organization."""
    now = now or datetime.now(UTC)
    # A second worker must see what the first one queued.
    await conn.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended('emails:' || CAST(:o AS text), 0))"),
        {"o": str(org_id)},
    )
    await conn.execute(
        text("DELETE FROM alert_emails WHERE created_at < now() - make_interval(days => :days)"),
        {"days": KEEP_DAYS},
    )
    # Someone who took an alert has read it already.
    alerts = [
        (row.id, row.lab_id)
        for row in await conn.execute(
            text(
                """
                SELECT a.id, COALESCE(c.lab_id, a.lab_id) AS lab_id
                FROM alerts a LEFT JOIN computers c ON c.id = a.computer_id
                WHERE a.status = 'open' AND a.severity = 'critical' AND a.opened_at > :since
                ORDER BY a.id
                """
            ),
            {"since": now - NEWEST},
        )
    ]
    told = {
        (row.alert_id, row.user_id)
        for row in await conn.execute(text("SELECT alert_id, user_id FROM alert_emails"))
    }
    for person in await people(conn):
        user = person.user_id
        news = [
            alert
            for alert, lab in alerts
            if person.hears_about(lab) and (alert, user) not in told
        ]  # fmt: skip
        if news and person.wants_critical(now):
            batch = uuid4()
            await conn.execute(
                text(
                    "INSERT INTO alert_emails (org_id, alert_id, user_id, batch_id) "
                    "VALUES (:org, :alert, :user, :batch)"
                ),
                [{"org": org_id, "alert": a, "user": user, "batch": batch} for a in news],
            )
            await _remember(conn, org_id, user, "critical_sent_at", now)
            await mail.request_alert_mail(conn, org_id, user, batch)
        day = person.summary_day(now)
        if day:
            await _remember(conn, org_id, user, "summary_sent_on", day)
            await mail.request_summary_mail(conn, org_id, user)


async def _remember(
    conn: AsyncConnection, org_id: UUID, user_id: UUID, column: str, value: date
) -> None:
    if column not in ("critical_sent_at", "summary_sent_on"):
        raise ValueError("unknown column")
    await conn.execute(
        text(
            f"INSERT INTO notification_settings (org_id, user_id, {column}) "  # noqa: S608
            f"VALUES (:org, :user, :value) ON CONFLICT (org_id, user_id) "
            f"DO UPDATE SET {column} = excluded.{column}"
        ),
        {"org": org_id, "user": user_id, "value": value},
    )
