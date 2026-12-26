"""PostgreSQL-backed job queue (docs/ARCHITECTURE.md, decision D2).

Delivery is at least once: a job whose lease expires is claimed again, so
handlers must be idempotent.
"""

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection


@dataclass(frozen=True)
class Job:
    id: UUID
    queue: str
    kind: str
    org_id: UUID | None
    payload: dict[str, Any]
    attempts: int
    max_attempts: int


async def enqueue(
    conn: AsyncConnection,
    *,
    kind: str,
    queue: str = "default",
    org_id: UUID | None = None,
    payload: Mapping[str, Any] | None = None,
    dedupe_key: str | None = None,
    max_attempts: int = 5,
) -> UUID | None:
    """Add a job in the caller's transaction.

    Returns None if an unfinished job with the same dedupe key exists.
    """
    result = await conn.execute(
        text(
            """
            INSERT INTO jobs (queue, kind, org_id, payload, dedupe_key, max_attempts)
            VALUES (:queue, :kind, :org_id, CAST(:payload AS jsonb), :dedupe_key, :max_attempts)
            ON CONFLICT (dedupe_key) WHERE status IN ('queued', 'running') DO NOTHING
            RETURNING id
            """
        ),
        {
            "queue": queue,
            "kind": kind,
            "org_id": org_id,
            "payload": json.dumps(dict(payload or {})),
            "dedupe_key": dedupe_key,
            "max_attempts": max_attempts,
        },
    )
    return result.scalar_one_or_none()


async def claim(
    conn: AsyncConnection, *, queues: Sequence[str], worker_id: str, lease_seconds: int = 60
) -> Job | None:
    """Lease the next due job. Concurrent workers never receive the same lease."""
    await conn.execute(
        text(
            """
            UPDATE jobs SET status = 'failed', last_error = 'lease_expired',
                locked_by = NULL, locked_until = NULL, updated_at = now()
            WHERE queue = ANY(:queues) AND status = 'running'
              AND locked_until < now() AND attempts >= max_attempts
            """
        ),
        {"queues": list(queues)},
    )
    row = (
        await conn.execute(
            text(
                """
                UPDATE jobs SET status = 'running', attempts = attempts + 1,
                    locked_by = :worker_id,
                    locked_until = now() + make_interval(secs => :lease_seconds),
                    updated_at = now()
                WHERE id = (
                    SELECT id FROM jobs
                    WHERE queue = ANY(:queues) AND run_after <= now()
                      AND attempts < max_attempts
                      AND (status = 'queued' OR (status = 'running' AND locked_until < now()))
                    ORDER BY run_after, id
                    LIMIT 1
                    FOR UPDATE SKIP LOCKED
                )
                RETURNING id, queue, kind, org_id, payload, attempts, max_attempts
                """
            ),
            {"queues": list(queues), "worker_id": worker_id, "lease_seconds": lease_seconds},
        )
    ).one_or_none()
    return Job(**row._mapping) if row else None


async def complete(conn: AsyncConnection, job: Job, *, worker_id: str) -> bool:
    """Mark a job done. Returns False if this worker no longer holds the lease."""
    result = await conn.execute(
        text(
            """
            UPDATE jobs SET status = 'succeeded', locked_by = NULL, locked_until = NULL,
                last_error = NULL, updated_at = now()
            WHERE id = :id AND status = 'running'
              AND locked_by = :worker_id AND attempts = :attempts
            RETURNING id
            """
        ),
        {"id": job.id, "worker_id": worker_id, "attempts": job.attempts},
    )
    return result.scalar_one_or_none() is not None


async def fail(conn: AsyncConnection, job: Job, *, worker_id: str, error: str) -> bool:
    """Schedule a retry with exponential backoff, or fail after the last attempt.

    `error` must be a short code, never an exception message that may hold data.
    """
    result = await conn.execute(
        text(
            """
            UPDATE jobs SET
                status = CASE WHEN attempts >= max_attempts THEN 'failed' ELSE 'queued' END,
                run_after = now() + make_interval(secs => LEAST(3600, 5 * 2 ^ (attempts - 1))),
                last_error = :error, locked_by = NULL, locked_until = NULL, updated_at = now()
            WHERE id = :id AND status = 'running'
              AND locked_by = :worker_id AND attempts = :attempts
            RETURNING id
            """
        ),
        {"id": job.id, "worker_id": worker_id, "attempts": job.attempts, "error": error},
    )
    return result.scalar_one_or_none() is not None
