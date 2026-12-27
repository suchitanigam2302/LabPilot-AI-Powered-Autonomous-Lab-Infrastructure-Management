from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from autopilot_server import audit, mail, throttle
from autopilot_server import organizations as service
from autopilot_server.api.auth import check_new_password, confirm_email, create_user
from autopilot_server.api.deps import (
    Conn,
    EngineDep,
    OrgAccess,
    Public,
    RequireOrg,
    SettingsDep,
    actor_for,
    client_ip,
    load_session,
    start_session,
)
from autopilot_server.api.errors import ApiError, not_found
from autopilot_server.api.paging import Cursor, Limit, cut
from autopilot_server.api.schemas import (
    AcceptInvitationRequest,
    CreatedInvitation,
    Invitation,
    InvitationPreview,
    InvitationTokenRequest,
    InviteRequest,
    LoginResponse,
    Member,
    Page,
    RoleScope,
    SetRolesRequest,
)
from autopilot_server.authz import Permission, Role
from autopilot_server.config import ApiSettings
from autopilot_server.db.context import set_organization, set_user
from autopilot_server.security import digest, hash_password

router = APIRouter(prefix="/api/v1", tags=["members"])
Manager = Annotated[OrgAccess, Depends(RequireOrg(Permission.MEMBERS_MANAGE), scope="function")]


async def _check_labs(access: OrgAccess, lab_ids: set[UUID]) -> None:
    if not lab_ids:
        return
    found = await access.conn.scalar(
        text("SELECT count(*) FROM labs WHERE id = ANY(:ids) AND archived_at IS NULL"),
        {"ids": list(lab_ids)},
    )
    if found != len(lab_ids):
        raise ApiError(422, "unknown_lab", "One of the labs does not exist.")


async def _current_roles(access: OrgAccess, user_id: UUID) -> list[RoleScope]:
    """Read a member's roles, holding a lock that serializes role changes."""
    await access.conn.execute(
        text("SELECT id FROM organizations WHERE id = :id FOR UPDATE"), {"id": access.org_id}
    )
    rows = await access.conn.execute(
        text(
            "SELECT role, lab_id FROM role_assignments WHERE org_id = :org AND user_id = :u "
            "ORDER BY lab_id NULLS FIRST"
        ),
        {"org": access.org_id, "u": user_id},
    )
    roles = [RoleScope(role=role, lab_id=lab_id) for role, lab_id in rows]
    if not roles:
        raise not_found()
    return roles


async def _keep_one_admin(access: OrgAccess) -> None:
    remaining = await access.conn.scalar(
        text(
            """
            SELECT count(*) FROM role_assignments r JOIN users u ON u.id = r.user_id
            WHERE r.org_id = :org AND r.role = 'org_admin' AND u.status = 'active'
            """
        ),
        {"org": access.org_id},
    )
    if not remaining:
        raise ApiError(409, "last_admin", "An organization needs at least one administrator.")


@router.get("/orgs/{org_id}/members")
async def list_members(access: Manager, limit: Limit = 50, cursor: Cursor = None) -> Page[Member]:
    rows = (
        await access.conn.execute(
            text(
                """
                SELECT u.id AS user_id, u.email, u.display_name,
                    m.enabled_at IS NOT NULL AS mfa_enabled,
                    jsonb_agg(jsonb_build_object('role', r.role, 'lab_id', r.lab_id)
                        ORDER BY r.lab_id NULLS FIRST) AS roles
                FROM role_assignments r JOIN users u ON u.id = r.user_id
                LEFT JOIN user_mfa m ON m.user_id = u.id
                WHERE r.org_id = :org AND (CAST(:cursor AS uuid) IS NULL OR u.id > :cursor)
                GROUP BY u.id, m.enabled_at ORDER BY u.id LIMIT :limit
                """
            ),
            {"org": access.org_id, "cursor": cursor, "limit": limit + 1},
        )
    ).all()
    page, next_cursor = cut(rows, limit, "user_id")
    return Page(items=[Member(**r._mapping) for r in page], next_cursor=next_cursor)


@router.put("/orgs/{org_id}/members/{user_id}/roles", status_code=204)
async def set_roles(user_id: UUID, body: SetRolesRequest, access: Manager) -> None:
    """Replace all of a member's roles. Takes effect on their next request."""
    access.session.require_recent_authentication()
    before = await _current_roles(access, user_id)
    await _check_labs(access, {r.lab_id for r in body.roles if r.lab_id})
    await access.conn.execute(
        text("DELETE FROM role_assignments WHERE org_id = :org AND user_id = :u"),
        {"org": access.org_id, "u": user_id},
    )
    await access.conn.execute(
        text(
            "INSERT INTO role_assignments (org_id, user_id, role, lab_id, granted_by) "
            "VALUES (:org, :u, :role, :lab, :by)"
        ),
        [
            {
                "org": access.org_id,
                "u": user_id,
                "role": r.role,
                "lab": r.lab_id,
                "by": access.session.user_id,
            }
            for r in body.roles
        ],
    )
    await _keep_one_admin(access)
    await access.record(
        "member.roles_changed",
        "user",
        user_id,
        before=[r.model_dump(mode="json") for r in before],
        after=[r.model_dump(mode="json") for r in body.roles],
    )


@router.delete("/orgs/{org_id}/members/{user_id}/roles", status_code=204)
async def remove_member(user_id: UUID, access: Manager) -> None:
    access.session.require_recent_authentication()
    before = await _current_roles(access, user_id)
    await access.conn.execute(
        text("DELETE FROM role_assignments WHERE org_id = :org AND user_id = :u"),
        {"org": access.org_id, "u": user_id},
    )
    await _keep_one_admin(access)
    await access.record(
        "member.removed", "user", user_id, before=[r.model_dump(mode="json") for r in before]
    )


@router.post("/orgs/{org_id}/invitations", status_code=201)
async def invite(body: InviteRequest, access: Manager, settings: SettingsDep) -> CreatedInvitation:
    """Create an invitation. The token appears only in this response."""
    access.session.require_recent_authentication()
    await _check_labs(access, {body.lab_id} if body.lab_id else set())
    member = await access.conn.scalar(
        text(
            """
            SELECT EXISTS (SELECT FROM role_assignments r JOIN users u ON u.id = r.user_id
                WHERE r.org_id = :org AND u.email = :email)
            """
        ),
        {"org": access.org_id, "email": body.email},
    )
    if member:
        raise ApiError(409, "already_member", "This person already belongs to the organization.")
    row, token = await service.create_invitation(
        access.conn,
        access.org_id,
        email=body.email,
        role=body.role,
        lab_id=body.lab_id,
        invited_by=access.session.user_id,
    )
    await access.record(
        "invitation.created",
        "invitation",
        row["id"],
        email=body.email,
        role=body.role,
        lab_id=body.lab_id,
    )
    if settings.mail_from:
        await mail.request_invitation_mail(access.conn, access.org_id, row["id"])
    return CreatedInvitation(**row, token=token, emailed=bool(settings.mail_from))


@router.get("/orgs/{org_id}/invitations")
async def list_invitations(
    access: Manager, limit: Limit = 50, cursor: Cursor = None
) -> Page[Invitation]:
    """Invitations that can still be accepted."""
    rows = (
        await access.conn.execute(
            text(
                """
                SELECT id, email, role, lab_id, expires_at FROM invitations
                WHERE accepted_at IS NULL AND revoked_at IS NULL AND expires_at > now()
                    AND (CAST(:cursor AS uuid) IS NULL OR id > :cursor)
                ORDER BY id LIMIT :limit
                """
            ),
            {"cursor": cursor, "limit": limit + 1},
        )
    ).all()
    page, next_cursor = cut(rows, limit, "id")
    return Page(items=[Invitation(**r._mapping) for r in page], next_cursor=next_cursor)


@router.delete("/orgs/{org_id}/invitations/{invitation_id}", status_code=204)
async def revoke_invitation(invitation_id: UUID, access: Manager) -> None:
    email = await access.conn.scalar(
        text(
            "UPDATE invitations SET revoked_at = now() "
            "WHERE id = :id AND accepted_at IS NULL AND revoked_at IS NULL RETURNING email"
        ),
        {"id": invitation_id},
    )
    if email is None:
        raise not_found()
    await access.record("invitation.revoked", "invitation", invitation_id, email=email)


# --- For the invited person, who is not a member yet ---


async def _open_invitation(conn: Conn, token: str) -> tuple[UUID, UUID, str]:
    found = (
        await conn.execute(
            text("SELECT id, org_id, org_name FROM find_invitation(:hash)"),
            {"hash": digest(token)},
        )
    ).one_or_none()
    if found is None:
        raise ApiError(
            404, "invitation_invalid", "This invitation has expired, was used, or was withdrawn."
        )
    return found.id, found.org_id, found.org_name


@router.post("/invitations/preview", dependencies=[Public])
async def preview_invitation(body: InvitationTokenRequest, conn: Conn) -> InvitationPreview:
    # The token is in the body, not the URL, so it stays out of access logs.
    invitation_id, org_id, org_name = await _open_invitation(conn, body.token)
    await set_organization(conn, org_id)
    row = (
        await conn.execute(
            text(
                """
                SELECT i.email, i.role, EXISTS (SELECT FROM users u WHERE u.email = i.email)
                    AS account_exists
                FROM invitations i WHERE i.id = :id
                """
            ),
            {"id": invitation_id},
        )
    ).one()
    return InvitationPreview(organization_name=org_name, **row._mapping)


@router.post("/invitations/accept", dependencies=[Public])
async def accept_invitation(
    body: AcceptInvitationRequest,
    request: Request,
    response: Response,
    settings: SettingsDep,
    engine: EngineDep,
) -> LoginResponse:
    """Accept as the signed-in user, or create an account for a new person."""
    ip = client_ip(request)
    async with engine.begin() as conn:
        attempt = await throttle.begin_attempt(
            conn, "register", f"invitation:{ip}", ip, throttle.Limits(50, 50)
        )
    async with engine.begin() as conn:
        # Before the slow hashing, so a wrong token costs little.
        await _open_invitation(conn, body.token)
    password_hash = await hash_password(body.password.get_secret_value()) if body.password else None
    async with engine.begin() as conn:
        result = await _accept(conn, body, request, response, settings, password_hash)
        await throttle.succeed(conn, attempt)
    return result


async def _accept(
    conn: AsyncConnection,
    body: AcceptInvitationRequest,
    request: Request,
    response: Response,
    settings: ApiSettings,
    password_hash: str | None,
) -> LoginResponse:
    invitation_id, org_id, _ = await _open_invitation(conn, body.token)
    await set_organization(conn, org_id)
    # Claiming the row first means a token can only ever be used once.
    invitation = (
        await conn.execute(
            text(
                """
                UPDATE invitations SET accepted_at = now()
                WHERE id = :id AND accepted_at IS NULL AND revoked_at IS NULL
                RETURNING email, role, lab_id, invited_by,
                    emailed_token_hash IS NOT DISTINCT FROM :hash AS by_email
                """
            ),
            {"id": invitation_id, "hash": digest(body.token)},
        )
    ).one_or_none()
    if invitation is None:
        raise ApiError(409, "invalid_state", "This invitation was just used.")

    exists = await conn.scalar(
        text("SELECT EXISTS (SELECT FROM users WHERE email = :email)"),
        {"email": invitation.email},
    )
    if exists:
        if settings.session_cookie not in request.cookies:
            raise ApiError(401, "sign_in_required", "Sign in to accept this invitation.")
        session = await load_session(request, settings, conn, "active")
        if session.email != invitation.email:
            raise ApiError(
                403, "wrong_account", "This invitation is for a different email address."
            )
        user_id = session.user_id
    else:
        if body.password is None or password_hash is None or body.display_name is None:
            raise ApiError(422, "account_details_required", "Enter your name and a password.")
        check_new_password(body.password.get_secret_value(), invitation.email, body.display_name)
        user_id = await create_user(conn, invitation.email, password_hash, body.display_name)
        await set_user(conn, user_id)
        await start_session(conn, request, response, settings, user_id)

    if invitation.by_email:
        await confirm_email(conn, user_id)
    already = await conn.scalar(
        text("SELECT EXISTS (SELECT FROM role_assignments WHERE org_id = :org AND user_id = :u)"),
        {"org": org_id, "u": user_id},
    )
    if already:
        raise ApiError(409, "already_member", "You already belong to this organization.")
    if invitation.lab_id is not None:
        archived = await conn.scalar(
            text("SELECT archived_at IS NOT NULL FROM labs WHERE id = :id"),
            {"id": invitation.lab_id},
        )
        if archived:
            raise ApiError(409, "invalid_state", "The lab for this invitation was closed.")
    await conn.execute(
        text(
            "INSERT INTO role_assignments (org_id, user_id, role, lab_id, granted_by) "
            "VALUES (:org, :u, :role, :lab, :by)"
        ),
        {
            "org": org_id,
            "u": user_id,
            "role": invitation.role,
            "lab": invitation.lab_id,
            "by": invitation.invited_by,
        },
    )
    await audit.record(
        conn,
        actor_for(request, user_id, Role(invitation.role)),
        "member.joined",
        target_type="user",
        target_id=user_id,
        data={"role": invitation.role, "lab_id": invitation.lab_id},
    )
    return LoginResponse(status="signed_in")
