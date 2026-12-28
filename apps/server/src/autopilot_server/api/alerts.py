"""Alerts and the rules that open them."""

from typing import Annotated, Any
from uuid import UUID

from autopilot_contracts.ai import AlertSeverity, AlertStatus
from autopilot_process_catalog import CATALOG
from fastapi import APIRouter, Depends, Query
from sqlalchemy import RowMapping, text

from autopilot_server.alerts import resolve
from autopilot_server.api.computers import visible
from autopilot_server.api.deps import Access, OrgAccess, RequireOrg, SettingsDep
from autopilot_server.api.errors import ApiError, not_found, permission_denied
from autopilot_server.api.paging import Cursor, Limit, cut
from autopilot_server.api.schemas import (
    Alert,
    AlertEmailSettings,
    AlertRule,
    AlertRuleFields,
    CreateAlertRuleRequest,
    Page,
    UpdateAlertEmailRequest,
    UpdateAlertRuleRequest,
)
from autopilot_server.authz import Permission, Role, allows
from autopilot_server.notifications import describe_person

router = APIRouter(prefix="/api/v1/orgs/{org_id}", tags=["alerts"])
# Routes narrow these to the caller's labs through visible(), _load() or _may_manage().
Reader = Annotated[
    OrgAccess, Depends(RequireOrg(Permission.ALERTS_READ, any_lab=True), scope="function")
]
Acknowledger = Annotated[
    OrgAccess, Depends(RequireOrg(Permission.ALERTS_ACKNOWLEDGE, any_lab=True), scope="function")
]
RuleManager = Annotated[
    OrgAccess, Depends(RequireOrg(Permission.ALERT_RULES_MANAGE, any_lab=True), scope="function")
]
MAX_RULES = 50

ALERTS = """
    SELECT a.id, a.computer_id, a.rule_id, a.status, a.severity, a.rule_snapshot, a.trigger_value,
        a.last_value, a.opened_at, a.acknowledged_at, a.resolved_at, a.resolution,
        COALESCE(c.display_name, c.hostname) AS computer_name, l.id AS lab_id,
        l.name AS lab_name, u.display_name AS acknowledged_by_name
    FROM alerts a
    LEFT JOIN computers c ON c.id = a.computer_id
    JOIN labs l ON l.id = COALESCE(c.lab_id, a.lab_id)
    LEFT JOIN users u ON u.id = a.acknowledged_by
    WHERE (:all_labs OR l.id = ANY(:lab_ids))
        AND (CAST(:only_computer AS uuid) IS NULL OR c.id = :only_computer)
"""


def service_title(key: str | None) -> str | None:
    entry = CATALOG.get(key) if key else None
    return entry.title if entry else key


def _view(row: RowMapping, access: Access) -> Alert:
    return Alert(
        **{k: v for k, v in row.items() if k != "rule_snapshot"},
        rule=AlertRuleFields(**row["rule_snapshot"]),
        service_title=service_title(row["rule_snapshot"]["service_key"]),
        can_acknowledge=row["status"] == "open"
        and allows(access.role_in(row["lab_id"]), Permission.ALERTS_ACKNOWLEDGE),
    )


async def _load(access: Access, alert_id: UUID) -> RowMapping:
    """Load an alert in the caller's labs. Others look nonexistent."""
    row = (
        (
            await access.conn.execute(
                text(f"{ALERTS} AND a.id = :id"), {**visible(access), "id": alert_id}
            )
        )
        .mappings()
        .one_or_none()
    )
    if row is None:
        raise not_found()
    return row


@router.get("/alerts")
async def list_alerts(
    access: Reader,
    limit: Limit = 50,
    cursor: Cursor = None,
    status: Annotated[list[AlertStatus] | None, Query()] = None,
    severity: AlertSeverity | None = None,
    lab_id: UUID | None = None,
    computer_id: UUID | None = None,
) -> Page[Alert]:
    """Newest first."""
    rows = (
        await access.conn.execute(
            text(
                f"""
                {ALERTS}
                    AND (CAST(:status AS text[]) IS NULL OR a.status = ANY(:status))
                    AND (CAST(:severity AS text) IS NULL OR a.severity = :severity)
                    AND (CAST(:lab AS uuid) IS NULL OR l.id = :lab)
                    AND (CAST(:computer AS uuid) IS NULL OR a.computer_id = :computer)
                    AND (CAST(:cursor AS uuid) IS NULL OR a.id < :cursor)
                ORDER BY a.id DESC LIMIT :limit
                """
            ),
            {
                **visible(access),
                "status": status,
                "severity": severity,
                "lab": lab_id,
                "computer": computer_id,
                "cursor": cursor,
                "limit": limit + 1,
            },
        )
    ).all()
    page, next_cursor = cut(rows, limit, "id")
    return Page(items=[_view(r._mapping, access) for r in page], next_cursor=next_cursor)


@router.get("/alerts/{alert_id}")
async def get_alert(alert_id: UUID, access: Reader) -> Alert:
    return _view(await _load(access, alert_id), access)


@router.post("/alerts/{alert_id}/acknowledge")
async def acknowledge_alert(alert_id: UUID, access: Acknowledger) -> Alert:
    """Say that you are looking into it. Only recovery ends an alert."""
    row = await _load(access, alert_id)
    if not allows(access.role_in(row["lab_id"]), Permission.ALERTS_ACKNOWLEDGE):
        raise permission_denied()
    changed = await access.conn.scalar(
        text(
            "UPDATE alerts SET status = 'acknowledged', acknowledged_at = now(), "
            "acknowledged_by = :user WHERE id = :id AND status = 'open' RETURNING id"
        ),
        {"id": alert_id, "user": access.user_id},
    )
    if changed is None:
        raise ApiError(409, "invalid_state", "Someone already took this alert, or it ended.")
    await access.record(
        "alert.acknowledged",
        "alert",
        alert_id,
        computer_id=row["computer_id"],
        lab_id=row["lab_id"],
    )
    return _view(await _load(access, alert_id), access)


# --- Email ---


def _own_settings(access: OrgAccess) -> None:
    if access.actor.type == "support":
        # Support staff look at a college for a while. Its alerts are not sent to them.
        raise permission_denied()


async def _email_settings(access: OrgAccess, available: bool) -> AlertEmailSettings:
    conn = access.conn
    row = (
        (
            await conn.execute(
                text("SELECT * FROM notification_settings WHERE user_id = :user"),
                {"user": access.user_id},
            )
        )
        .mappings()
        .one_or_none()
    )
    zones: dict[UUID, str] = {
        lab.id: lab.timezone
        for lab in await conn.execute(
            text("SELECT id, timezone FROM labs WHERE archived_at IS NULL ORDER BY id")
        )
    }
    roles: list[tuple[Role, UUID | None]] = [(role, lab) for lab, role in access.lab_roles.items()]
    if access.org_role is not None:
        roles.append((access.org_role, None))
    person = describe_person(access.user_id, roles, dict(row or {}), zones)
    chosen = row["lab_ids"] if row else None
    return AlertEmailSettings(
        can_receive=available and access.session.email_verified,
        critical=person.critical,
        summary=person.summary,
        lab_ids=None if chosen is None else sorted(person.labs or ()),
        quiet_from=f"{person.quiet_from:%H:%M}" if person.quiet_from else None,
        quiet_to=f"{person.quiet_to:%H:%M}" if person.quiet_to else None,
        timezone=person.timezone,
    )


@router.get("/alert-email")
async def get_alert_email(access: Reader, settings: SettingsDep) -> AlertEmailSettings:
    """The caller's own choice. Nobody can see or change another person's."""
    _own_settings(access)
    return await _email_settings(access, bool(settings.mail_from))


@router.put("/alert-email")
async def update_alert_email(
    body: UpdateAlertEmailRequest, access: Reader, settings: SettingsDep
) -> AlertEmailSettings:
    _own_settings(access)
    if body.lab_ids is not None:
        known = await access.conn.scalar(
            text(
                "SELECT count(*) FROM labs WHERE id = ANY(:labs) AND archived_at IS NULL "
                "AND (:all_labs OR id = ANY(:lab_ids))"
            ),
            {"labs": body.lab_ids, **_scope(access)},
        )
        if known != len(set(body.lab_ids)):
            raise not_found()
    await access.conn.execute(
        text(
            """
            INSERT INTO notification_settings (org_id, user_id, critical, summary, lab_ids,
                quiet_from, quiet_to, timezone)
            VALUES (:org, :user, :critical, :summary, :lab_ids, CAST(CAST(:quiet_from AS text)
                AS time), CAST(CAST(:quiet_to AS text) AS time), :timezone)
            ON CONFLICT (org_id, user_id) DO UPDATE SET critical = excluded.critical,
                summary = excluded.summary, lab_ids = excluded.lab_ids,
                quiet_from = excluded.quiet_from, quiet_to = excluded.quiet_to,
                timezone = excluded.timezone
            """
        ),
        {**body.model_dump(), "org": access.org_id, "user": access.user_id},
    )
    return await _email_settings(access, bool(settings.mail_from))


# --- Rules ---

RULES = """
    SELECT r.*, l.name AS lab_name, (SELECT count(*) FROM alerts a LEFT JOIN computers c
        ON c.id = a.computer_id WHERE a.rule_id = r.id AND a.status <> 'resolved'
        AND (:all_labs OR COALESCE(c.lab_id, a.lab_id) = ANY(:lab_ids))) AS active_alerts
    FROM alert_rules r LEFT JOIN labs l ON l.id = r.lab_id
    WHERE r.archived_at IS NULL AND (:all_labs OR r.lab_id IS NULL OR r.lab_id = ANY(:lab_ids))
"""
CHANGEABLE = (
    "name",
    "threshold",
    "recovery_threshold",
    "duration_minutes",
    "severity",
    "enabled",
)


def _may_manage(access: Access, lab_id: UUID | None) -> bool:
    """A lab's rules need its administrator. Rules for every lab need the organization's."""
    role = access.org_role if lab_id is None else access.role_in(lab_id)
    if lab_id is None and not allows(role, Permission.ORG_MANAGE):
        return False
    return allows(role, Permission.ALERT_RULES_MANAGE)


def _rule(row: RowMapping, access: Access) -> AlertRule:
    return AlertRule(
        **row,
        service_title=service_title(row["service_key"]),
        can_manage=_may_manage(access, row["lab_id"]),
    )


def _scope(access: Access) -> dict[str, Any]:
    return {"all_labs": access.org_role is not None, "lab_ids": list(access.lab_roles)}


async def _load_rule(access: Access, rule_id: UUID, *, manage: bool = False) -> RowMapping:
    row = (
        (
            await access.conn.execute(
                text(f"{RULES} AND r.id = :id" + (" FOR UPDATE OF r" if manage else "")),
                {**_scope(access), "id": rule_id},
            )
        )
        .mappings()
        .one_or_none()
    )
    if row is None:
        raise not_found()
    if manage and not _may_manage(access, row["lab_id"]):
        raise permission_denied()
    return row


@router.get("/alert-rules")
async def list_alert_rules(access: Reader) -> list[AlertRule]:
    """Rules for every lab, and those of the caller's own labs."""
    rows = await access.conn.execute(
        text(f"{RULES} ORDER BY r.lab_id IS NOT NULL, r.id LIMIT 200"), _scope(access)
    )
    return [_rule(row, access) for row in rows.mappings()]


@router.post("/alert-rules", status_code=201)
async def create_alert_rule(body: CreateAlertRuleRequest, access: RuleManager) -> AlertRule:
    if body.lab_id is None:
        if not _may_manage(access, None):
            raise permission_denied()
    else:
        await access.lab(body.lab_id, Permission.ALERT_RULES_MANAGE)
    # One at a time, so parallel requests cannot pass the limit.
    await access.conn.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended('rules:' || CAST(:o AS text), 0))"),
        {"o": str(access.org_id)},
    )
    count = await access.conn.scalar(
        text("SELECT count(*) FROM alert_rules WHERE archived_at IS NULL")
    )
    if count is not None and count >= MAX_RULES:
        raise ApiError(409, "limit_reached", f"An organization can have {MAX_RULES} alert rules.")
    values = body.model_dump()
    rule_id: UUID = (
        await access.conn.execute(
            text(
                """
                INSERT INTO alert_rules (org_id, lab_id, name, metric, threshold,
                    recovery_threshold, service_key, duration_minutes, severity)
                VALUES (:org, :lab_id, :name, :metric, :threshold, :recovery_threshold,
                    :service_key, :duration_minutes, :severity)
                RETURNING id
                """
            ),
            {**values, "org": access.org_id},
        )
    ).scalar_one()
    await access.record("alert_rule.created", "alert_rule", rule_id, **values)
    return _rule(await _load_rule(access, rule_id), access)


@router.patch("/alert-rules/{rule_id}")
async def update_alert_rule(
    rule_id: UUID, body: UpdateAlertRuleRequest, access: RuleManager
) -> AlertRule:
    current = await _load_rule(access, rule_id, manage=True)
    given = body.model_dump(exclude_none=True)
    changes = {name: value for name, value in given.items() if current[name] != value}
    if not changes:
        return _rule(current, access)
    merged = {name: changes.get(name, current[name]) for name in CHANGEABLE}
    if current["threshold"] is None:
        if changes.keys() & {"threshold", "recovery_threshold"}:
            raise ApiError(422, "validation_failed", "This rule has no threshold.")
    elif merged["recovery_threshold"] >= merged["threshold"]:
        raise ApiError(
            422, "validation_failed", "The recovery threshold must be lower than the threshold."
        )
    await access.conn.execute(
        text(
            """
            UPDATE alert_rules SET name = :name, threshold = :threshold,
                recovery_threshold = :recovery_threshold, duration_minutes = :duration_minutes,
                severity = :severity, enabled = :enabled, updated_at = now()
            WHERE id = :id
            """
        ),
        {**merged, "id": rule_id},
    )
    if changes.keys() - {"name"}:
        # The next check opens them again if the new rule still applies.
        await resolve(access.conn, "rule_changed", rule_id=rule_id)
    await access.record(
        "alert_rule.updated",
        "alert_rule",
        rule_id,
        before={name: current[name] for name in changes},
        after=changes,
    )
    return _rule(await _load_rule(access, rule_id), access)


@router.delete("/alert-rules/{rule_id}", status_code=204)
async def delete_alert_rule(rule_id: UUID, access: RuleManager) -> None:
    """Stop using a rule. Its old alerts stay in the history."""
    rule = await _load_rule(access, rule_id, manage=True)
    await access.conn.execute(
        text("UPDATE alert_rules SET archived_at = now(), updated_at = now() WHERE id = :id"),
        {"id": rule_id},
    )
    await resolve(access.conn, "rule_changed", rule_id=rule_id)
    await access.record("alert_rule.deleted", "alert_rule", rule_id, name=rule["name"])
