"""Writes the emails about alerts.

They name labs and rules, and count computers. Names of computers stay in the web app,
because an email passes through other companies' servers.
"""

from collections import Counter
from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import Row, text
from sqlalchemy.ext.asyncio import AsyncConnection

from autopilot_server.db.context import set_organization
from autopilot_server.db.jobs import Job
from autopilot_server.notifications import Person, people

KINDS = ("alerts", "summary")
MOST_LABS = 30
ACTIVE = """
    SELECT l.name AS lab, a.computer_id IS NULL AS outage, a.severity,
        a.rule_snapshot->>'name' AS rule, a.last_value, COALESCE(c.lab_id, a.lab_id) AS lab_id
    FROM alerts a LEFT JOIN computers c ON c.id = a.computer_id
    JOIN labs l ON l.id = COALESCE(c.lab_id, a.lab_id)
"""
ORDER = " ORDER BY l.name, l.id, array_position(ARRAY['critical', 'warning', 'info'], a.severity)"


def one_line(value: str) -> str:
    """Names are typed by people. A line break could imitate another part of the email."""
    return " ".join(value.split())


def count(number: int, thing: str) -> str:
    return f"{number} {thing}{'' if number == 1 else 's'}"


def by_lab(rows: Sequence[Row], *, severity: bool) -> str:  # type: ignore[type-arg]
    labs: dict[UUID, tuple[str, Counter[str], list[str]]] = {}
    for row in rows:
        _, rules, outages = labs.setdefault(row.lab_id, (one_line(row.lab), Counter(), []))
        if row.outage:
            silent = count(int(row.last_value or 0), "computer")
            outages.append(f"- Most of the lab is silent ({silent}). Check its power and network.")
        else:
            prefix = f"{row.severity.capitalize()}: " if severity else ""
            rules[prefix + one_line(row.rule)] += 1
    parts = [
        "\n".join([name, *outages, *(f"- {rule}: {count(n, 'computer')}" for rule, n in r.items())])
        for name, r, outages in list(labs.values())[:MOST_LABS]
    ]
    if len(labs) > MOST_LABS:
        parts.append(f"And {count(len(labs) - MOST_LABS, 'more lab')}.")
    return "\n\n".join(parts)


async def _alerts(
    conn: AsyncConnection, person: Person, batch_id: UUID, college: str
) -> tuple[str, str] | None:
    rows = [
        row
        for row in await conn.execute(
            text(
                f"{ACTIVE} JOIN alert_emails e ON e.alert_id = a.id AND e.user_id = :user "
                f"WHERE e.batch_id = :batch AND a.status = 'open' {ORDER}"
            ),
            {"user": person.user_id, "batch": batch_id},
        )
        if person.hears_about(row.lab_id)
    ]
    if not rows or not person.critical:
        return None  # All over, or taken by someone, before the email could leave.
    names = {row.lab_id: one_line(row.lab) for row in rows}
    alerts = count(len(rows), "critical alert")
    where = next(iter(names.values())) if len(names) == 1 else count(len(names), "lab")
    return f"{alerts}: {where}", f"{college}\n\n{by_lab(rows, severity=False)}"


async def _summary(
    conn: AsyncConnection, person: Person, college: str
) -> tuple[str, str] | None:  # fmt: skip
    rows = [
        row
        for row in await conn.execute(text(f"{ACTIVE} WHERE a.status <> 'resolved' {ORDER}"))
        if person.hears_about(row.lab_id)
    ]
    ended = sum(
        person.hears_about(lab)
        for lab in await conn.scalars(
            text(
                """
                SELECT COALESCE(c.lab_id, a.lab_id)
                FROM alerts a LEFT JOIN computers c ON c.id = a.computer_id
                WHERE a.status = 'resolved' AND a.resolved_at > now() - interval '24 hours'
                    AND a.resolution = 'recovered'
                """
            )
        )
    )
    if not person.summary or (not rows and not ended):
        return None
    body = by_lab(rows, severity=True) if rows else "No active alerts."
    recovered = f"\n\n{count(ended, 'alert')} ended by recovery within the last 24 hours."
    return (
        f"Morning summary: {count(len(rows), 'active alert')}",
        f"{college}\n\n{body}{recovered if ended else ''}",
    )


async def write_mail(conn: AsyncConnection, job: Job, web: str) -> tuple[UUID, str, str] | None:
    """Recipient, subject and text, or None if there is nothing left to say."""
    if job.org_id is None:
        raise ValueError("alert email without an organization")
    await set_organization(conn, job.org_id)
    college = await conn.scalar(
        text(
            "SELECT name FROM organizations "
            "WHERE id = :org AND status = 'active' AND monitoring_enabled"
        ),
        {"org": job.org_id},
    )
    user = UUID(job.payload["user_id"])
    # Read again, because access or wishes may have changed since the email was queued.
    person = next((p for p in await people(conn) if p.user_id == user), None)
    if college is None or person is None:
        return None
    college = one_line(college)
    if job.kind == "mail.alerts":
        found = await _alerts(conn, person, UUID(job.payload["batch_id"]), college)
    else:
        found = await _summary(conn, person, college)
    if found is None:
        return None
    page = f"{web}/orgs/{job.org_id}/alerts"
    subject, body = found
    return (
        user,
        subject,
        f"{body}\n\nSee the computers: {page}\nChange or stop these emails: {page}/email\n",
    )
