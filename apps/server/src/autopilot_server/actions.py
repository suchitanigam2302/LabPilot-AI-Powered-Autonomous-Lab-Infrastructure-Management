"""Rules for maintenance requests, shared by the web API and the AI API.

This module can create, cancel and settle requests. It cannot send anything to
a computer: only the dispatcher can sign a command.
"""

import json
from collections.abc import Mapping
from typing import Any, Literal
from uuid import UUID

from autopilot_action_catalog import (
    CATALOG,
    REFUSAL_CODES,
    RESULT_CODES,
    Action,
    request_hash,
    validate_params,
)
from autopilot_contracts import Command, CommandEvent
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from autopilot_server import audit

REQUEST_HOURS = 24
APPROVAL_HOURS = 4
OPEN = ("pending_approval", "approved", "dispatched", "running")


class ActionError(Exception):
    """A request that cannot be made now. The API turns this into an error reply."""

    def __init__(self, status: int, code: str, detail: str) -> None:
        super().__init__(code)
        self.status = status
        self.code = code
        self.detail = detail


async def check_possible(
    conn: AsyncConnection, org_id: UUID, computer_id: UUID, action: Action
) -> None:
    """Refuse early what the dispatcher would refuse later. It checks again itself.

    Also holds the maintenance switch, so nothing is created just after it is
    turned off. Call this before locking a request, in the same order as the switch.
    """
    row = (
        await conn.execute(
            text(
                """
                SELECT o.monitoring_enabled, o.maintenance_enabled, c.os_family,
                    c.executor_version IS NOT NULL AS installed,
                    c.executor_actions ->> :key AS version,
                    COALESCE(p.enabled, false) AS policy
                FROM organizations o JOIN computers c ON c.org_id = o.id
                LEFT JOIN action_policies p ON p.org_id = o.id AND p.action_key = :key
                WHERE o.id = :org AND c.id = :computer AND c.status = 'active' FOR SHARE OF o
                """
            ),
            {"org": org_id, "computer": computer_id, "key": action.key},
        )
    ).one()
    if not row.monitoring_enabled:
        raise ActionError(403, "monitoring_disabled", "Monitoring is off for this organization.")
    if not row.maintenance_enabled or not row.policy:
        raise ActionError(
            403, "maintenance_disabled", "Your organization has not turned this action on."
        )
    if not row.installed:
        raise ActionError(
            409, "executor_not_installed", "This computer has monitoring only, not maintenance."
        )
    if row.os_family not in action.platforms or row.version != str(action.version):
        raise ActionError(409, "action_not_supported", "This computer does not accept this action.")


async def create_request(
    conn: AsyncConnection,
    actor: audit.Actor,
    org_id: UUID,
    computer_id: UUID,
    *,
    key: str,
    raw_params: object,
    reason: str,
    user_id: UUID,
    mcp_session_id: UUID | None = None,
) -> tuple[UUID, bool]:
    """Create a request that waits for approval. Returns its ID and whether it is new."""
    action = CATALOG.get(key)
    if action is None:
        raise ActionError(422, "invalid_params", "This action does not exist.")
    try:
        params = validate_params(action, raw_params)
    except ValidationError:
        raise ActionError(422, "invalid_params", "A value is outside the allowed limits.") from None
    await check_possible(conn, org_id, computer_id, action)
    values = {
        "org": org_id,
        "computer": computer_id,
        "key": action.key,
        "version": action.version,
        "params": json.dumps(params),
        "hash": request_hash(action.key, action.version, str(computer_id), params),
        "risk": action.risk,
        "type": "ai" if mcp_session_id else "user",
        "user": user_id,
        "session": mcp_session_id,
        "reason": reason,
        "hours": REQUEST_HOURS,
    }
    created: UUID | None = await conn.scalar(
        text(
            """
            INSERT INTO action_requests (org_id, computer_id, action_key, action_version, params,
                request_hash, risk, requester_type, requested_by, mcp_session_id, reason,
                expires_at)
            VALUES (:org, :computer, :key, :version, CAST(:params AS jsonb), :hash, :risk, :type,
                :user, :session, :reason, now() + make_interval(hours => :hours))
            ON CONFLICT (computer_id, request_hash)
                WHERE status IN ('pending_approval', 'approved', 'dispatched', 'running') DO NOTHING
            RETURNING id
            """
        ),
        values,
    )
    if created is None:
        existing: UUID | None = await conn.scalar(
            text(
                "SELECT id FROM action_requests WHERE computer_id = :computer "
                "AND request_hash = :hash AND status = ANY(:open)"
            ),
            {"computer": computer_id, "hash": values["hash"], "open": list(OPEN)},
        )
        if existing is None:
            raise ActionError(409, "invalid_state", "An identical request just ended. Try again.")
        return existing, False
    await audit.record(
        conn,
        actor,
        "action.requested",
        target_type="computer",
        target_id=computer_id,
        data={
            "action": action.key,
            "version": action.version,
            "params": params,
            "risk": action.risk,
            "reason": reason,
            "request_hash": values["hash"],
            "mcp_session_id": mcp_session_id,
        },
        action_request_id=created,
    )
    return created, True


async def set_status(
    conn: AsyncConnection,
    request_id: UUID,
    status: str,
    result: Mapping[str, Any] | None = None,
) -> None:
    await conn.execute(
        text(
            "UPDATE action_requests SET status = :status, updated_at = now(), "
            "result = COALESCE(CAST(:result AS jsonb), result) WHERE id = :id"
        ),
        {
            "id": request_id,
            "status": status,
            "result": json.dumps(dict(result)) if result is not None else None,
        },
    )


async def cancel_open(
    conn: AsyncConnection,
    actor: audit.Actor,
    code: Literal[
        "cancelled", "maintenance_off", "action_off", "computer_retired", "computer_reinstalled"
    ],
    *,
    request_id: UUID | None = None,
    computer_id: UUID | None = None,
    action_key: str | None = None,
) -> int:
    """Cancel requests that no computer has received yet. Returns how many."""
    rows = await conn.execute(
        text(
            """
            SELECT id, status FROM action_requests
            WHERE status IN ('pending_approval', 'approved', 'dispatched')
                AND (CAST(:request AS uuid) IS NULL OR id = :request)
                AND (CAST(:computer AS uuid) IS NULL OR computer_id = :computer)
                AND (CAST(:key AS text) IS NULL OR action_key = :key)
            ORDER BY id FOR UPDATE
            """
        ),
        {"request": request_id, "computer": computer_id, "key": action_key},
    )
    cancelled = 0
    for row in rows.all():
        if row.status == "dispatched":
            stopped = await conn.scalar(
                text(
                    "UPDATE action_commands SET outcome = 'cancelled', finished_at = now() "
                    "WHERE action_request_id = :id AND delivered_at IS NULL AND outcome IS NULL "
                    "RETURNING id"
                ),
                {"id": row.id},
            )
            if stopped is None:
                continue  # Already on the computer, so its result still counts.
        await set_status(conn, row.id, "cancelled", {"code": code})
        await audit.record(
            conn, actor, "action.cancelled", data={"code": code}, action_request_id=row.id
        )
        cancelled += 1
    return cancelled


async def deliver_command(
    conn: AsyncConnection, actor: audit.Actor, computer_id: UUID
) -> Command | None:
    """The command waiting for a computer. Offered again until it is accepted or expires."""
    row = (
        await conn.execute(
            text(
                """
                UPDATE action_commands SET delivered_at = COALESCE(delivered_at, now())
                WHERE computer_id = :computer AND accepted_at IS NULL AND outcome IS NULL
                    AND expires_at > now()
                    AND EXISTS (SELECT FROM organizations o
                        WHERE o.id = org_id AND o.maintenance_enabled)
                RETURNING id, envelope, action_request_id, delivered_at = now() AS first
                """
            ),
            {"computer": computer_id},
        )
    ).first()
    if row is None:
        return None
    if row.first:
        await audit.record(
            conn,
            actor,
            "action.delivered",
            data={"command_id": row.id},
            action_request_id=row.action_request_id,
        )
    return Command(command_id=row.id, envelope=row.envelope)


def _clean_result(action_key: str, event: CommandEvent) -> dict[str, Any]:
    """Keep only what the catalog allows. A computer cannot add text of its own."""
    action = CATALOG.get(action_key)
    allowed = action.result_metrics if action else frozenset()
    code = event.result.code if event.result.code in RESULT_CODES else "other"
    if event.status == "rejected" and code not in REFUSAL_CODES:
        code = "other"
    return {
        "code": code,
        "metrics": {k: v for k, v in event.result.metrics.items() if k in allowed},
    }


async def apply_event(
    conn: AsyncConnection,
    actor: audit.Actor,
    computer_id: UUID,
    command_id: UUID,
    event: CommandEvent,
) -> bool:
    """Record what a computer says about a command. Returns False if the command is not its own.

    Events may repeat or arrive in the wrong order, so one that no longer fits
    changes nothing.
    """
    request_id = await conn.scalar(
        text(
            "SELECT action_request_id FROM action_commands "
            "WHERE id = :id AND computer_id = :computer AND delivered_at IS NOT NULL"
        ),
        {"id": command_id, "computer": computer_id},
    )
    if request_id is None:
        return False
    # The request is always locked before its command.
    request = (
        await conn.execute(
            text("SELECT status, action_key FROM action_requests WHERE id = :id FOR UPDATE"),
            {"id": request_id},
        )
    ).one()
    latest = await conn.scalar(
        text(
            "SELECT id FROM action_commands WHERE action_request_id = :id "
            "ORDER BY attempt DESC LIMIT 1 FOR UPDATE"
        ),
        {"id": request_id},
    )
    if latest != command_id:
        return True
    result = _clean_result(request.action_key, event)
    steps: list[str] = []
    if event.status == "accepted":
        steps = ["running"] if request.status == "dispatched" else []
    elif event.status == "rejected":
        steps = ["failed"] if request.status == "dispatched" else []
    elif event.status == "unknown":
        steps = ["unknown"] if request.status in ("dispatched", "running") else []
    elif request.status in ("dispatched", "running", "unknown"):
        steps = ["running"] if request.status == "dispatched" else []
        steps.append(event.status)
    if not steps:
        return True
    final = event.status != "accepted"
    for step in steps:
        await set_status(conn, request_id, step, result if step == steps[-1] and final else None)
    await conn.execute(
        text(
            """
            UPDATE action_commands SET
                accepted_at = CASE WHEN :accepted THEN COALESCE(accepted_at, now())
                    ELSE accepted_at END,
                finished_at = CASE WHEN :final THEN now() END,
                outcome = CASE WHEN :final THEN :outcome END
            WHERE id = :id
            """
        ),
        {
            "id": command_id,
            "accepted": event.status != "rejected",
            "final": final,
            "outcome": event.status,
        },
    )
    await audit.record(
        conn,
        actor,
        f"action.{event.status}",
        data={
            "command_id": command_id,
            "reported_at": event.occurred_at,
            **(result if final else {}),
        },
        action_request_id=request_id,
    )
    return True
