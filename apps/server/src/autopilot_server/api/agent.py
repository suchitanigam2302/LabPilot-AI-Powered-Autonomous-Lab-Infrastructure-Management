"""Agent API. It passes on signed commands but cannot create or change one.

The organization and computer always come from the device credential, never from
the request.
"""

import hmac
import json
import time
from collections import Counter
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any
from uuid import UUID

from autopilot_contracts import (
    FINGERPRINT_HEADER,
    MAX_SAMPLE_AGE_HOURS,
    OLDEST_PROTOCOL_VERSION,
    PROTOCOL_VERSION,
    AgentConfig,
    AgentRequest,
    CommandEvent,
    EnrollRequest,
    EnrollResponse,
    HeartbeatRequest,
    HeartbeatResponse,
    MetricsRequest,
    MetricsResponse,
    Sample,
    SnapshotRequest,
)
from autopilot_process_catalog import CATALOG
from fastapi import APIRouter, Depends, Request
from pydantic import ValidationError
from sqlalchemy import Row, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection

from autopilot_server import actions, audit, throttle
from autopilot_server.api.deps import Conn, EngineDep, Public, client_ip
from autopilot_server.api.errors import ApiError, not_found
from autopilot_server.db.context import set_organization
from autopilot_server.monitoring import MonitoringSettings, hold_settings
from autopilot_server.security import digest, new_token

router = APIRouter(prefix="/agent/v1", tags=["agent"])

REQUESTS_PER_MINUTE = 40
FUTURE_TOLERANCE = timedelta(minutes=5)
# One hour more than agents keep, so the edge of the buffer is not refused.
MAX_AGE = timedelta(hours=MAX_SAMPLE_AGE_HOURS + 1)


class RequestLimiter:
    """Counts requests per caller and minute, in this process only."""

    def __init__(self, per_minute: int) -> None:
        self._per_minute = per_minute
        self._minute = 0
        self._counts: Counter[UUID] = Counter()

    def allow(self, caller: UUID) -> bool:
        minute = int(time.monotonic() // 60)
        if minute != self._minute:
            self._minute = minute
            self._counts.clear()
        self._counts[caller] += 1
        return self._counts[caller] <= self._per_minute


def slow_down(seconds: int) -> ApiError:
    return ApiError(429, "rate_limited", "Too many requests.", {"Retry-After": str(seconds)})


def _suspended() -> ApiError:
    return ApiError(403, "organization_suspended", "This organization is suspended.")


def _monitoring_off() -> ApiError:
    return ApiError(403, "monitoring_disabled", "Monitoring is off for this organization.")


@dataclass(frozen=True)
class Agent:
    conn: AsyncConnection
    computer_id: UUID
    org_id: UUID
    actor: audit.Actor


async def current_agent(request: Request, conn: Conn) -> Agent:
    scheme, _, credential = request.headers.get("authorization", "").partition(" ")
    row = None
    if scheme.lower() == "bearer" and credential.startswith("ald_"):
        row = (
            await conn.execute(
                text("SELECT * FROM find_agent(:hash)"), {"hash": digest(credential)}
            )
        ).one_or_none()
    if row is None:
        raise ApiError(401, "credential_revoked", "Enroll this computer again.")
    limiter: RequestLimiter = request.app.state.agent_limiter
    if not limiter.allow(row.computer_id):
        raise slow_down(60)
    fingerprint = request.headers.get(FINGERPRINT_HEADER, "")
    if not hmac.compare_digest(fingerprint.encode(), row.fingerprint_hash.encode()):
        # Refuse the copy, but leave the original computer working.
        await _record_conflict(conn, row.org_id, row.computer_id)
        raise ApiError(409, "identity_conflict", "Another computer uses this identity.")
    if row.org_status != "active":
        raise _suspended()
    await set_organization(conn, row.org_id)
    actor = audit.Actor(
        "agent", row.computer_id, None, request.state.request_id, client_ip(request)
    )
    return Agent(conn, row.computer_id, row.org_id, actor)


async def _record_conflict(conn: AsyncConnection, org_id: UUID, computer_id: UUID) -> None:
    await set_organization(conn, org_id)
    await conn.execute(
        text(
            """
            UPDATE computers SET identity_conflict_at = now() WHERE id = :id
                AND (identity_conflict_at IS NULL
                    OR identity_conflict_at < now() - interval '10 minutes')
            """
        ),
        {"id": computer_id},
    )
    # Now, because the refused request rolls back.
    await conn.commit()


CurrentAgent = Annotated[Agent, Depends(current_agent, scope="function")]


def _check_version(body: AgentRequest) -> None:
    if body.protocol_version < OLDEST_PROTOCOL_VERSION:
        raise ApiError(426, "agent_upgrade_required", "Install a supported agent version.")
    if body.protocol_version > PROTOCOL_VERSION:
        # The agent is fine and this server is behind, so it should simply try again later.
        raise ApiError(503, "server_upgrade_required", "This server is older than the agent.")


async def _settings(agent: Agent) -> MonitoringSettings:
    settings = await hold_settings(agent.conn, agent.org_id)
    if settings is None:
        raise _suspended()
    return settings


@router.post("/enroll", status_code=201, dependencies=[Public])
async def enroll(body: EnrollRequest, request: Request, engine: EngineDep) -> EnrollResponse:
    """Exchange an enrollment token for a credential that belongs to one computer."""
    _check_version(body)
    ip = client_ip(request)
    # Only failures count, because a whole lab often shares one address.
    async with engine.begin() as conn:
        attempt = await throttle.begin_attempt(
            conn, "enroll", body.enrollment_token, ip, throttle.ENROLL
        )
    async with engine.begin() as conn:
        response = await _enroll(conn, body, request.state.request_id, ip)
        await throttle.succeed(conn, attempt)
    return response


async def _enroll(
    conn: AsyncConnection, body: EnrollRequest, request_id: str, ip: str
) -> EnrollResponse:
    token = (
        await conn.execute(
            text("SELECT * FROM find_enrollment_token(:hash)"),
            {"hash": digest(body.enrollment_token)},
        )
    ).one_or_none()
    if token is None:
        raise _bad_token()
    await set_organization(conn, token.org_id)
    settings = await hold_settings(conn, token.org_id)
    if settings is None:
        raise _suspended()
    if not settings.monitoring_enabled:
        raise _monitoring_off()
    reinstall = await conn.scalar(
        text(
            """
            UPDATE enrollment_tokens SET used_count = used_count + 1
            WHERE id = :id AND used_count < max_uses AND revoked_at IS NULL AND expires_at > now()
            RETURNING reinstall
            """
        ),
        {"id": token.id},
    )
    lab = await conn.scalar(
        text("SELECT id FROM labs WHERE id = :id AND archived_at IS NULL FOR SHARE"),
        {"id": token.lab_id},
    )
    if reinstall is None or lab is None:
        raise _bad_token()
    values = body.model_dump(
        include={"hostname", "os_family", "os_version", "agent_version", "fingerprint_hash"}
    )
    actor = audit.Actor("agent", None, None, request_id, ip)
    computer_id = None
    if reinstall:
        computer_id = await _take_back(conn, token, values, actor)
    if computer_id is None:
        computer_id = await _add_computer(conn, token, values, actor)
    credential = f"ald_{new_token()}"
    await conn.execute(
        text(
            "INSERT INTO agent_credentials (org_id, computer_id, token_hash) "
            "VALUES (:org, :computer, :hash)"
        ),
        {"org": token.org_id, "computer": computer_id, "hash": digest(credential)},
    )
    return EnrollResponse(
        computer_id=str(computer_id),
        org_id=str(token.org_id),
        credential=credential,
        server_time=datetime.now(UTC),
    )


async def _add_computer(
    conn: AsyncConnection, token: Row[Any], values: dict[str, Any], actor: audit.Actor
) -> UUID:
    try:
        computer_id: UUID = (
            await conn.execute(
                text(
                    """
                    INSERT INTO computers (org_id, lab_id, hostname, os_family, os_version,
                        agent_version, fingerprint_hash)
                    VALUES (:org, :lab, :hostname, :os_family, :os_version, :agent_version,
                        :fingerprint_hash)
                    RETURNING id
                    """
                ),
                {**values, "org": token.org_id, "lab": token.lab_id},
            )
        ).scalar_one()
    except IntegrityError:
        # Otherwise a stolen token could silently take over an enrolled computer.
        raise ApiError(
            409,
            "identity_conflict",
            "This computer is already enrolled. Use a token for reinstalled computers.",
        ) from None
    await audit.record(
        conn,
        replace(actor, id=computer_id),
        "computer.enrolled",
        target_type="computer",
        target_id=computer_id,
        data={"hostname": values["hostname"], "lab_id": token.lab_id, "token_id": token.id},
    )
    return computer_id


async def _take_back(
    conn: AsyncConnection, token: Row[Any], values: dict[str, Any], actor: audit.Actor
) -> UUID | None:
    """Give a reinstalled computer its old record. None if the computer is new."""
    old = (
        await conn.execute(
            text(
                "SELECT id, lab_id, hostname, shut_down_at IS NULL "
                "AND last_seen_at > now() - interval '5 minutes' AS working FROM computers "
                "WHERE fingerprint_hash = :fingerprint AND status = 'active' FOR UPDATE"
            ),
            {"fingerprint": values["fingerprint_hash"]},
        )
    ).one_or_none()
    if old is None:
        return None
    if old.lab_id != token.lab_id:
        raise ApiError(
            409, "identity_conflict", "This computer belongs to another lab. Use that lab's token."
        )
    if old.working:
        # A different computer with the same identifiers, or a stolen token.
        raise ApiError(
            409,
            "identity_conflict",
            "A computer with this identity is still working. If this is the reinstalled one, "
            "try again in 5 minutes.",
        )
    actor = replace(actor, id=old.id)
    for statement in (
        # The history and the name that people gave it stay. The rest described the old system.
        """
        UPDATE computers SET hostname = :hostname, os_family = :os_family,
            os_version = :os_version, agent_version = :agent_version, last_seen_at = now(),
            boot_time = NULL, shut_down_at = NULL, identity_conflict_at = NULL,
            executor_version = NULL, executor_actions = '{}', executor_seen_at = NULL,
            updated_at = now()
        WHERE id = :id
        """,
        "UPDATE agent_credentials SET revoked_at = now() "
        "WHERE computer_id = :id AND revoked_at IS NULL",
        "UPDATE health_findings SET resolved_at = now() "
        "WHERE computer_id = :id AND resolved_at IS NULL",
        "DELETE FROM computer_snapshots WHERE computer_id = :id",
    ):
        await conn.execute(text(statement), {**values, "id": old.id})
    await actions.cancel_open(conn, actor, "computer_reinstalled", computer_id=old.id)
    await audit.record(
        conn,
        actor,
        "computer.reinstalled",
        target_type="computer",
        target_id=old.id,
        data={
            "hostname": values["hostname"],
            "previous_hostname": old.hostname,
            "lab_id": token.lab_id,
            "token_id": token.id,
        },
    )
    computer_id: UUID = old.id
    return computer_id


def _bad_token() -> ApiError:
    return ApiError(
        401, "invalid_enrollment_token", "This enrollment token is wrong, used up or expired."
    )


@router.post("/heartbeat")
async def heartbeat(body: HeartbeatRequest, agent: CurrentAgent) -> HeartbeatResponse:
    """Report that the computer is on, and receive the current settings."""
    _check_version(body)
    settings = await _settings(agent)
    command = None
    if settings.monitoring_enabled and body.shutting_down:
        # It can no longer use a command, and says nothing about its maintenance program.
        await agent.conn.execute(
            text("UPDATE computers SET last_seen_at = now(), shut_down_at = now() WHERE id = :id"),
            {"id": agent.computer_id},
        )
    elif settings.monitoring_enabled:
        await agent.conn.execute(
            text(
                """
                UPDATE computers SET last_seen_at = now(), shut_down_at = NULL,
                    agent_version = :version,
                    boot_time = COALESCE(:boot, boot_time),
                    executor_version = :executor, executor_actions = CAST(:actions AS jsonb),
                    executor_seen_at = CASE WHEN CAST(:executor AS text) IS NOT NULL THEN now() END
                WHERE id = :id
                """
            ),
            {
                "id": agent.computer_id,
                "version": body.agent_version,
                "boot": body.boot_time,
                "executor": body.executor.version if body.executor else None,
                "actions": json.dumps(body.executor.actions if body.executor else {}),
            },
        )
        # Without its maintenance program the computer could not use a command.
        if body.executor:
            command = await actions.deliver_command(agent.conn, agent.actor, agent.computer_id)
    return HeartbeatResponse(
        server_time=datetime.now(UTC),
        monitoring_enabled=settings.monitoring_enabled,
        config=AgentConfig(process_keys=sorted(settings.process_keys)),
        command=command,
    )


@router.post("/commands/{command_id}/events", status_code=202)
async def command_event(
    command_id: UUID, body: CommandEvent, agent: CurrentAgent
) -> dict[str, bool]:
    """Report the progress of a command. Works while monitoring is off, because a person
    approved the action and needs to know how it ended."""
    _check_version(body)
    if not await actions.apply_event(agent.conn, agent.actor, agent.computer_id, command_id, body):
        raise not_found()
    return {"accepted": True}


@router.post("/metrics", status_code=202)
async def metrics(body: MetricsRequest, agent: CurrentAgent) -> MetricsResponse:
    _check_version(body)
    settings = await _settings(agent)
    if not settings.monitoring_enabled:
        raise _monitoring_off()
    now = datetime.now(UTC)
    pauses = (
        await agent.conn.execute(
            text(
                "SELECT started_at, ended_at FROM monitoring_pauses "
                "WHERE ended_at > now() - make_interval(hours => 26)"
            )
        )
    ).all()
    good: dict[datetime, Sample] = {}
    rejected = 0
    for raw in body.samples:
        try:
            sample = Sample.model_validate(raw)
        except ValidationError:
            rejected += 1
            continue
        # A sample describes the minute that starts at `ts`.
        end = sample.ts + timedelta(minutes=1)
        paused = any(sample.ts <= p.ended_at and end > p.started_at for p in pauses)
        if paused or not now - MAX_AGE < sample.ts < now + FUTURE_TOLERANCE:
            rejected += 1
        else:
            good[sample.ts] = sample
    accepted = 0
    if good:
        rows = [
            {
                "ts": s.ts.isoformat(),
                "cpu_percent": s.cpu_percent,
                "memory_percent": s.memory_percent,
                "disk_max_percent": max((v.used_percent for v in s.volumes), default=None),
                "volumes": [v.model_dump() for v in s.volumes],
            }
            for s in good.values()
        ]
        result = await agent.conn.execute(
            text(
                """
                INSERT INTO metric_samples (org_id, computer_id, ts, cpu_percent, memory_percent,
                    disk_max_percent, volumes)
                SELECT :org, :computer, r.ts, r.cpu_percent, r.memory_percent,
                    r.disk_max_percent, r.volumes
                FROM jsonb_to_recordset(CAST(:rows AS jsonb)) AS r(ts timestamptz,
                    cpu_percent real, memory_percent real, disk_max_percent real, volumes jsonb)
                ON CONFLICT DO NOTHING
                """
            ),
            {"org": agent.org_id, "computer": agent.computer_id, "rows": json.dumps(rows)},
        )
        accepted = result.rowcount
    return MetricsResponse(
        accepted=accepted, duplicates=len(body.samples) - rejected - accepted, rejected=rejected
    )


@router.post("/snapshot", status_code=202)
async def snapshot(body: SnapshotRequest, agent: CurrentAgent) -> dict[str, bool]:
    _check_version(body)
    settings = await _settings(agent)
    if not settings.monitoring_enabled:
        raise _monitoring_off()
    if body.inventory:
        await agent.conn.execute(
            text(
                "UPDATE computers SET hostname = :hostname, os_version = :os_version WHERE id = :id"
            ),
            {
                "id": agent.computer_id,
                "hostname": body.inventory.hostname,
                "os_version": body.inventory.os_version,
            },
        )
        await _store(
            agent, "inventory", body.inventory.model_dump(include={"cpu_cores", "memory_bytes"})
        )
    if body.system_processes is not None and settings.process_keys:
        # Checked again here, because the server must not trust an agent's filter.
        readings = {}
        for reading in body.system_processes:
            entry = CATALOG.get(reading.process_key)
            if entry is None or entry.key not in settings.process_keys:
                continue
            readings[entry.key] = reading.model_dump(
                exclude=None if entry.reports_usage else {"cpu_percent", "memory_bytes"}
            )
        await _store(agent, "system_processes", list(readings.values()))
    return {"accepted": True}


async def _store(agent: Agent, kind: str, data: object) -> None:
    await agent.conn.execute(
        text(
            """
            INSERT INTO computer_snapshots (org_id, computer_id, kind, data)
            VALUES (:org, :computer, :kind, CAST(:data AS jsonb))
            ON CONFLICT (computer_id, kind)
                DO UPDATE SET data = excluded.data, received_at = now()
            """
        ),
        {
            "org": agent.org_id,
            "computer": agent.computer_id,
            "kind": kind,
            "data": json.dumps(data),
        },
    )
