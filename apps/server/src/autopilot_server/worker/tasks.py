"""Recurring work: health checks, alerts, hourly summaries and housekeeping.

Several workers may schedule the same task. The queue drops duplicates that are
still waiting, and every task is safe to repeat.
"""

import time
from collections.abc import Awaitable, Callable, Mapping
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from autopilot_server.alerts import evaluate_alerts
from autopilot_server.db import jobs
from autopilot_server.db.context import set_organization
from autopilot_server.health import evaluate_organization
from autopilot_server.notifications import send_due

# Covers samples that a computer held back during a 24-hour outage.
ROLLUP_HOURS = 26


async def roll_up(conn: AsyncConnection, org_id: UUID) -> None:
    """Summarize recent raw samples by hour, replacing earlier summaries."""
    await conn.execute(
        text(
            """
            INSERT INTO metric_rollups_hourly (org_id, computer_id, hour, sample_count,
                cpu_avg, cpu_max, memory_avg, memory_max, disk_avg, disk_max)
            SELECT org_id, computer_id, date_trunc('hour', ts, 'UTC'), count(*),
                avg(cpu_percent), max(cpu_percent), avg(memory_percent), max(memory_percent),
                avg(disk_max_percent), max(disk_max_percent)
            FROM metric_samples
            WHERE org_id = :org
                AND ts >= date_trunc('hour', now(), 'UTC') - make_interval(hours => :hours)
            GROUP BY org_id, computer_id, date_trunc('hour', ts, 'UTC')
            ON CONFLICT (computer_id, hour) DO UPDATE SET sample_count = excluded.sample_count,
                cpu_avg = excluded.cpu_avg, cpu_max = excluded.cpu_max,
                memory_avg = excluded.memory_avg, memory_max = excluded.memory_max,
                disk_avg = excluded.disk_avg, disk_max = excluded.disk_max
            """
        ),
        {"org": org_id, "hours": ROLLUP_HOURS},
    )


async def _in_organization(
    engine: AsyncEngine, job: jobs.Job, work: Callable[[AsyncConnection, UUID], Awaitable[None]]
) -> None:
    if job.org_id is None:
        raise ValueError("job without an organization")
    async with engine.begin() as conn:
        await set_organization(conn, job.org_id)
        await work(conn, job.org_id)


async def evaluate_health(engine: AsyncEngine, job: jobs.Job) -> None:
    await _in_organization(engine, job, evaluate_organization)


async def check_alert_rules(engine: AsyncEngine, job: jobs.Job) -> None:
    await _in_organization(engine, job, evaluate_alerts)


async def send_alert_emails(engine: AsyncEngine, job: jobs.Job) -> None:
    await _in_organization(engine, job, send_due)


async def roll_up_metrics(engine: AsyncEngine, job: jobs.Job) -> None:
    await _in_organization(engine, job, roll_up)


async def clean_up(engine: AsyncEngine, _: jobs.Job) -> None:
    """Create metric partitions ahead of time, and remove expired data."""
    async with engine.begin() as conn:
        await conn.execute(text("SELECT maintain_metric_partitions()"))
    async with engine.begin() as conn:
        await conn.execute(text("SELECT delete_finished_jobs()"))
    async with engine.begin() as conn:
        await conn.execute(text("SELECT clear_old_ai_data()"))
    async with engine.begin() as conn:
        await conn.execute(text("SELECT delete_old_error_reports()"))


async def mark_alive(conn: AsyncConnection) -> None:
    """For the watching process, which notices when this stops."""
    await conn.execute(
        text(
            "INSERT INTO platform_marks (name) VALUES ('worker') "
            "ON CONFLICT (name) DO UPDATE SET marked_at = now()"
        )
    )


HANDLERS: Mapping[str, Callable[[AsyncEngine, jobs.Job], Awaitable[None]]] = {
    "health.evaluate": evaluate_health,
    "alerts.evaluate": check_alert_rules,
    "alerts.email": send_alert_emails,
    "metrics.roll_up": roll_up_metrics,
    "metrics.clean_up": clean_up,
}


class Scheduler:
    """Queues each recurring task when it is due."""

    ALIVE = "alive"
    EVERY_SECONDS: Mapping[str, int] = {
        ALIVE: 60,
        "metrics.clean_up": 3600,
        "metrics.roll_up": 3600,
        # Findings first: rules about services build on them.
        "health.evaluate": 60,
        "alerts.evaluate": 60,
        "alerts.email": 60,
    }

    def __init__(self, *, alert_emails: bool = False) -> None:
        self._due = dict.fromkeys(self.EVERY_SECONDS, 0.0)
        if not alert_emails:
            # Without a mail server, they would only pile up and fail.
            del self._due["alerts.email"]

    async def tick(self, engine: AsyncEngine) -> None:
        now = time.monotonic()
        for kind, seconds in self.EVERY_SECONDS.items():
            if kind not in self._due or now < self._due[kind]:
                continue
            async with engine.begin() as conn:
                await self.enqueue(conn, kind)
            self._due[kind] = now + seconds

    @staticmethod
    async def enqueue(conn: AsyncConnection, kind: str) -> None:
        if kind == Scheduler.ALIVE:
            await mark_alive(conn)
            return
        if kind == "metrics.clean_up":
            await jobs.enqueue(conn, kind=kind, dedupe_key=kind)
            return
        organizations = await conn.scalars(
            text("SELECT id FROM organizations WHERE status = 'active' AND monitoring_enabled")
        )
        for org_id in organizations.all():
            await jobs.enqueue(conn, kind=kind, org_id=org_id, dedupe_key=f"{kind}:{org_id}")
