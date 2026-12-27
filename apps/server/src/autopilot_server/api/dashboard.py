"""One view of everything the caller is responsible for."""

from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any
from uuid import UUID

from autopilot_contracts.ai import Health
from fastapi import APIRouter, Depends
from sqlalchemy import text

from autopilot_server.api.computers import CHECKED, COMPUTERS, PERIODS, computer_view, visible
from autopilot_server.api.deps import OrgAccess, RequireOrg
from autopilot_server.api.maintenance import REQUESTS, blocked_by
from autopilot_server.api.schemas import (
    AlertCounts,
    Computer,
    Dashboard,
    HealthCount,
    LabOutage,
    LabSummary,
    MetricPoint,
    MetricSeries,
    Period,
)
from autopilot_server.authz import Permission

router = APIRouter(prefix="/api/v1/orgs/{org_id}", tags=["dashboard"])
Reader = Annotated[
    OrgAccess, Depends(RequireOrg(Permission.COMPUTERS_READ, any_lab=True), scope="function")
]
FRESH = timedelta(minutes=10)
METRICS = ("cpu_percent", "memory_percent", "disk_max_percent")
WORST_FIRST: tuple[Health, ...] = ("critical", "offline", "warning")
ATTENTION = 8


def _counts(rows: Iterable[Mapping[str, Any]]) -> list[HealthCount]:
    counts: Counter[Health] = Counter(row["health"] for row in rows)
    return [HealthCount(health=health, count=n) for health, n in sorted(counts.items())]


def _averages(rows: Iterable[Mapping[str, Any]], now: datetime) -> dict[str, Any]:
    fresh = [row for row in rows if row["ts"] is not None and row["ts"] > now - FRESH]
    result: dict[str, Any] = {"reporting": len(fresh)}
    for name in METRICS:
        values = [row[name] for row in fresh if row[name] is not None]
        result[name] = round(sum(values) / len(values), 1) if values else None
    return result


@router.get("/dashboard")
async def get_dashboard(access: Reader) -> Dashboard:
    scope = visible(access)
    computers = (await access.conn.execute(text(COMPUTERS), scope)).mappings().all()
    labs = (
        await access.conn.execute(
            text(
                "SELECT id, name, location, operating_hours IS NOT NULL AS hours_known "
                "FROM labs WHERE archived_at IS NULL "
                "AND (:all_labs OR id = ANY(:lab_ids)) ORDER BY lower(name)"
            ),
            {"all_labs": scope["all_labs"], "lab_ids": scope["lab_ids"]},
        )
    ).all()
    alert_rows = (
        await access.conn.execute(
            text(
                """
                SELECT COALESCE(c.lab_id, a.lab_id) AS lab_id, a.severity, count(*) AS active,
                    max(a.last_value) FILTER (WHERE a.lab_id IS NOT NULL)::int AS silent
                FROM alerts a LEFT JOIN computers c ON c.id = a.computer_id
                WHERE a.status <> 'resolved'
                    AND (:all_labs OR COALESCE(c.lab_id, a.lab_id) = ANY(:lab_ids))
                GROUP BY COALESCE(c.lab_id, a.lab_id), a.severity
                """
            ),
            {"all_labs": scope["all_labs"], "lab_ids": scope["lab_ids"]},
        )
    ).all()
    requests = (
        (
            await access.conn.execute(
                text(
                    f"{REQUESTS} AND (r.status IN ('dispatched', 'running') "
                    "OR (r.status = 'pending_approval' AND r.expires_at > now())) LIMIT 500"
                ),
                scope,
            )
        )
        .mappings()
        .all()
    )
    state = (
        await access.conn.execute(
            text(
                f"""
                SELECT monitoring_enabled AS enabled, monitoring_enabled AND NOT {CHECKED}
                    AND GREATEST(created_at, (SELECT max(ended_at) FROM monitoring_pauses))
                        < now() - interval '5 minutes' AS delayed
                FROM organizations o WHERE id = :org
                """  # noqa: S608 - a fixed expression
            ),
            {"org": access.org_id},
        )
    ).one()

    now = datetime.now(UTC)
    by_lab: dict[UUID, list[Mapping[str, Any]]] = defaultdict(list)
    for row in computers:
        by_lab[row["lab_id"]].append(dict(row))
    severities: Counter[str] = Counter()
    lab_alerts: Counter[UUID] = Counter()
    outages: dict[UUID, int] = {}
    for lab_id, severity, active, silent in alert_rows:
        severities[severity] += active
        lab_alerts[lab_id] += active
        if silent is not None:
            outages[lab_id] = silent
    summaries = [
        LabSummary(
            id=lab.id,
            name=lab.name,
            location=lab.location,
            computers=len(by_lab[lab.id]),
            health=_counts(by_lab[lab.id]),
            active_alerts=lab_alerts[lab.id],
            hours_known=lab.hours_known,
            **_averages(by_lab[lab.id], now),
        )
        for lab in labs
    ]
    troubled = sorted(
        (row for row in computers if row["health"] in WORST_FIRST),
        key=lambda row: WORST_FIRST.index(row["health"]),
    )
    pending = [row for row in requests if row["status"] == "pending_approval"]
    everything = [dict(row) for row in computers]
    return Dashboard(
        generated_at=now,
        monitoring_enabled=state.enabled,
        checks_delayed=state.delayed,
        computers=len(computers),
        health=_counts(everything),
        labs=summaries,
        attention=[Computer(**computer_view(row, access)) for row in troubled[:ATTENTION]],
        alerts=AlertCounts(
            critical=severities["critical"],
            warning=severities["warning"],
            info=severities["info"],
        ),
        outages=[
            LabOutage(
                lab_id=lab.id, lab_name=lab.name, offline=outages[lab.id], computers=lab.computers
            )
            for lab in summaries
            if lab.id in outages
        ],
        pending_requests=len(pending),
        pending_for_you=sum(blocked_by(row, access) is None for row in pending),
        running_actions=len(requests) - len(pending),
        **_averages(everything, now),
    )


RAW = """
    SELECT date_bin(:step, m.ts, TIMESTAMPTZ '2000-01-01T00:00Z') AS at, avg(cpu_percent) AS cpu,
        avg(memory_percent) AS memory, avg(disk_max_percent) AS disk
    FROM metric_samples m JOIN computers c ON c.id = m.computer_id
    WHERE m.ts > :start AND c.status = 'active' AND (:all_labs OR c.lab_id = ANY(:lab_ids))
        AND (CAST(:lab AS uuid) IS NULL OR c.lab_id = :lab)
    GROUP BY at ORDER BY at
"""
HOURLY = """
    SELECT date_bin(:step, m.hour, TIMESTAMPTZ '2000-01-01T00:00Z') AS at, avg(cpu_avg) AS cpu,
        avg(memory_avg) AS memory, avg(disk_avg) AS disk
    FROM metric_rollups_hourly m JOIN computers c ON c.id = m.computer_id
    WHERE m.hour > :start AND c.status = 'active' AND (:all_labs OR c.lab_id = ANY(:lab_ids))
        AND (CAST(:lab AS uuid) IS NULL OR c.lab_id = :lab)
    GROUP BY at ORDER BY at
"""


@router.get("/dashboard/metrics")
async def get_dashboard_metrics(
    access: Reader, period: Period = "24h", lab_id: UUID | None = None
) -> MetricSeries:
    """Average use across the caller's computers, or across one lab."""
    if lab_id is not None:
        await access.lab(lab_id, Permission.LABS_READ)
    length, step, _ = PERIODS[period]
    # Hourly summaries keep this quick for a whole organization.
    hourly = period != "24h"
    step = max(step, timedelta(hours=1)) if hourly else timedelta(minutes=15)
    end = datetime.now(UTC)
    rows = await access.conn.execute(
        text(HOURLY if hourly else RAW),
        {
            "all_labs": access.org_role is not None,
            "lab_ids": list(access.lab_roles),
            "lab": lab_id,
            "start": end - length,
            "step": step,
        },
    )
    return MetricSeries(
        start=end - length,
        end=end,
        step_seconds=int(step.total_seconds()),
        points=[MetricPoint(**row) for row in rows.mappings()],
    )
