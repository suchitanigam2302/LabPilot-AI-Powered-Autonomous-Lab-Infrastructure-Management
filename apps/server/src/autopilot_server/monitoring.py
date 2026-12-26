"""Organization-wide monitoring settings, shared by the API and the worker."""

from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection


@dataclass(frozen=True)
class MonitoringSettings:
    monitoring_enabled: bool
    # Empty when process monitoring is off.
    process_keys: frozenset[str]


_LOCK = "hashtextextended('monitoring:' || CAST(:org AS text), 0)"


async def hold_settings(conn: AsyncConnection, org_id: UUID) -> MonitoringSettings | None:
    """Read the switches and keep them from changing until this transaction ends.

    Without the lock, data being stored while an administrator turns monitoring
    off could be saved after the switch.
    """
    await conn.execute(text(f"SELECT pg_advisory_xact_lock_shared({_LOCK})"), {"org": str(org_id)})
    row = (
        await conn.execute(
            text(
                """
                SELECT monitoring_enabled, CASE WHEN process_monitoring_enabled THEN
                    ARRAY(SELECT process_key FROM process_monitoring_selections
                        WHERE org_id = o.id) ELSE '{}' END AS keys
                FROM organizations o WHERE id = :org AND status = 'active'
                """
            ),
            {"org": org_id},
        )
    ).one_or_none()
    return MonitoringSettings(row.monitoring_enabled, frozenset(row.keys)) if row else None


async def lock_settings(conn: AsyncConnection, org_id: UUID) -> None:
    """Wait for data being stored now, then block more until this transaction ends."""
    await conn.execute(text(f"SELECT pg_advisory_xact_lock({_LOCK})"), {"org": str(org_id)})
