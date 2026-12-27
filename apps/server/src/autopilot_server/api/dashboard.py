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
# Fewer computers than this, or a smaller share, are separate faults and not an outage.
OUTAGE_COMPUTERS = 3
OUTAGE_SHARE = 0.6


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


def find_outages(labs: Iterable[LabSummary]) -> list[LabOutage]:
    found = []
    for lab in labs:
        offline = next((h.count for h in lab.health if h.health == "offline"), 0)
        if offline >= OUTAGE_COMPUTERS and offline >= OUTAGE_SHARE * lab.computers:
            found.append(
                LabOutage(
                    lab_id=lab.id, lab_name=lab.name, offline=offline, computers=lab.computers
                )
            )
    return found


@router.get("/dashboard")
async def get_dashboard(access: Reader) -> Dashboard:
    scope = visible(access)
    computers = (await access.conn.execute(text(COMPUTERS), scope)).mappings().all()
    labs = (
        await access.conn.execute(
            text(
                "SELECT id, name, location FROM labs WHERE archived_at IS NULL "
                "AND (:all_labs OR id = ANY(:lab_ids)) ORDER BY lower(name)"
            ),
            {"all_labs": scope["all_labs"], "lab_ids": scope["lab_ids"]},
        )
    ).all()
    alert_rows = (
        await access.conn.execute(
            text(
                """
                SELECT c.lab_id, a.severity, count(*) AS active
                FROM alerts a JOIN computers c ON c.id = a.computer_id
                WHERE a.status <> 'resolved' AND (:all_labs OR c.lab_id = ANY(:lab_ids))
                GROUP BY c.lab_id, a.severity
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
    for lab_id, severity, active in alert_rows:
        severities[severity] += active
        lab_alerts[lab_id] += active
    summaries = [
        LabSummary(
            id=lab.id,
            name=lab.name,
            location=lab.location,
            computers=len(by_lab[lab.id]),
            health=_counts(by_lab[lab.id]),
            active_alerts=lab_alerts[lab.id],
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
        outages=find_outages(summaries),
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
