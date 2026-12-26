"""The organization's monitoring switches."""

from typing import Annotated

from autopilot_process_catalog import CATALOG
from fastapi import APIRouter, Depends
from sqlalchemy import text

from autopilot_server import alerts
from autopilot_server.api.deps import OrgAccess, RequireOrg
from autopilot_server.api.schemas import (
    CatalogEntry,
    MonitoringRequest,
    MonitoringState,
    ProcessMonitoring,
    ProcessMonitoringRequest,
)
from autopilot_server.authz import Permission
from autopilot_server.diagnoses import stop_diagnoses
from autopilot_server.monitoring import lock_settings

router = APIRouter(prefix="/api/v1/orgs/{org_id}", tags=["monitoring"])
Manager = Annotated[OrgAccess, Depends(RequireOrg(Permission.ORG_MANAGE), scope="function")]


@router.put("/monitoring")
async def set_monitoring(body: MonitoringRequest, access: Manager) -> MonitoringState:
    """Turn all monitoring on or off. Data from a pause is never stored."""
    await lock_settings(access.conn, access.org_id)
    changed = await access.conn.scalar(
        text(
            "UPDATE organizations SET monitoring_enabled = :on "
            "WHERE id = :org AND monitoring_enabled <> :on RETURNING id"
        ),
        {"on": body.enabled, "org": access.org_id},
    )
    if changed:
        values = {"org": access.org_id, "user": access.session.user_id, "reason": body.reason}
        if body.enabled:
            await access.conn.execute(
                text(
                    "UPDATE monitoring_pauses SET ended_at = clock_timestamp(), ended_by = :user "
                    "WHERE org_id = :org AND ended_at IS NULL"
                ),
                values,
            )
        else:
            await access.conn.execute(
                text(
                    "INSERT INTO monitoring_pauses (org_id, started_by, reason) "
                    "VALUES (:org, :user, :reason)"
                ),
                values,
            )
            # Nobody is watching any more, so nothing can be called a current problem.
            await access.conn.execute(
                text("UPDATE health_findings SET resolved_at = now() WHERE resolved_at IS NULL")
            )
            await alerts.resolve(access.conn, "monitoring_off")
            await stop_diagnoses(access.conn, "monitoring_disabled")
        await access.record(
            "monitoring.enabled" if body.enabled else "monitoring.disabled",
            "organization",
            access.org_id,
            reason=body.reason,
        )
    return MonitoringState(enabled=body.enabled)


async def _read(access: OrgAccess) -> ProcessMonitoring:
    enabled = await access.conn.scalar(
        text("SELECT process_monitoring_enabled FROM organizations WHERE id = :org"),
        {"org": access.org_id},
    )
    keys = await access.conn.scalars(
        text("SELECT process_key FROM process_monitoring_selections ORDER BY process_key")
    )
    return ProcessMonitoring(
        enabled=bool(enabled),
        process_keys=[key for key in keys if key in CATALOG],
        catalog=[
            CatalogEntry(key=e.key, title=e.title, purpose=e.purpose, reports_usage=e.reports_usage)
            for e in CATALOG.values()
        ],
    )


@router.get("/process-monitoring")
async def get_process_monitoring(access: Manager) -> ProcessMonitoring:
    return await _read(access)


@router.put("/process-monitoring")
async def set_process_monitoring(
    body: ProcessMonitoringRequest, access: Manager
) -> ProcessMonitoring:
    """Choose which catalog entries to monitor. Process names cannot be entered."""
    await lock_settings(access.conn, access.org_id)
    before = await _read(access)
    keys = sorted(set(body.process_keys))
    active_before = set(before.process_keys) if before.enabled else set()
    if body.enabled and set(keys) - active_before:
        # Collecting more needs the password. Collecting less never does.
        access.session.require_recent_authentication()
    if (body.enabled, keys) == (before.enabled, before.process_keys):
        return before
    for statement in (
        "UPDATE organizations SET process_monitoring_enabled = :on WHERE id = :org",
        "DELETE FROM process_monitoring_selections WHERE org_id = :org",
        "INSERT INTO process_monitoring_selections (org_id, process_key, selected_by) "
        "SELECT :org, unnest(CAST(:keys AS text[])), :user",
        # What remains selected is reported again within minutes.
        "DELETE FROM computer_snapshots WHERE org_id = :org AND kind = 'system_processes'",
    ):
        await access.conn.execute(
            text(statement),
            {
                name: value
                for name, value in {
                    "on": body.enabled,
                    "org": access.org_id,
                    "keys": keys,
                    "user": access.session.user_id,
                }.items()
                if f":{name}" in statement
            },
        )
    await access.record(
        "process_monitoring.changed",
        "organization",
        access.org_id,
        reason=body.reason,
        before={"enabled": before.enabled, "process_keys": before.process_keys},
        after={"enabled": body.enabled, "process_keys": keys},
    )
    return await _read(access)
