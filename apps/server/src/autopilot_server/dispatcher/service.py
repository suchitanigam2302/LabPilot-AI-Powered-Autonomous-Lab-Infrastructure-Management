"""Turns approved requests into signed commands, and closes those that got no answer.

The dispatcher trusts nobody's earlier decision. It checks every rule again,
from the database, immediately before it signs.
"""

from datetime import timedelta
from typing import Any, Literal
from uuid import UUID, uuid4

import structlog
from autopilot_action_catalog import CATALOG, Action, request_hash, validate_params
from autopilot_contracts import ENVELOPE_SECONDS
from pydantic import ValidationError
from sqlalchemy import RowMapping, text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from autopilot_server import audit
from autopilot_server.actions import set_status
from autopilot_server.authz import Role, highest, may_approve
from autopilot_server.db.context import set_organization
from autopilot_server.dispatcher.envelope import CommandSigner

log = structlog.stdlib.get_logger(__name__)
SYSTEM = audit.Actor("system", role="dispatcher")
ONLINE_MINUTES = 2
# How long after a command expires its first answer may still arrive.
REPLY_GRACE = timedelta(minutes=2)

_WORK = f"""
    SELECT r.id FROM action_requests r JOIN computers c ON c.id = r.computer_id
    WHERE r.status IN ('dispatched', 'running')
        OR (r.status IN ('pending_approval', 'approved') AND r.expires_at <= now())
        OR (r.status = 'approved' AND (c.status <> 'active'
            OR c.last_seen_at > now() - interval '{ONLINE_MINUTES} minutes'))
    ORDER BY r.id LIMIT 500
"""  # noqa: S608 - fixed text


async def run_once(engine: AsyncEngine, signer: CommandSigner) -> int:
    """Look at every open request once. Returns how many commands were signed."""
    async with engine.connect() as conn:
        organizations = list(await conn.scalars(text("SELECT open_action_organizations()")))
    signed = 0
    for org_id in organizations:
        async with engine.begin() as conn:
            await set_organization(conn, org_id)
            waiting = list(await conn.scalars(text(_WORK)))
        for request_id in waiting:
            try:
                async with engine.begin() as conn:
                    await set_organization(conn, org_id)
                    signed += await _process(conn, signer, request_id)
            except Exception as error:
                # One bad request must not stop the others.
                log.exception(
                    "request_failed", request_id=str(request_id), error_type=type(error).__name__
                )
    return signed


async def _process(conn: AsyncConnection, signer: CommandSigner, request_id: UUID) -> bool:
    request = (
        (
            await conn.execute(
                text(
                    "SELECT *, now() AS now, expires_at <= now() AS ended FROM action_requests "
                    "WHERE id = :id FOR UPDATE SKIP LOCKED"
                ),
                {"id": request_id},
            )
        )
        .mappings()
        .one_or_none()
    )
    if request is None:
        return False
    status = request["status"]
    if status in ("pending_approval", "approved") and request["ended"]:
        await _close(conn, request, "expired", "expired")
    elif status in ("dispatched", "running"):
        await _settle(conn, request)
    elif status == "approved":
        return await _dispatch(conn, signer, request)
    return False


async def _close(
    conn: AsyncConnection,
    request: RowMapping,
    status: Literal["expired", "cancelled", "unknown"],
    code: str,
) -> None:
    await set_status(conn, request["id"], status, {"code": code})
    await audit.record(
        conn, SYSTEM, f"action.{status}", data={"code": code}, action_request_id=request["id"]
    )


async def _settle(conn: AsyncConnection, request: RowMapping) -> None:
    """Decide what silence means."""
    command = (
        await conn.execute(
            text(
                "SELECT id, attempt, expires_at, delivered_at, accepted_at FROM action_commands "
                "WHERE action_request_id = :id ORDER BY attempt DESC LIMIT 1"
            ),
            {"id": request["id"]},
        )
    ).one()
    now = request["now"]
    if request["status"] == "running":
        action = CATALOG.get(request["action_key"])
        seconds = action.timeout_seconds(request["params"]) if action else 0
        if now > command.accepted_at + timedelta(seconds=seconds):
            await _finish_command(conn, command.id, "unknown")
            await _close(conn, request, "unknown", "no_result")
    elif command.delivered_at is None:
        # It never left the server, so sending it again is safe.
        if now > command.expires_at and await _finish_command(conn, command.id, "lapsed"):
            await set_status(conn, request["id"], "approved")
            await audit.record(
                conn,
                SYSTEM,
                "action.lapsed",
                data={"command_id": command.id, "attempt": command.attempt},
                action_request_id=request["id"],
            )
    elif now > command.expires_at + REPLY_GRACE:
        # The computer has it and may have run it. Sending it again could run it twice.
        await _finish_command(conn, command.id, "unknown")
        await _close(conn, request, "unknown", "no_reply")


async def _finish_command(
    conn: AsyncConnection, command_id: UUID, outcome: Literal["lapsed", "unknown"]
) -> bool:
    changed = await conn.scalar(
        text(
            "UPDATE action_commands SET outcome = :outcome, finished_at = now() "
            "WHERE id = :id AND outcome IS NULL "
            "AND (:outcome <> 'lapsed' OR delivered_at IS NULL) RETURNING id"
        ),
        {"id": command_id, "outcome": outcome},
    )
    return changed is not None


async def _dispatch(conn: AsyncConnection, signer: CommandSigner, request: RowMapping) -> bool:
    state = await _load_state(conn, request)
    if code := await _refusal(conn, request, state):
        await _close(conn, request, "cancelled", code)
        return False
    if not state["ready"]:
        return False  # Offline or busy. The approval waits until it expires.
    action = CATALOG[request["action_key"]]
    command_id = uuid4()
    issued_at = request["now"]
    expires_at = issued_at + timedelta(seconds=ENVELOPE_SECONDS)
    envelope = signer.sign(
        command_id=command_id,
        action_request_id=request["id"],
        org_id=request["org_id"],
        computer_id=request["computer_id"],
        action_key=action.key,
        action_version=action.version,
        params=validate_params(action, request["params"]),
        issued_at=issued_at,
        expires_at=expires_at,
    )
    attempt = await conn.scalar(
        text(
            """
            INSERT INTO action_commands (id, org_id, computer_id, action_request_id, attempt,
                envelope, key_id, issued_at, expires_at)
            VALUES (:id, :org, :computer, :request,
                (SELECT count(*) + 1 FROM action_commands WHERE action_request_id = :request),
                :envelope, :key, :issued, :expires)
            RETURNING attempt
            """
        ),
        {
            "id": command_id,
            "org": request["org_id"],
            "computer": request["computer_id"],
            "request": request["id"],
            "envelope": envelope,
            "key": signer.key_id,
            "issued": issued_at,
            "expires": expires_at,
        },
    )
    await set_status(conn, request["id"], "dispatched")
    await audit.record(
        conn,
        SYSTEM,
        "action.dispatched",
        target_type="computer",
        target_id=request["computer_id"],
        data={
            "command_id": command_id,
            "attempt": attempt,
            "key_id": signer.key_id,
            "request_hash": request["request_hash"],
            "expires_at": expires_at,
        },
        action_request_id=request["id"],
    )
    log.info("command_signed", command_id=str(command_id), action=action.key)
    return True


async def _load_state(conn: AsyncConnection, request: RowMapping) -> RowMapping:
    return (
        (
            await conn.execute(
                text(
                    f"""
                    SELECT o.monitoring_enabled, o.maintenance_enabled,
                        o.require_distinct_approver, c.lab_id, c.os_family,
                        c.status AS computer_status, COALESCE(p.enabled, false) AS policy_enabled,
                        c.executor_actions ->> r.action_key AS installed_version,
                        a.decision, a.decided_by, a.request_hash AS approved_hash,
                        o.status = 'active' AND o.monitoring_enabled
                            AND c.last_seen_at > now() - interval '{ONLINE_MINUTES} minutes'
                            AND COALESCE(c.executor_seen_at
                                > now() - interval '{ONLINE_MINUTES} minutes', false)
                            AND NOT EXISTS (SELECT FROM action_requests x
                                WHERE x.computer_id = c.id
                                    AND x.status IN ('dispatched', 'running')) AS ready
                    FROM action_requests r
                    JOIN organizations o ON o.id = r.org_id
                    JOIN computers c ON c.id = r.computer_id
                    LEFT JOIN action_policies p
                        ON p.org_id = r.org_id AND p.action_key = r.action_key
                    LEFT JOIN action_approvals a ON a.action_request_id = r.id
                    WHERE r.id = :id
                    """  # noqa: S608 - fixed text
                ),
                {"id": request["id"]},
            )
        )
        .mappings()
        .one()
    )


async def _refusal(conn: AsyncConnection, request: RowMapping, state: RowMapping) -> str | None:
    """Why this must never run, or None. Things that can pass by waiting are not here."""
    if state["computer_status"] != "active":
        return "computer_retired"
    if not state["maintenance_enabled"]:
        return "maintenance_off"
    if not state["policy_enabled"]:
        return "action_off"
    action = CATALOG.get(request["action_key"])
    if not _matches(action, request):
        return "action_changed"
    if state["decision"] != "approved" or state["approved_hash"] != request["request_hash"]:
        return "approval_invalid"
    if not await _approver_still_allowed(conn, request, state):
        return "approver_lost_access"
    if (
        request["risk"] == "high"
        and state["require_distinct_approver"]
        and state["decided_by"] == request["requested_by"]
    ):
        return "distinct_approver_required"
    # Unknown only while the executor is silent, and then `ready` is false.
    if state["ready"] and state["installed_version"] != str(request["action_version"]):
        return "action_not_supported"
    return None


def _matches(action: Action | None, request: RowMapping) -> bool:
    """The stored request is one the current catalog describes, and nobody edited it."""
    if action is None or (action.version, action.risk) != (
        request["action_version"],
        request["risk"],
    ):
        return False
    try:
        params: dict[str, Any] = validate_params(action, request["params"])
    except ValidationError:
        return False
    computed = request_hash(action.key, action.version, str(request["computer_id"]), params)
    return computed == str(request["request_hash"])


async def _approver_still_allowed(
    conn: AsyncConnection, request: RowMapping, state: RowMapping
) -> bool:
    if not await conn.scalar(text("SELECT user_is_active(:u)"), {"u": state["decided_by"]}):
        return False
    roles = await conn.scalars(
        text(
            "SELECT role FROM role_assignments WHERE org_id = :org AND user_id = :u "
            "AND (lab_id IS NULL OR lab_id = :lab)"
        ),
        {"org": request["org_id"], "u": state["decided_by"], "lab": state["lab_id"]},
    )
    return may_approve(highest(*(Role(role) for role in roles)), request["risk"])
