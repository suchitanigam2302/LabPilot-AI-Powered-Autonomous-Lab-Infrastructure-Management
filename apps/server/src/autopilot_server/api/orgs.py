from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import text

from autopilot_server import audit
from autopilot_server import organizations as service
from autopilot_server.api.deps import (
    Conn,
    CurrentSession,
    OrgAccess,
    RequireOrg,
    SettingsDep,
    actor_for,
)
from autopilot_server.api.errors import ApiError
from autopilot_server.api.paging import Limit, cut
from autopilot_server.api.schemas import (
    AuditEvent,
    CreateOrganizationRequest,
    Organization,
    Page,
    UpdateOrganizationRequest,
)
from autopilot_server.authz import Permission, Role

router = APIRouter(prefix="/api/v1/orgs", tags=["organizations"])
MAX_OWNED_ORGANIZATIONS = 5

SELECT_ORGANIZATION = text(
    """
    SELECT id, name, slug, monitoring_enabled, process_monitoring_enabled,
        ai_diagnosis_enabled, maintenance_enabled, require_distinct_approver,
        mcp_access_enabled, created_at
    FROM organizations WHERE id = :id
    """
)

Reader = Annotated[
    OrgAccess, Depends(RequireOrg(Permission.ORG_READ, any_lab=True), scope="function")
]
Manager = Annotated[OrgAccess, Depends(RequireOrg(Permission.ORG_MANAGE), scope="function")]
Auditor = Annotated[OrgAccess, Depends(RequireOrg(Permission.AUDIT_READ), scope="function")]


@router.post("", status_code=201)
async def create_organization(
    body: CreateOrganizationRequest,
    request: Request,
    settings: SettingsDep,
    session: CurrentSession,
    conn: Conn,
) -> Organization:
    """Create an organization. The creator becomes its first administrator."""
    if not settings.open_registration:
        raise ApiError(403, "registration_closed", "Contact us to set up a new organization.")
    if not session.mfa_verified:
        raise ApiError(
            403, "mfa_setup_required", "Administrators must set up two-step verification first."
        )
    if settings.require_verified_email and not session.email_verified:
        raise ApiError(403, "email_not_verified", "Confirm your email address first.")
    # Serializes creation per user, so parallel requests cannot pass the limit.
    await conn.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended('orgs:' || CAST(:u AS text), 0))"),
        {"u": str(session.user_id)},
    )
    owned = await conn.scalar(
        text("SELECT count(*) FROM role_assignments WHERE user_id = :u AND role = 'org_admin'"),
        {"u": session.user_id},
    )
    if owned is not None and owned >= MAX_OWNED_ORGANIZATIONS:
        raise ApiError(409, "limit_reached", "You already manage the maximum number.")
    org_id, _ = await service.create_organization(conn, body.name)
    await conn.execute(
        text(
            "INSERT INTO role_assignments (org_id, user_id, role, granted_by) "
            "VALUES (:org, :u, 'org_admin', :u)"
        ),
        {"org": org_id, "u": session.user_id},
    )
    await audit.record(
        conn,
        actor_for(request, session.user_id, Role.ORG_ADMIN),
        "organization.created",
        target_type="organization",
        target_id=org_id,
        data={"name": body.name},
    )
    row = (await conn.execute(SELECT_ORGANIZATION, {"id": org_id})).one()
    return Organization(**row._mapping)


@router.get("/{org_id}")
async def get_organization(access: Reader) -> Organization:
    row = (await access.conn.execute(SELECT_ORGANIZATION, {"id": access.org_id})).one()
    return Organization(**row._mapping)


@router.patch("/{org_id}")
async def update_organization(body: UpdateOrganizationRequest, access: Manager) -> Organization:
    before = await access.conn.scalar(
        text("SELECT name FROM organizations WHERE id = :id FOR UPDATE"), {"id": access.org_id}
    )
    if before != body.name:
        await access.conn.execute(
            text("UPDATE organizations SET name = :name, updated_at = now() WHERE id = :id"),
            {"name": body.name, "id": access.org_id},
        )
        await access.record(
            "organization.updated",
            "organization",
            access.org_id,
            before={"name": before},
            after={"name": body.name},
        )
    return await get_organization(access)


@router.get("/{org_id}/audit-events")
async def list_audit_events(
    access: Auditor,
    limit: Limit = 50,
    cursor: Annotated[int | None, Query(ge=1)] = None,
    event_type: Annotated[str | None, Query(max_length=100)] = None,
    actor_id: UUID | None = None,
    # The part before the dot, such as "action" for "action.approved".
    category: Annotated[str | None, Query(pattern=r"^[a-z_]{1,50}$")] = None,
) -> Page[AuditEvent]:
    """Newest first."""
    rows = (
        await access.conn.execute(
            text(
                """
                SELECT e.seq, e.occurred_at, e.actor_type, e.actor_id,
                    u.display_name AS actor_name, e.actor_role, e.event_type, e.target_type,
                    e.target_id, e.data, e.ip
                FROM audit_events e LEFT JOIN users u ON u.id = e.actor_id
                WHERE (CAST(:cursor AS bigint) IS NULL OR e.seq < :cursor)
                    AND (CAST(:type AS text) IS NULL OR e.event_type = :type)
                    AND (CAST(:actor AS uuid) IS NULL OR e.actor_id = :actor)
                    AND (CAST(:category AS text) IS NULL
                        OR split_part(e.event_type, '.', 1) = :category)
                ORDER BY e.seq DESC LIMIT :limit
                """
            ),
            {
                "cursor": cursor,
                "type": event_type,
                "actor": actor_id,
                "category": category,
                "limit": limit + 1,
            },
        )
    ).all()
    page, next_cursor = cut(rows, limit, "seq")
    return Page(items=[AuditEvent(**r._mapping) for r in page], next_cursor=next_cursor)
