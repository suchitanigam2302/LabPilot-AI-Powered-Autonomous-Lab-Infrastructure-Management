"""Computers: enrollment tokens, health, charts and diagnostic reports."""

from datetime import UTC, datetime, timedelta
from typing import Annotated, Any
from uuid import UUID

from autopilot_contracts.ai import Health
from autopilot_process_catalog import CATALOG
from fastapi import APIRouter, Depends, Query
from sqlalchemy import RowMapping, text

from autopilot_server import alerts
from autopilot_server.actions import cancel_open
from autopilot_server.api.deps import Access, OrgAccess, RequireOrg
from autopilot_server.api.errors import ApiError, not_found, permission_denied
from autopilot_server.api.paging import Cursor, Limit, cut
from autopilot_server.api.schemas import (
    Computer,
    ComputerDetail,
    CreatedEnrollmentToken,
    CreateEnrollmentTokenRequest,
    DiagnosticReport,
    EnrollmentToken,
    Finding,
    HealthCount,
    LatestMetrics,
    MetricPoint,
    MetricSeries,
    MetricSummary,
    Page,
    Period,
    ProcessStatus,
    UpdateComputerRequest,
    VolumeUsage,
)
from autopilot_server.authz import Permission, allows
from autopilot_server.diagnoses import stop_diagnoses
from autopilot_server.health import CONDITIONS, LIMITS, SUMMARIES
from autopilot_server.security import digest, new_token

router = APIRouter(prefix="/api/v1/orgs/{org_id}", tags=["computers"])
# Routes narrow this to the caller's labs through visible(), access.lab() or load_computer().
Reader = Annotated[
    OrgAccess, Depends(RequireOrg(Permission.COMPUTERS_READ, any_lab=True), scope="function")
]

# Whether both checks ran recently. Without them, "no findings" says nothing.
CHECKED = """COALESCE(o.health_checked_at > now() - interval '5 minutes'
    AND o.alerts_checked_at > now() - interval '5 minutes', false)"""

# Health is worked out when read, so it can never be out of date.
COMPUTERS = f"""
    SELECT c.id, c.lab_id, l.name AS lab_name, c.hostname, c.display_name, c.os_family,
        c.os_version, c.agent_version, c.last_seen_at, c.boot_time, c.created_at,
        c.executor_version, c.executor_seen_at,
        m.ts, m.cpu_percent, m.memory_percent, m.disk_max_percent, m.volumes,
        CASE
            WHEN NOT o.monitoring_enabled THEN 'monitoring_off'
            WHEN c.shut_down_at IS NOT NULL THEN 'switched_off'
            WHEN c.last_seen_at < now() - interval '5 minutes' THEN
                -- Agents need a few minutes to notice that monitoring is back on.
                CASE WHEN p.resumed > GREATEST(c.last_seen_at, now() - interval '7 minutes')
                    THEN 'waiting' ELSE 'offline' END
            WHEN f.worst IS NOT NULL THEN f.worst
            WHEN m.ts IS NULL OR m.ts <= now() - interval '10 minutes' THEN 'waiting'
            WHEN {CHECKED} THEN 'healthy'
            -- The first check follows within a minute or two.
            WHEN GREATEST(c.created_at, p.resumed) > now() - interval '5 minutes' THEN 'waiting'
            ELSE 'unchecked'
        END AS health
    FROM computers c
    JOIN organizations o ON o.id = c.org_id
    JOIN labs l ON l.id = c.lab_id
    LEFT JOIN LATERAL (SELECT max(ended_at) AS resumed FROM monitoring_pauses) p ON true
    LEFT JOIN LATERAL (
        -- 'critical' sorts before 'warning'.
        SELECT min(severity) AS worst FROM health_findings
        WHERE computer_id = c.id AND resolved_at IS NULL
    ) f ON true
    LEFT JOIN LATERAL (
        SELECT ts, cpu_percent, memory_percent, disk_max_percent, volumes FROM metric_samples
        WHERE computer_id = c.id AND ts > now() - interval '1 day' ORDER BY ts DESC LIMIT 1
    ) m ON true
    WHERE c.status = 'active' AND (:all_labs OR c.lab_id = ANY(:lab_ids))
        AND (CAST(:only_computer AS uuid) IS NULL OR c.id = :only_computer)
"""  # noqa: S608 - a fixed expression


def visible(access: Access) -> dict[str, Any]:
    """What the caller may see. Every query about computers must use all three."""
    return {
        "all_labs": access.org_role is not None,
        "lab_ids": list(access.lab_roles),
        "only_computer": access.only_computer,
    }


def computer_view(row: RowMapping, access: Access) -> dict[str, Any]:
    names = ("cpu_percent", "memory_percent", "disk_max_percent")
    role = access.role_in(row["lab_id"])
    return {
        **row,
        "name": row["display_name"] or row["hostname"],
        "latest": LatestMetrics(ts=row["ts"], **{n: row[n] for n in names}) if row["ts"] else None,
        "can_manage": allows(role, Permission.COMPUTERS_MANAGE),
        "can_request_actions": allows(role, Permission.ACTIONS_REQUEST),
    }


async def load_computer(
    access: Access, computer_id: UUID, *, manage: bool = False
) -> dict[str, Any]:
    """Load a computer the caller may use. Others look nonexistent."""
    row = (
        (
            await access.conn.execute(
                text(f"{COMPUTERS} AND c.id = :id"), {**visible(access), "id": computer_id}
            )
        )
        .mappings()
        .one_or_none()
    )
    if row is None:
        raise not_found()
    view = computer_view(row, access)
    if manage and not view["can_manage"]:
        raise permission_denied()
    return view


@router.get("/overview")
async def overview(access: Reader) -> list[HealthCount]:
    """How many of the caller's computers are in each state."""
    rows = await access.conn.execute(
        text(f"SELECT health, count(*) FROM ({COMPUTERS}) x GROUP BY health ORDER BY health"),  # noqa: S608
        visible(access),
    )
    return [HealthCount(health=health, count=count) for health, count in rows]


@router.get("/computers")
async def list_computers(
    access: Reader,
    limit: Limit = 50,
    cursor: Cursor = None,
    lab_id: UUID | None = None,
    health: Health | None = None,
    q: Annotated[str | None, Query(max_length=100)] = None,
) -> Page[Computer]:
    rows = (
        await access.conn.execute(
            text(
                f"""
                SELECT * FROM ({COMPUTERS}) x
                WHERE (CAST(:lab AS uuid) IS NULL OR lab_id = :lab)
                    AND (CAST(:health AS text) IS NULL OR health = :health)
                    AND (CAST(:q AS text) IS NULL
                        OR strpos(lower(concat_ws(' ', display_name, hostname)), lower(:q)) > 0)
                    AND (CAST(:cursor AS uuid) IS NULL OR id > :cursor)
                ORDER BY id LIMIT :limit
                """  # noqa: S608
            ),
            {
                **visible(access),
                "lab": lab_id,
                "health": health,
                "q": q,
                "cursor": cursor,
                "limit": limit + 1,
            },
        )
    ).all()
    page, next_cursor = cut(rows, limit, "id")
    return Page(
        items=[Computer(**computer_view(r._mapping, access)) for r in page], next_cursor=next_cursor
    )


async def _findings(access: Access, computer_id: UUID) -> list[Finding]:
    """Open findings first, then those that ended in the last week."""
    rows = await access.conn.execute(
        text(
            """
            SELECT kind, severity, value, opened_at, resolved_at FROM health_findings
            WHERE computer_id = :id
                AND (resolved_at IS NULL OR resolved_at > now() - interval '7 days')
            ORDER BY resolved_at IS NOT NULL, opened_at DESC LIMIT 50
            """
        ),
        {"id": computer_id},
    )
    return [
        Finding(
            **row,
            title=CONDITIONS[row["kind"]].title,
            explanation=CONDITIONS[row["kind"]].explanation,
            steps=list(CONDITIONS[row["kind"]].steps),
        )
        for row in rows.mappings()
    ]


async def load_detail(access: Access, computer_id: UUID) -> ComputerDetail:
    view = await load_computer(access, computer_id)
    snapshots = {
        row.kind: row
        for row in await access.conn.execute(
            text("SELECT kind, data, received_at FROM computer_snapshots WHERE computer_id = :id"),
            {"id": computer_id},
        )
    }
    inventory = snapshots["inventory"].data if "inventory" in snapshots else {}
    processes = snapshots.get("system_processes")
    return ComputerDetail(
        **view,
        cpu_cores=inventory.get("cpu_cores"),
        memory_bytes=inventory.get("memory_bytes"),
        # `volumes` in the row is the newest sample's list.
        drives=[VolumeUsage(**v) for v in view["volumes"] or []],
        processes=[
            ProcessStatus(**p, title=CATALOG[p["process_key"]].title)
            for p in (processes.data if processes else [])
            if p["process_key"] in CATALOG
        ],
        processes_at=processes.received_at if processes else None,
        findings=await _findings(access, computer_id),
    )


@router.get("/computers/{computer_id}")
async def get_computer(computer_id: UUID, access: Reader) -> ComputerDetail:
    return await load_detail(access, computer_id)


@router.patch("/computers/{computer_id}")
async def update_computer(
    computer_id: UUID, body: UpdateComputerRequest, access: Reader
) -> ComputerDetail:
    """Rename a computer or move it to another lab."""
    before = await load_computer(access, computer_id, manage=True)
    changes: dict[str, Any] = {}
    if body.display_name is not None and (body.display_name or None) != before["display_name"]:
        changes["display_name"] = body.display_name or None
    if body.lab_id is not None and body.lab_id != before["lab_id"]:
        await access.lab(body.lab_id, Permission.COMPUTERS_MANAGE)
        changes["lab_id"] = body.lab_id
    if changes:
        await access.conn.execute(
            text(
                "UPDATE computers SET display_name = :display_name, lab_id = :lab_id, "
                "updated_at = now() WHERE id = :id"
            ),
            {
                "id": computer_id,
                "display_name": before["display_name"],
                "lab_id": before["lab_id"],
                **changes,
            },
        )
        await access.record(
            "computer.updated",
            "computer",
            computer_id,
            before={name: before[name] for name in changes},
            after=changes,
        )
    return await load_detail(access, computer_id)


@router.post("/computers/{computer_id}/retire", status_code=204)
async def retire_computer(computer_id: UUID, access: Reader) -> None:
    """Stop monitoring a computer. Its credential stops working at once."""
    computer = await load_computer(access, computer_id, manage=True)
    for statement in (
        "UPDATE computers SET status = 'retired', updated_at = now() WHERE id = :id",
        "UPDATE agent_credentials SET revoked_at = now() "
        "WHERE computer_id = :id AND revoked_at IS NULL",
        "UPDATE health_findings SET resolved_at = now() "
        "WHERE computer_id = :id AND resolved_at IS NULL",
        "DELETE FROM computer_snapshots WHERE computer_id = :id",
    ):
        await access.conn.execute(text(statement), {"id": computer_id})
    await alerts.resolve(access.conn, "computer_retired", computer_id=computer_id)
    await stop_diagnoses(access.conn, "computer_retired", computer_id=computer_id)
    await cancel_open(access.conn, access.actor, "computer_retired", computer_id=computer_id)
    await access.record("computer.retired", "computer", computer_id, name=computer["name"])


# Period: total length, step between points and source table. Raw samples are
# kept for 14 days, so longer periods use the hourly summaries.
PERIODS: dict[Period, tuple[timedelta, timedelta, bool]] = {
    "24h": (timedelta(hours=24), timedelta(minutes=5), False),
    "7d": (timedelta(days=7), timedelta(minutes=30), False),
    "30d": (timedelta(days=30), timedelta(hours=3), True),
    "90d": (timedelta(days=90), timedelta(hours=8), True),
}
RAW_POINTS = """
    SELECT date_bin(:step, ts, TIMESTAMPTZ '2000-01-01T00:00Z') AS at, avg(cpu_percent) AS cpu,
        avg(memory_percent) AS memory, avg(disk_max_percent) AS disk
    FROM metric_samples WHERE computer_id = :id AND ts > :start GROUP BY at ORDER BY at
"""
HOURLY_POINTS = """
    SELECT date_bin(:step, hour, TIMESTAMPTZ '2000-01-01T00:00Z') AS at,
        sum(cpu_avg * sample_count) / sum(sample_count) FILTER (WHERE cpu_avg IS NOT NULL) AS cpu,
        sum(memory_avg * sample_count)
            / sum(sample_count) FILTER (WHERE memory_avg IS NOT NULL) AS memory,
        sum(disk_avg * sample_count)
            / sum(sample_count) FILTER (WHERE disk_avg IS NOT NULL) AS disk
    FROM metric_rollups_hourly WHERE computer_id = :id AND hour > :start GROUP BY at ORDER BY at
"""


@router.get("/computers/{computer_id}/metrics")
async def get_metrics(computer_id: UUID, access: Reader, period: Period = "24h") -> MetricSeries:
    """Averages over time. Gaps are left out rather than filled."""
    await load_computer(access, computer_id)
    length, step, hourly = PERIODS[period]
    end = datetime.now(UTC)
    rows = await access.conn.execute(
        text(HOURLY_POINTS if hourly else RAW_POINTS),
        {"id": computer_id, "start": end - length, "step": step},
    )
    return MetricSeries(
        start=end - length,
        end=end,
        step_seconds=int(step.total_seconds()),
        points=[MetricPoint(**row) for row in rows.mappings()],
    )


REPORT_HOURS = 24
METRIC_NAMES = {
    "cpu_percent": "Processor",
    "memory_percent": "Memory",
    "disk_max_percent": "Fullest drive",
}


async def build_report(access: Access, computer_id: UUID) -> DiagnosticReport:
    computer = await load_detail(access, computer_id)
    summaries = []
    samples = 0
    for column, title in METRIC_NAMES.items():
        row = (
            await access.conn.execute(
                text(
                    f"""
                    SELECT count(*) AS total, avg({column}) AS average, max({column}) AS highest,
                        percentile_cont(0.95) WITHIN GROUP (ORDER BY {column}) AS p95
                    FROM metric_samples
                    WHERE computer_id = :id AND ts > now() - make_interval(hours => :hours)
                    """  # noqa: S608 - fixed column names
                ),
                {"id": computer_id, "hours": REPORT_HOURS},
            )
        ).one()
        samples = row.total
        if row.average is not None:
            summaries.append(
                MetricSummary(title=title, average=row.average, p95=row.p95, highest=row.highest)
            )
    enrolled_minutes = (datetime.now(UTC) - computer.created_at).total_seconds() / 60
    expected = max(1, min(REPORT_HOURS * 60, int(enrolled_minutes)))
    # Samples buffered before enrollment cannot push this above 100%.
    coverage = min(100, round(100 * samples / expected))
    open_findings = [f for f in computer.findings if f.resolved_at is None]

    limitations = [LIMITS["rules"]]
    if computer.health == "monitoring_off":
        limitations.append(LIMITS["monitoring_off"])
    elif computer.health in ("offline", "switched_off"):
        limitations.append(LIMITS[computer.health])
    if coverage < 90:
        limitations.append(LIMITS["coverage"].format(coverage))
    if computer.processes_at is None:
        limitations.append(LIMITS["processes"])

    return DiagnosticReport(
        generated_at=datetime.now(UTC),
        period_hours=REPORT_HOURS,
        computer=computer,
        summary=SUMMARIES[computer.health],
        findings=open_findings,
        recent_findings=[f for f in computer.findings if f.resolved_at],
        metrics=summaries,
        coverage_percent=coverage,
        limitations=limitations,
    )


@router.get("/computers/{computer_id}/diagnostic-report")
async def diagnostic_report(computer_id: UUID, access: Reader) -> DiagnosticReport:
    """Explain a computer's condition from fixed rules. No AI is involved."""
    return await build_report(access, computer_id)


# --- Enrollment tokens ---

TOKEN_FIELDS = "id, lab_id, reinstall, max_uses, used_count, expires_at, created_at"  # noqa: S105


@router.post("/labs/{lab_id}/enrollment-tokens", status_code=201)
async def create_enrollment_token(
    lab_id: UUID, body: CreateEnrollmentTokenRequest, access: Reader
) -> CreatedEnrollmentToken:
    """Create a token for new computers, or one that also accepts reinstalled ones."""
    await access.lab(lab_id, Permission.COMPUTERS_MANAGE)
    if body.reinstall:
        # Whoever holds it can take over the identity of this lab's computers.
        access.session.require_recent_authentication()
    token = f"ale_{new_token()}"
    row = (
        (
            await access.conn.execute(
                text(
                    f"""
                    INSERT INTO enrollment_tokens
                        (org_id, lab_id, token_hash, reinstall, max_uses, expires_at, created_by)
                    VALUES (:org, :lab, :hash, :reinstall, :uses,
                        now() + make_interval(hours => :hours), :by)
                    RETURNING {TOKEN_FIELDS}
                    """  # noqa: S608
                ),
                {
                    "org": access.org_id,
                    "lab": lab_id,
                    "hash": digest(token),
                    "reinstall": body.reinstall,
                    "uses": body.max_uses,
                    "hours": body.valid_hours,
                    "by": access.session.user_id,
                },
            )
        )
        .mappings()
        .one()
    )
    await access.record(
        "enrollment_token.created",
        "enrollment_token",
        row["id"],
        lab_id=lab_id,
        reinstall=body.reinstall,
        max_uses=body.max_uses,
        valid_hours=body.valid_hours,
    )
    return CreatedEnrollmentToken(**row, token=token)


@router.get("/labs/{lab_id}/enrollment-tokens")
async def list_enrollment_tokens(lab_id: UUID, access: Reader) -> list[EnrollmentToken]:
    """Tokens that still work. Their values are never shown again."""
    await access.lab(lab_id, Permission.COMPUTERS_MANAGE)
    rows = await access.conn.execute(
        text(
            f"""
            SELECT {TOKEN_FIELDS} FROM enrollment_tokens
            WHERE lab_id = :lab AND revoked_at IS NULL AND expires_at > now()
                AND used_count < max_uses
            ORDER BY id DESC LIMIT 200
            """  # noqa: S608
        ),
        {"lab": lab_id},
    )
    return [EnrollmentToken(**row) for row in rows.mappings()]


@router.delete("/enrollment-tokens/{token_id}", status_code=204)
async def revoke_enrollment_token(token_id: UUID, access: Reader) -> None:
    lab_id = await access.conn.scalar(
        text("SELECT lab_id FROM enrollment_tokens WHERE id = :id AND revoked_at IS NULL"),
        {"id": token_id},
    )
    if lab_id is None:
        raise not_found()
    await access.lab(lab_id, Permission.COMPUTERS_MANAGE)
    await access.conn.execute(
        text("UPDATE enrollment_tokens SET revoked_at = now() WHERE id = :id"), {"id": token_id}
    )
    await access.record("enrollment_token.revoked", "enrollment_token", token_id, lab_id=lab_id)


def lab_has_computers() -> ApiError:
    return ApiError(409, "lab_has_computers", "Move or retire this lab's computers first.")
