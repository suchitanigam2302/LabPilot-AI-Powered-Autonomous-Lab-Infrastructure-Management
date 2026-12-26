"""Maintenance: the organization's switches, action requests and approvals.

Nothing here sends anything to a computer. An approved request waits for the
dispatcher, a separate process that checks everything again and signs.
"""

from typing import Annotated, Any, Literal
from uuid import UUID

from autopilot_action_catalog import CATALOG, Action, request_hash
from autopilot_contracts.ai import RequestStatus
from fastapi import APIRouter, Depends, Query
from sqlalchemy import RowMapping, text

from autopilot_server import actions
from autopilot_server.api.computers import load_computer, visible
from autopilot_server.api.deps import Access, OrgAccess, RequireOrg
from autopilot_server.api.errors import ApiError, not_found, permission_denied
from autopilot_server.api.paging import Cursor, Limit, cut
from autopilot_server.api.schemas import (
    ActionDecision,
    ActionEvent,
    ActionPolicy,
    ActionPolicyRequest,
    ActionRequest,
    ActionRequestDetail,
    ApproveActionRequest,
    AvailableAction,
    ComputerActions,
    CreateActionRequest,
    MaintenanceRequest,
    MaintenanceSettings,
    Page,
    RejectActionRequest,
)
from autopilot_server.authz import APPROVER, Permission, allows, may_approve

router = APIRouter(prefix="/api/v1/orgs/{org_id}", tags=["maintenance"])
Manager = Annotated[OrgAccess, Depends(RequireOrg(Permission.ORG_MANAGE), scope="function")]
# Routes narrow these to the caller's labs through visible(), load_computer() or _load().
Reader = Annotated[
    OrgAccess, Depends(RequireOrg(Permission.ACTIONS_READ, any_lab=True), scope="function")
]
Requester = Annotated[
    OrgAccess, Depends(RequireOrg(Permission.ACTIONS_REQUEST, any_lab=True), scope="function")
]


# --- Switches ---


async def _settings(access: Access) -> MaintenanceSettings:
    row = (
        await access.conn.execute(
            text(
                "SELECT maintenance_enabled, require_distinct_approver, "
                "ARRAY(SELECT action_key FROM action_policies WHERE enabled) AS on_ "
                "FROM organizations WHERE id = :org"
            ),
            {"org": access.org_id},
        )
    ).one()
    return MaintenanceSettings(
        enabled=row.maintenance_enabled,
        require_distinct_approver=row.require_distinct_approver,
        policies=[
            ActionPolicy(
                action_key=a.key,
                title=a.title,
                effect=a.effect,
                risk=a.risk,
                approver=APPROVER[a.risk],
                enabled=a.key in row.on_,
            )
            for a in CATALOG.values()
        ],
    )


async def _lock_organization(access: Access) -> None:
    await access.conn.execute(
        text("SELECT 1 FROM organizations WHERE id = :org FOR UPDATE"), {"org": access.org_id}
    )


@router.get("/maintenance")
async def get_maintenance(access: Manager) -> MaintenanceSettings:
    return await _settings(access)


@router.put("/maintenance")
async def set_maintenance(body: MaintenanceRequest, access: Manager) -> MaintenanceSettings:
    """Turn maintenance on or off. Off also cancels everything not yet on a computer."""
    await _lock_organization(access)
    before = await _settings(access)
    distinct = body.require_distinct_approver
    if distinct is None:
        distinct = before.require_distinct_approver
    if (body.enabled and not before.enabled) or (before.require_distinct_approver and not distinct):
        # Allowing more needs the password. Allowing less never does.
        access.session.require_recent_authentication()
    if (body.enabled, distinct) == (before.enabled, before.require_distinct_approver):
        return before
    await access.conn.execute(
        text(
            "UPDATE organizations SET maintenance_enabled = :on, "
            "require_distinct_approver = :distinct, updated_at = now() WHERE id = :org"
        ),
        {"on": body.enabled, "distinct": distinct, "org": access.org_id},
    )
    cancelled = 0
    if not body.enabled:
        cancelled = await actions.cancel_open(access.conn, access.actor, "maintenance_off")
    await access.record(
        "maintenance.changed",
        "organization",
        access.org_id,
        reason=body.reason,
        before={
            "enabled": before.enabled,
            "require_distinct_approver": before.require_distinct_approver,
        },
        after={"enabled": body.enabled, "require_distinct_approver": distinct},
        cancelled=cancelled,
    )
    return await _settings(access)


@router.put("/action-policies/{action_key}")
async def set_action_policy(
    action_key: str, body: ActionPolicyRequest, access: Manager
) -> MaintenanceSettings:
    """Allow or forbid one action. Every action starts forbidden."""
    if action_key not in CATALOG:
        raise not_found()
    await _lock_organization(access)
    before = await _settings(access)
    if body.enabled == any(p.enabled for p in before.policies if p.action_key == action_key):
        return before
    if body.enabled:
        access.session.require_recent_authentication()
    await access.conn.execute(
        text(
            """
            INSERT INTO action_policies (org_id, action_key, enabled, updated_by)
            VALUES (:org, :key, :on, :user)
            ON CONFLICT (org_id, action_key) DO UPDATE
                SET enabled = :on, updated_by = :user, updated_at = now()
            """
        ),
        {"org": access.org_id, "key": action_key, "on": body.enabled, "user": access.user_id},
    )
    cancelled = 0
    if not body.enabled:
        cancelled = await actions.cancel_open(
            access.conn, access.actor, "action_off", action_key=action_key
        )
    await access.record(
        "action_policy.changed",
        "organization",
        access.org_id,
        action=action_key,
        enabled=body.enabled,
        reason=body.reason,
        cancelled=cancelled,
    )
    return await _settings(access)


# --- Requests ---

REQUESTS = """
    SELECT r.*, c.lab_id, l.name AS lab_name, COALESCE(c.display_name, c.hostname) AS computer_name,
        u.display_name AS requested_by_name, o.require_distinct_approver
    FROM action_requests r
    JOIN organizations o ON o.id = r.org_id
    JOIN computers c ON c.id = r.computer_id
    JOIN labs l ON l.id = c.lab_id
    JOIN users u ON u.id = r.requested_by
    WHERE (:all_labs OR c.lab_id = ANY(:lab_ids))
        AND (CAST(:only_computer AS uuid) IS NULL OR c.id = :only_computer)
"""


def _raise(error: actions.ActionError) -> ApiError:
    return ApiError(error.status, error.code, error.detail)


def blocked_by(row: RowMapping, access: Access) -> Literal["role", "own_request"] | None:
    """Why this person may not approve, before looking at the request's state."""
    if not may_approve(access.role_in(row["lab_id"]), row["risk"]):
        return "role"
    if (
        row["risk"] == "high"
        and row["require_distinct_approver"]
        # The person behind an AI client counts as the requester.
        and row["requested_by"] == access.user_id
    ):
        return "own_request"
    return None


def request_view(row: RowMapping, access: Access) -> dict[str, Any]:
    pending = row["status"] == "pending_approval"
    blocked = blocked_by(row, access)
    role = access.role_in(row["lab_id"])
    action = CATALOG.get(row["action_key"])
    return {
        **row,
        "title": action.title if action else row["action_key"],
        "effect": action.effect if action else "This action no longer exists.",
        "can_approve": pending and blocked is None,
        "can_reject": pending and blocked != "role",
        "can_cancel": row["status"] in ("pending_approval", "approved", "dispatched")
        and _may_cancel(row, access),
        "approval_blocked_by": blocked
        if pending and allows(role, Permission.ACTIONS_REQUEST)
        else None,
        "needs_password": row["risk"] == "high",
    }


def _may_cancel(row: RowMapping, access: Access) -> bool:
    role = access.role_in(row["lab_id"])
    own = row["requested_by"] == access.user_id and allows(role, Permission.ACTIONS_REQUEST)
    return own or allows(role, Permission.COMPUTERS_MANAGE)


async def _load(access: Access, request_id: UUID, *, lock: bool = False) -> RowMapping:
    """Load a request in the caller's labs. Others look nonexistent."""
    row = (
        (
            await access.conn.execute(
                text(f"{REQUESTS} AND r.id = :id" + (" FOR UPDATE OF r" if lock else "")),
                {**visible(access), "id": request_id},
            )
        )
        .mappings()
        .one_or_none()
    )
    if row is None:
        raise not_found()
    return row


async def _detail(access: Access, request_id: UUID) -> ActionRequestDetail:
    row = await _load(access, request_id)
    decision = (
        (
            await access.conn.execute(
                text(
                    """
                    SELECT a.decision, u.display_name AS by_name, a.decider_role AS role,
                        a.self_approved, a.comment, a.created_at AS at
                    FROM action_approvals a JOIN users u ON u.id = a.decided_by
                    WHERE a.action_request_id = :id
                    """
                ),
                {"id": request_id},
            )
        )
        .mappings()
        .one_or_none()
    )
    events = await access.conn.execute(
        text(
            """
            SELECT e.seq, e.occurred_at, e.event_type, e.actor_type, u.display_name AS actor_name,
                e.data
            FROM action_logs e LEFT JOIN users u ON u.id = e.actor_id
            WHERE e.action_request_id = :id ORDER BY e.seq LIMIT 200
            """
        ),
        {"id": request_id},
    )
    return ActionRequestDetail(
        **request_view(row, access),
        decision=ActionDecision(**decision) if decision else None,
        events=[ActionEvent(**e) for e in events.mappings()],
    )


def describe(action: Action) -> AvailableAction:
    return AvailableAction(
        action_key=action.key,
        version=action.version,
        title=action.title,
        effect=action.effect,
        risk=action.risk,
        approver=APPROVER[action.risk],
        params_schema=action.params.model_json_schema(),
    )


async def available(access: Access, computer_id: UUID) -> ComputerActions:
    await load_computer(access, computer_id)
    row = (
        await access.conn.execute(
            text(
                """
                SELECT o.monitoring_enabled, o.maintenance_enabled, c.os_family,
                    c.executor_version, c.executor_actions,
                    ARRAY(SELECT action_key FROM action_policies WHERE enabled) AS on_
                FROM organizations o JOIN computers c ON c.org_id = o.id
                WHERE o.id = :org AND c.id = :id
                """
            ),
            {"org": access.org_id, "id": computer_id},
        )
    ).one()
    if not row.monitoring_enabled:
        return ComputerActions(blocked_by="monitoring_disabled", actions=[])
    if not row.maintenance_enabled:
        return ComputerActions(blocked_by="maintenance_disabled", actions=[])
    if row.executor_version is None:
        return ComputerActions(blocked_by="executor_not_installed", actions=[])
    return ComputerActions(
        blocked_by=None,
        actions=[
            describe(a)
            for a in CATALOG.values()
            if a.key in row.on_
            and row.os_family in a.platforms
            and row.executor_actions.get(a.key) == a.version
        ],
    )


@router.get("/computers/{computer_id}/available-actions")
async def list_available_actions(computer_id: UUID, access: Reader) -> ComputerActions:
    """Actions that can be requested for this computer now."""
    return await available(access, computer_id)


@router.post("/computers/{computer_id}/action-requests", status_code=201)
async def create_action_request(
    computer_id: UUID, body: CreateActionRequest, access: Requester
) -> ActionRequestDetail:
    """Ask for an action. Nothing runs until someone with the right role approves."""
    computer = await load_computer(access, computer_id)
    if not allows(access.role_in(computer["lab_id"]), Permission.ACTIONS_REQUEST):
        raise permission_denied()
    try:
        request_id, new = await actions.create_request(
            access.conn,
            access.actor,
            access.org_id,
            computer_id,
            key=body.action_key,
            raw_params=body.params,
            reason=body.reason,
            user_id=access.user_id,
        )
    except actions.ActionError as error:
        raise _raise(error) from None
    if not new:
        raise ApiError(409, "duplicate_request", "The same request is already open.")
    return await _detail(access, request_id)


@router.get("/action-requests")
async def list_action_requests(
    access: Reader,
    limit: Limit = 50,
    cursor: Cursor = None,
    status: Annotated[list[RequestStatus] | None, Query()] = None,
    computer_id: UUID | None = None,
) -> Page[ActionRequest]:
    """Newest first."""
    rows = (
        await access.conn.execute(
            text(
                f"""
                {REQUESTS}
                    AND (CAST(:status AS text[]) IS NULL OR r.status = ANY(:status))
                    AND (CAST(:computer AS uuid) IS NULL OR r.computer_id = :computer)
                    AND (CAST(:cursor AS uuid) IS NULL OR r.id < :cursor)
                ORDER BY r.id DESC LIMIT :limit
                """
            ),
            {
                **visible(access),
                "status": status,
                "computer": computer_id,
                "cursor": cursor,
                "limit": limit + 1,
            },
        )
    ).all()
    page, next_cursor = cut(rows, limit, "id")
    return Page(
        items=[ActionRequest(**request_view(r._mapping, access)) for r in page],
        next_cursor=next_cursor,
    )


@router.get("/action-requests/{request_id}")
async def get_action_request(request_id: UUID, access: Reader) -> ActionRequestDetail:
    return await _detail(access, request_id)


async def _decide(
    access: OrgAccess, row: RowMapping, decision: Literal["approved", "rejected"], comment: str
) -> None:
    await access.conn.execute(
        text(
            """
            INSERT INTO action_approvals (org_id, action_request_id, decision, decided_by,
                decider_role, request_hash, self_approved, comment)
            VALUES (:org, :id, :decision, :user, :role, :hash, :self, :comment)
            """
        ),
        {
            "org": access.org_id,
            "id": row["id"],
            "decision": decision,
            "user": access.user_id,
            "role": access.role_in(row["lab_id"]),
            "hash": row["request_hash"],
            "self": row["requested_by"] == access.user_id,
            "comment": comment or None,
        },
    )
    await access.conn.execute(
        text(
            "UPDATE action_requests SET status = :status, updated_at = now(), expires_at = "
            "CASE WHEN :status = 'approved' THEN now() + make_interval(hours => :hours) "
            "ELSE expires_at END WHERE id = :id"
        ),
        {"id": row["id"], "status": decision, "hours": actions.APPROVAL_HOURS},
    )
    await access.record(
        f"action.{decision}",
        "computer",
        row["computer_id"],
        action_request_id=row["id"],
        action=row["action_key"],
        request_hash=row["request_hash"],
        self_approved=row["requested_by"] == access.user_id,
        comment=comment or None,
    )


def _still_pending(row: RowMapping) -> None:
    if row["status"] != "pending_approval":
        raise ApiError(409, "invalid_state", "Someone already decided, or the request ended.")


@router.post("/action-requests/{request_id}/approve")
async def approve_action_request(
    request_id: UUID, body: ApproveActionRequest, access: Requester
) -> ActionRequestDetail:
    """Approve exactly what was shown. Only a person in the web app can do this."""
    seen = await _load(access, request_id)
    blocked = blocked_by(seen, access)
    if blocked == "role":
        raise permission_denied()
    if blocked == "own_request":
        raise ApiError(
            403, "distinct_approver_required", "Another administrator must approve this request."
        )
    _still_pending(seen)
    action = CATALOG.get(seen["action_key"])
    if action is None or action.version != seen["action_version"]:
        raise ApiError(409, "action_not_supported", "This action has changed. Request it again.")
    try:
        await actions.check_possible(access.conn, access.org_id, seen["computer_id"], action)
    except actions.ActionError as error:
        raise _raise(error) from None
    row = await _load(access, request_id, lock=True)
    _still_pending(row)
    expired = await access.conn.scalar(
        text("SELECT expires_at <= now() FROM action_requests WHERE id = :id"), {"id": request_id}
    )
    if expired:
        raise ApiError(409, "invalid_state", "The request expired. Request it again.")
    expected = request_hash(
        row["action_key"], row["action_version"], str(row["computer_id"]), row["params"]
    )
    if not body.request_hash == row["request_hash"] == expected:
        raise ApiError(409, "request_changed", "Reload the page and check the request again.")
    if row["risk"] == "high":
        access.session.require_recent_authentication()
    await _decide(access, row, "approved", body.comment)
    return await _detail(access, request_id)


@router.post("/action-requests/{request_id}/reject")
async def reject_action_request(
    request_id: UUID, body: RejectActionRequest, access: Requester
) -> ActionRequestDetail:
    row = await _load(access, request_id, lock=True)
    if blocked_by(row, access) == "role":
        raise permission_denied()
    _still_pending(row)
    await _decide(access, row, "rejected", body.comment)
    return await _detail(access, request_id)


@router.post("/action-requests/{request_id}/cancel")
async def cancel_action_request(request_id: UUID, access: Requester) -> ActionRequestDetail:
    """Withdraw a request, unless the computer already received it."""
    if not _may_cancel(await _load(access, request_id), access):
        raise permission_denied()
    if not await actions.cancel_open(access.conn, access.actor, "cancelled", request_id=request_id):
        raise ApiError(409, "invalid_state", "It is too late to cancel this request.")
    return await _detail(access, request_id)
