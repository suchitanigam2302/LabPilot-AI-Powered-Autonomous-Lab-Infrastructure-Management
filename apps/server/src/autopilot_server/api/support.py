"""Time-limited, read-only access for our own support staff.

Support staff have no access by default. They ask, an administrator of the
college decides, and access ends by itself.
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from autopilot_server import audit
from autopilot_server.api.deps import (
    Conn,
    CurrentSession,
    OrgAccess,
    RequireOrg,
    Session,
    client_ip,
)
from autopilot_server.api.errors import ApiError, not_found, permission_denied
from autopilot_server.api.paging import Cursor, Limit, cut
from autopilot_server.api.schemas import (
    ApproveSupportRequest,
    MySupportGrant,
    OrgSupportGrant,
    Page,
    SupportRequest,
)
from autopilot_server.authz import Permission
from autopilot_server.db.context import set_organization

router = APIRouter(prefix="/api/v1", tags=["support access"])
Manager = Annotated[OrgAccess, Depends(RequireOrg(Permission.SUPPORT_MANAGE), scope="function")]

GRANT_COLUMNS = """
    g.id, CASE WHEN g.status = 'approved' AND g.expires_at <= now() THEN 'expired'
        ELSE g.status END AS status,
    g.reason, g.requested_minutes, g.created_at, g.decided_at, g.expires_at
"""


def _require_support(session: Session) -> None:
    if not session.is_support:
        raise permission_denied()
    if not session.mfa_verified:
        raise ApiError(403, "mfa_setup_required", "Set up two-step verification first.")


@router.post("/support/requests", status_code=202)
async def request_access(
    body: SupportRequest, request: Request, session: CurrentSession, conn: Conn
) -> None:
    _require_support(session)
    org_id = await conn.scalar(
        text("SELECT support_find_organization(:slug)"), {"slug": body.organization_slug}
    )
    if org_id is None:
        raise not_found()
    # Access is not approved yet. The context is needed only to file the request
    # and record it in the college's own audit log; nothing is read from it.
    await set_organization(conn, org_id)
    try:
        grant_id = await conn.scalar(
            text(
                """
                INSERT INTO support_access_grants
                    (org_id, organization_slug, support_user_id, reason, requested_minutes)
                VALUES (:org, :slug, :u, :reason, :minutes) RETURNING id
                """
            ),
            {
                "org": org_id,
                "slug": body.organization_slug,
                "u": session.user_id,
                "reason": body.reason,
                "minutes": body.minutes,
            },
        )
    except IntegrityError:
        raise ApiError(409, "duplicate_request", "Your last request is still waiting.") from None
    actor = audit.Actor(
        "support", session.user_id, "support", request.state.request_id, client_ip(request)
    )
    await audit.record(
        conn,
        actor,
        "support.requested",
        target_type="support_access",
        target_id=grant_id,
        data={"reason": body.reason, "minutes": body.minutes},
    )


@router.get("/support/requests")
async def list_my_requests(
    session: CurrentSession, conn: Conn, limit: Limit = 50
) -> list[MySupportGrant]:
    """The caller's own requests, newest first."""
    _require_support(session)
    rows = await conn.execute(
        text(
            f"""
            SELECT {GRANT_COLUMNS}, g.organization_slug FROM support_access_grants g
            WHERE g.support_user_id = :u ORDER BY g.id DESC LIMIT :limit
            """  # noqa: S608 - constant column list
        ),
        {"u": session.user_id, "limit": limit},
    )
    return [MySupportGrant(**r._mapping) for r in rows]


@router.get("/orgs/{org_id}/support-access")
async def list_support_access(
    access: Manager, limit: Limit = 50, cursor: Cursor = None
) -> Page[OrgSupportGrant]:
    """Newest first."""
    rows = (
        await access.conn.execute(
            text(
                f"""
                SELECT {GRANT_COLUMNS}, u.display_name AS support_name, u.email AS support_email
                FROM support_access_grants g JOIN users u ON u.id = g.support_user_id
                WHERE g.org_id = :org AND (CAST(:cursor AS uuid) IS NULL OR g.id < :cursor)
                ORDER BY g.id DESC LIMIT :limit
                """  # noqa: S608 - constant column list
            ),
            {"org": access.org_id, "cursor": cursor, "limit": limit + 1},
        )
    ).all()
    page, next_cursor = cut(rows, limit, "id")
    return Page(items=[OrgSupportGrant(**r._mapping) for r in page], next_cursor=next_cursor)


async def _decide(access: OrgAccess, grant_id: UUID, sql: str, **values: object) -> None:
    changed = await access.conn.scalar(
        text(sql), {"id": grant_id, "org": access.org_id, "by": access.session.user_id, **values}
    )
    if changed is None:
        raise ApiError(409, "invalid_state", "This request was already handled or does not exist.")


@router.post("/orgs/{org_id}/support-access/{grant_id}/approve", status_code=204)
async def approve(grant_id: UUID, body: ApproveSupportRequest, access: Manager) -> None:
    """Allow read-only access, for no longer than was requested."""
    access.session.require_recent_authentication()
    await _decide(
        access,
        grant_id,
        """
        UPDATE support_access_grants SET status = 'approved', decided_by = :by, decided_at = now(),
            expires_at = now() + make_interval(mins => :minutes)
        WHERE id = :id AND org_id = :org AND status = 'pending'
            AND requested_minutes >= :minutes AND support_user_id <> :by
        RETURNING id
        """,
        minutes=body.minutes,
    )
    await access.record("support.approved", "support_access", grant_id, minutes=body.minutes)


@router.post("/orgs/{org_id}/support-access/{grant_id}/deny", status_code=204)
async def deny(grant_id: UUID, access: Manager) -> None:
    await _decide(
        access,
        grant_id,
        """
        UPDATE support_access_grants SET status = 'denied', decided_by = :by, decided_at = now()
        WHERE id = :id AND org_id = :org AND status = 'pending' RETURNING id
        """,
    )
    await access.record("support.denied", "support_access", grant_id)


@router.post("/orgs/{org_id}/support-access/{grant_id}/revoke", status_code=204)
async def revoke(grant_id: UUID, access: Manager) -> None:
    """End access at once. Never asks for a password, so stopping is always quick."""
    await _decide(
        access,
        grant_id,
        """
        UPDATE support_access_grants SET status = 'revoked', revoked_by = :by, revoked_at = now()
        WHERE id = :id AND org_id = :org AND status = 'approved' RETURNING id
        """,
    )
    await access.record("support.revoked", "support_access", grant_id)
