"""The AI API: the only thing the MCP server can reach.

It can read reduced data and propose an action. It has no route that approves,
sends or runs anything, and none that changes a setting.
"""

import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any
from uuid import UUID

from autopilot_contracts.ai import (
    AiAction,
    AiActionHistory,
    AiActionRequest,
    AiActions,
    AiAlert,
    AiAlerts,
    AiComparedMetric,
    AiComparison,
    AiComputer,
    AiComputers,
    AiComputerSummary,
    AiDrive,
    AiFinding,
    AiLab,
    AiLabDetail,
    AiMetric,
    AiMetrics,
    AiProblemCount,
    AiProcess,
    AiProcesses,
    AiProposal,
    AiReading,
    AiReport,
    Health,
    Metric,
    ProposalRequest,
    Window,
)
from autopilot_process_catalog import CATALOG as PROCESSES
from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import RowMapping, text

from autopilot_server import actions, audit
from autopilot_server.api.agent import RequestLimiter, slow_down
from autopilot_server.api.computers import (
    COMPUTERS,
    build_report,
    load_computer,
    load_detail,
    visible,
)
from autopilot_server.api.deps import Access, Conn, EngineDep, client_ip, load_roles
from autopilot_server.api.errors import ApiError, not_found, permission_denied
from autopilot_server.api.internal import active_session, invalid_token
from autopilot_server.api.maintenance import REQUESTS, available
from autopilot_server.api.paging import Cursor, cut
from autopilot_server.api.schemas import Finding
from autopilot_server.authz import Permission, Role, allows, highest
from autopilot_server.db.context import set_organization, set_user
from autopilot_server.health import CONDITIONS
from autopilot_server.tokens import BadToken, Scope, TokenSigner

REQUESTS_PER_MINUTE = 120
MAX_OPEN_PROPOSALS = 3
MIN_COMPARED = 5
COLUMNS: dict[Metric, str] = {
    "cpu": "cpu_percent",
    "memory": "memory_percent",
    "disk": "disk_max_percent",
}
WINDOWS: dict[Window, timedelta] = {
    "1h": timedelta(hours=1),
    "6h": timedelta(hours=6),
    "24h": timedelta(hours=24),
    "7d": timedelta(days=7),
}

router = APIRouter(prefix="/ai/v1", tags=["ai"])


@dataclass(frozen=True)
class AiAccess(Access):
    """An AI client. It acts for one person and can never do more than they can."""

    session_id: UUID


class AiClient:
    """Requires a valid AI token with a scope, and checks its owner's rights again."""

    def __init__(self, scope: Scope) -> None:
        self.scope = scope

    async def __call__(self, request: Request, conn: Conn, engine: EngineDep) -> AiAccess:
        scheme, _, raw = request.headers.get("authorization", "").partition(" ")
        signer: TokenSigner = request.app.state.token_signer
        try:
            if scheme.lower() != "bearer":
                raise BadToken
            token = signer.verify(raw, "autopilot-ai-api")
        except BadToken:
            raise invalid_token() from None
        limiter: RequestLimiter = request.app.state.ai_limiter
        if not limiter.allow(token.session_id):
            raise slow_down(60)
        session = await active_session(conn, token)

        org = (
            await conn.execute(
                text(
                    "SELECT status, mcp_access_enabled, ai_diagnosis_enabled, monitoring_enabled "
                    "FROM organizations WHERE id = :id"
                ),
                {"id": token.org_id},
            )
        ).one_or_none()
        if org is None or org.status != "active":
            raise invalid_token()
        # Two separate switches: people's own AI clients, and our AI diagnosis.
        allowed = org.ai_diagnosis_enabled if session.computer_id else org.mcp_access_enabled
        if not allowed:
            raise ApiError(403, "ai_disabled", "This is off for the organization.")
        if not org.monitoring_enabled:
            raise ApiError(403, "monitoring_disabled", "Monitoring is off for this organization.")

        await set_user(conn, token.user_id)
        org_role, lab_roles = await load_roles(conn, token.org_id, token.user_id)
        # Only where the person may use AI clients, not everywhere they can look.
        if not allows(org_role, Permission.MCP_USE):
            org_role = None
        lab_roles = {lab: r for lab, r in lab_roles.items() if allows(r, Permission.MCP_USE)}
        if org_role is None and not lab_roles:
            raise permission_denied()
        if org_role is Role.ORG_ADMIN and not await conn.scalar(
            text("SELECT enabled_at IS NOT NULL FROM user_mfa WHERE user_id = :u"),
            {"u": token.user_id},
        ):
            raise ApiError(403, "mfa_setup_required", "Set up two-step verification first.")
        if self.scope not in token.scopes:
            raise ApiError(403, "insufficient_scope", f"This client lacks {self.scope}.")

        role = highest(org_role, *lab_roles.values())
        actor = audit.Actor("ai", token.user_id, role, request.state.request_id, client_ip(request))
        await self._record(engine, token.org_id, token.session_id, actor, request)
        return AiAccess(
            conn,
            token.org_id,
            token.user_id,
            actor,
            org_role,
            lab_roles,
            token.session_id,
            only_computer=session.computer_id,
        )

    @staticmethod
    async def _record(
        engine: EngineDep, org_id: UUID, session_id: UUID, actor: audit.Actor, request: Request
    ) -> None:
        # A separate transaction: failed calls stay on record, and nobody waits for a slow read.
        async with engine.begin() as conn:
            await set_organization(conn, org_id)
            await conn.execute(
                text("UPDATE mcp_sessions SET last_used_at = now() WHERE id = :id"),
                {"id": session_id},
            )
            await audit.record(
                conn,
                actor,
                "mcp.request",
                target_type="mcp_session",
                target_id=session_id,
                data={"method": request.method, "path": request.url.path},
            )


ComputersRead = Annotated[AiAccess, Depends(AiClient("computers:read"), scope="function")]
MetricsRead = Annotated[AiAccess, Depends(AiClient("metrics:read"), scope="function")]
ActionsRead = Annotated[AiAccess, Depends(AiClient("actions:read"), scope="function")]
ActionsPropose = Annotated[AiAccess, Depends(AiClient("actions:propose"), scope="function")]


_OS = re.compile(
    r"\b(Windows (?:10|11|Server \d{4})|Ubuntu \d{2}|Debian GNU/Linux \d{1,2}|Fedora Linux \d{2}"
    r"|Linux Mint \d{2}|openSUSE Leap \d{2}|Rocky Linux \d{1,2}|AlmaLinux \d{1,2})\b"
)


def short_os(version: str) -> str | None:
    """Only the product and its major version. An edited name may hold anything."""
    found = _OS.search(version)
    return found[1] if found else None


def ago(moment: datetime) -> int:
    return max(0, int((datetime.now(UTC) - moment).total_seconds()))


# --- Labs ---


async def _labs(access: AiAccess, lab_id: UUID | None = None) -> list[AiLab]:
    if access.only_computer:
        raise ApiError(403, "insufficient_scope", "This session covers one computer only.")
    rows = await access.conn.execute(
        text(
            f"""
            SELECT l.id, x.health, count(x.id) AS computers FROM labs l
            LEFT JOIN ({COMPUTERS}) x ON x.lab_id = l.id
            WHERE l.archived_at IS NULL AND (:all_labs OR l.id = ANY(:lab_ids))
                AND (CAST(:lab AS uuid) IS NULL OR l.id = :lab)
            GROUP BY l.id, x.health ORDER BY l.id
            """  # noqa: S608
        ),
        {**visible(access), "lab": lab_id},
    )
    labs: dict[UUID, dict[Health, int]] = {}
    for lab, health, count in rows:
        counts = labs.setdefault(lab, {})
        if health is not None:
            counts[health] = count
    return [
        AiLab(lab_id=lab, computer_count=sum(counts.values()), computers_by_health=counts)
        for lab, counts in labs.items()
    ]


@router.get("/labs")
async def list_labs(access: ComputersRead) -> list[AiLab]:
    return await _labs(access)


@router.get("/labs/{lab_id}")
async def get_lab(lab_id: UUID, access: ComputersRead) -> AiLabDetail:
    found = await _labs(access, lab_id)
    if not found:
        raise not_found()
    rows = await access.conn.execute(
        text(
            """
            SELECT f.kind, f.severity, count(*) AS computers FROM health_findings f
            JOIN computers c ON c.id = f.computer_id
            WHERE f.resolved_at IS NULL AND c.lab_id = :lab AND c.status = 'active'
            GROUP BY f.kind, f.severity ORDER BY f.severity, computers DESC, f.kind
            """
        ),
        {"lab": lab_id},
    )
    return AiLabDetail(
        **found[0].model_dump(),
        open_problems=[
            AiProblemCount(
                kind=row.kind,
                title=CONDITIONS[row.kind].title,
                severity=row.severity,
                computer_count=row.computers,
            )
            for row in rows
        ],
    )


# --- Computers ---


@router.get("/computers")
async def list_computers(
    access: ComputersRead,
    lab_id: UUID | None = None,
    health: Health | None = None,
    limit: Annotated[int, Query(ge=1, le=50)] = 25,
    cursor: Cursor = None,
) -> AiComputers:
    rows = (
        await access.conn.execute(
            text(
                f"""
                SELECT id, lab_id, os_family, health, last_seen_at FROM ({COMPUTERS}) x
                WHERE (CAST(:lab AS uuid) IS NULL OR lab_id = :lab)
                    AND (CAST(:health AS text) IS NULL OR health = :health)
                    AND (CAST(:cursor AS uuid) IS NULL OR id > :cursor)
                ORDER BY id LIMIT :limit
                """  # noqa: S608
            ),
            {
                **visible(access),
                "lab": lab_id,
                "health": health,
                "cursor": cursor,
                "limit": limit + 1,
            },
        )
    ).all()
    page, next_cursor = cut(rows, limit, "id")
    return AiComputers(
        computers=[
            AiComputer(
                computer_id=row.id,
                lab_id=row.lab_id,
                os_family=row.os_family,
                health=row.health,
                observed_seconds_ago=ago(row.last_seen_at),
            )
            for row in page
        ],
        next_cursor=next_cursor,
    )


def _finding(found: Finding) -> AiFinding:
    return AiFinding(
        kind=found.kind,
        title=found.title,
        severity=found.severity,
        value=found.value,
        explanation=found.explanation,
        steps=found.steps,
        opened_seconds_ago=ago(found.opened_at),
        resolved_seconds_ago=ago(found.resolved_at) if found.resolved_at else None,
    )


@router.get("/computers/{computer_id}/summary")
async def get_summary(computer_id: UUID, access: ComputersRead) -> AiComputerSummary:
    pc = await load_detail(access, computer_id)
    return AiComputerSummary(
        computer_id=pc.id,
        lab_id=pc.lab_id,
        os_family=pc.os_family,
        os=short_os(pc.os_version),
        health=pc.health,
        observed_seconds_ago=ago(pc.last_seen_at),
        cpu_cores=pc.cpu_cores,
        memory_bytes=pc.memory_bytes,
        uptime_seconds=ago(pc.boot_time) if pc.boot_time else None,
        maintenance_ready=pc.executor_version is not None,
        latest=AiReading(
            cpu_percent=pc.latest.cpu_percent,
            memory_percent=pc.latest.memory_percent,
            disk_max_percent=pc.latest.disk_max_percent,
            observed_seconds_ago=ago(pc.latest.ts),
        )
        if pc.latest
        else None,
        drives=[
            AiDrive(drive=d.name, total_bytes=d.total_bytes, free_bytes=d.free_bytes)
            for d in pc.drives
        ],
        open_findings=[_finding(f) for f in pc.findings if f.resolved_at is None],
    )


@router.get("/computers/{computer_id}/system-processes")
async def get_processes(computer_id: UUID, access: ComputersRead) -> AiProcesses:
    """Only catalog entries that the organization chose to monitor."""
    pc = await load_detail(access, computer_id)
    return AiProcesses(
        available=pc.processes_at is not None,
        observed_seconds_ago=ago(pc.processes_at) if pc.processes_at else None,
        processes=[
            AiProcess(
                process_key=p.process_key,
                title=PROCESSES[p.process_key].title,
                state=p.state,
                cpu_percent=p.cpu_percent,
                memory_bytes=p.memory_bytes,
            )
            for p in pc.processes
        ],
    )


# --- Metrics ---


async def _metrics(access: AiAccess, computer_id: UUID, window: Window) -> list[AiMetric]:
    found = []
    for metric, column in COLUMNS.items():
        row = (
            await access.conn.execute(
                text(
                    f"""
                    SELECT count({column}) AS samples, avg({column}) AS average,
                        max({column}) AS highest,
                        percentile_cont(0.95) WITHIN GROUP (ORDER BY {column}) AS p95
                    FROM metric_samples
                    WHERE computer_id = :id AND ts > now() - CAST(:length AS interval)
                    """  # noqa: S608 - fixed column names
                ),
                {"id": computer_id, "length": WINDOWS[window]},
            )
        ).one()
        if row.samples:
            found.append(
                AiMetric(
                    metric=metric,
                    average_percent=round(row.average, 1),
                    p95_percent=round(row.p95, 1),
                    highest_percent=round(row.highest, 1),
                    sample_count=row.samples,
                )
            )
    return found


@router.get("/computers/{computer_id}/metric-summary")
async def get_metric_summary(
    computer_id: UUID, access: MetricsRead, window: Window = "24h"
) -> AiMetrics:
    """Averages and peaks. Single readings are never shared."""
    await load_computer(access, computer_id)
    return AiMetrics(window=window, metrics=await _metrics(access, computer_id, window))


@router.get("/computers/{computer_id}/lab-comparison")
async def compare_with_lab(computer_id: UUID, access: MetricsRead) -> AiComparison:
    """This computer's averages for 24 hours next to the median of its lab."""
    computer = await load_computer(access, computer_id)
    rows = (
        (
            await access.conn.execute(
                text(
                    """
                    SELECT c.id, avg(cpu_percent) AS cpu, avg(memory_percent) AS memory,
                        avg(disk_max_percent) AS disk
                    FROM computers c JOIN metric_samples m ON m.computer_id = c.id
                    WHERE c.lab_id = :lab AND c.status = 'active'
                        AND m.ts > now() - interval '24 hours' GROUP BY c.id
                    """
                ),
                {"lab": computer["lab_id"]},
            )
        )
        .mappings()
        .all()
    )
    own = next((row for row in rows if row["id"] == computer_id), None)
    if own is None or len(rows) - 1 < MIN_COMPARED:
        return AiComparison(compared_computers=None, metrics=[])
    metrics = []
    for metric in COLUMNS:
        others = sorted(
            row[metric] for row in rows if row["id"] != computer_id and row[metric] is not None
        )
        if own[metric] is not None and len(others) >= MIN_COMPARED:
            half = len(others) // 2
            median = (others[half] + others[~half]) / 2
            metrics.append(
                AiComparedMetric(
                    metric=metric,
                    this_computer=round(own[metric], 1),
                    lab_median=round(median, 1),
                )
            )
    return AiComparison(compared_computers=len(rows) - 1, metrics=metrics)


@router.get("/computers/{computer_id}/diagnostic-report")
async def get_report(computer_id: UUID, access: MetricsRead) -> AiReport:
    """The same fixed rules as in the web app, without anything that names the computer."""
    report = await build_report(access, computer_id)
    return AiReport(
        computer_id=computer_id,
        health=report.computer.health,
        summary=report.summary,
        open_findings=[_finding(f) for f in report.findings],
        recent_findings=[_finding(f) for f in report.recent_findings],
        metrics=await _metrics(access, computer_id, "24h"),
        coverage_percent=report.coverage_percent,
        limitations=report.limitations,
    )


@router.get("/computers/{computer_id}/alerts")
async def list_alerts(computer_id: UUID, access: MetricsRead) -> AiAlerts:
    """Active alerts first, then the newest that ended. Rule names are left out."""
    await load_computer(access, computer_id)
    rows = await access.conn.execute(
        text(
            """
            SELECT id, status, severity, rule_snapshot AS rule, trigger_value, last_value,
                opened_at, resolved_at
            FROM alerts WHERE computer_id = :id
            ORDER BY status = 'resolved', id DESC LIMIT 20
            """
        ),
        {"id": computer_id},
    )
    return AiAlerts(
        alerts=[
            AiAlert(
                alert_id=row.id,
                status=row.status,
                severity=row.severity,
                metric=row.rule["metric"],
                threshold=row.rule["threshold"],
                service_key=row.rule["service_key"],
                duration_minutes=row.rule["duration_minutes"],
                trigger_value=row.trigger_value,
                last_value=row.last_value,
                opened_seconds_ago=ago(row.opened_at),
                resolved_seconds_ago=ago(row.resolved_at) if row.resolved_at else None,
            )
            for row in rows
        ]
    )


# --- Actions ---


def _request_fields(row: RowMapping) -> dict[str, Any]:
    result = row["result"] or {}
    return {
        "request_id": row["id"],
        "computer_id": row["computer_id"],
        "action_key": row["action_key"],
        "risk": row["risk"],
        "status": row["status"],
        "proposed_by": "ai" if row["requester_type"] == "ai" else "person",
        "created_seconds_ago": ago(row["created_at"]),
        "result_code": result.get("code"),
        "result_metrics": result.get("metrics", {}),
    }


async def _find_request(access: AiAccess, request_id: UUID) -> dict[str, Any]:
    row = (
        (
            await access.conn.execute(
                text(f"{REQUESTS} AND r.id = :id"), {**visible(access), "id": request_id}
            )
        )
        .mappings()
        .one_or_none()
    )
    if row is None:
        raise not_found()
    return _request_fields(row)


@router.get("/computers/{computer_id}/available-actions")
async def get_available_actions(computer_id: UUID, access: ActionsRead) -> AiActions:
    found = await available(access, computer_id)
    return AiActions(
        blocked_by=found.blocked_by,
        actions=[
            AiAction(
                action_key=a.action_key,
                title=a.title,
                effect=a.effect,
                risk=a.risk,
                approved_by=a.approver,
                params_schema=a.params_schema,
            )
            for a in found.actions
        ],
    )


@router.get("/computers/{computer_id}/action-history")
async def get_action_history(computer_id: UUID, access: ActionsRead) -> AiActionHistory:
    """The newest 20 requests, so the same fix is not suggested again and again."""
    await load_computer(access, computer_id)
    rows = await access.conn.execute(
        text(f"{REQUESTS} AND r.computer_id = :id ORDER BY r.id DESC LIMIT 20"),
        {**visible(access), "id": computer_id},
    )
    return AiActionHistory(
        requests=[AiActionRequest(**_request_fields(r)) for r in rows.mappings()]
    )


@router.get("/action-requests/{request_id}")
async def get_action_request(request_id: UUID, access: ActionsRead) -> AiActionRequest:
    return AiActionRequest(**await _find_request(access, request_id))


@router.post("/action-proposals", status_code=201)
async def propose_action(body: ProposalRequest, access: ActionsPropose) -> AiProposal:
    """Suggest an action. A person must always approve it, whatever its risk."""
    computer = await load_computer(access, body.computer_id)
    if not allows(access.role_in(computer["lab_id"]), Permission.ACTIONS_REQUEST):
        raise permission_denied()
    # One proposal at a time per client, so parallel calls cannot pass the limit.
    await access.conn.execute(
        text("SELECT 1 FROM mcp_sessions WHERE id = :id FOR UPDATE"), {"id": access.session_id}
    )
    waiting = await access.conn.scalar(
        text(
            "SELECT count(*) FROM action_requests "
            "WHERE mcp_session_id = :id AND status = 'pending_approval'"
        ),
        {"id": access.session_id},
    )
    try:
        request_id, new = await actions.create_request(
            access.conn,
            access.actor,
            access.org_id,
            body.computer_id,
            key=body.action_key,
            raw_params=body.params,
            reason=body.reason,
            user_id=access.user_id,
            mcp_session_id=access.session_id,
        )
    except actions.ActionError as error:
        raise ApiError(error.status, error.code, error.detail) from None
    if new and waiting is not None and waiting >= MAX_OPEN_PROPOSALS:
        # Raising undoes the new request.
        raise ApiError(
            409, "proposal_limit_reached", "Wait until a person decides on earlier proposals."
        )
    return AiProposal(**await _find_request(access, request_id), already_open=not new)
