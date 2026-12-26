"""Tamper-evident audit log. Events commit together with the change they describe."""

import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection


@dataclass(frozen=True)
class Actor:
    type: Literal["user", "support", "ai", "agent", "system"]
    id: UUID | None = None
    role: str | None = None
    request_id: str | None = None
    ip: str | None = None


async def record(
    conn: AsyncConnection,
    actor: Actor,
    event_type: str,
    *,
    target_type: str | None = None,
    target_id: UUID | None = None,
    data: Mapping[str, Any] | None = None,
    action_request_id: UUID | None = None,
) -> None:
    """Append an event to the current organization's log. Never include secrets."""
    await conn.execute(
        text(
            """
            SELECT append_audit_event(:actor_type, :actor_id, :actor_role, :event_type,
                :target_type, :target_id, CAST(:data AS jsonb), :request_id, :ip, :action)
            """
        ),
        {
            "actor_type": actor.type,
            "actor_id": actor.id,
            "actor_role": actor.role,
            "event_type": event_type,
            "target_type": target_type,
            "target_id": target_id,
            "data": json.dumps(dict(data or {}), default=str),
            "request_id": actor.request_id,
            "ip": actor.ip,
            "action": action_request_id,
        },
    )
