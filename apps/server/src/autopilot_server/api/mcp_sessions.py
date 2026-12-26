"""Access for AI clients: the organization's switch, and one person's sessions."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from sqlalchemy import text

from autopilot_server.api.deps import OrgAccess, RequireOrg, SettingsDep
from autopilot_server.api.errors import ApiError, not_found
from autopilot_server.api.schemas import (
    CreatedMcpSession,
    CreateMcpSessionRequest,
    McpAccessRequest,
    McpAccessState,
    McpSession,
)
from autopilot_server.authz import Permission, Role
from autopilot_server.tokens import AiToken, TokenSigner

router = APIRouter(prefix="/api/v1/orgs/{org_id}", tags=["ai access"])
Manager = Annotated[OrgAccess, Depends(RequireOrg(Permission.ORG_MANAGE), scope="function")]
User = Annotated[OrgAccess, Depends(RequireOrg(Permission.MCP_USE, any_lab=True), scope="function")]
MAX_ACTIVE_SESSIONS = 5


@router.put("/mcp-access")
async def set_mcp_access(body: McpAccessRequest, access: Manager) -> McpAccessState:
    """Allow or forbid AI clients. Separate from AI diagnosis, and off at first."""
    if body.enabled:
        access.session.require_recent_authentication()
    changed = await access.conn.scalar(
        text(
            "UPDATE organizations SET mcp_access_enabled = :on, updated_at = now() "
            "WHERE id = :org AND mcp_access_enabled <> :on RETURNING id"
        ),
        {"on": body.enabled, "org": access.org_id},
    )
    if changed:
        if not body.enabled:
            # Otherwise old sessions would come back when access is turned on again.
            await access.conn.execute(
                text(
                    "UPDATE mcp_sessions SET revoked_at = now() "
                    "WHERE revoked_at IS NULL AND diagnosis_id IS NULL"
                )
            )
        await access.record(
            "mcp_access.enabled" if body.enabled else "mcp_access.disabled",
            "organization",
            access.org_id,
            reason=body.reason,
        )
    return McpAccessState(enabled=body.enabled)


@router.post("/mcp-sessions", status_code=201)
async def create_mcp_session(
    body: CreateMcpSessionRequest, access: User, request: Request, settings: SettingsDep
) -> CreatedMcpSession:
    """Create a token for one AI client. It can never do more than its owner."""
    enabled = await access.conn.scalar(
        text("SELECT mcp_access_enabled FROM organizations WHERE id = :org FOR SHARE"),
        {"org": access.org_id},
    )
    if not enabled:
        raise ApiError(403, "ai_disabled", "AI clients are off for this organization.")
    await access.conn.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended('mcp:' || CAST(:u AS text), 0))"),
        {"u": str(access.user_id)},
    )
    active = await access.conn.scalar(
        text(
            "SELECT count(*) FROM mcp_sessions "
            "WHERE user_id = :u AND revoked_at IS NULL AND expires_at > now() "
            "AND diagnosis_id IS NULL"
        ),
        {"u": access.user_id},
    )
    if active is not None and active >= MAX_ACTIVE_SESSIONS:
        raise ApiError(409, "limit_reached", "Revoke an AI client that you no longer use first.")
    scopes = sorted(set(body.scopes))
    row = (
        await access.conn.execute(
            text(
                """
                INSERT INTO mcp_sessions (org_id, user_id, label, scopes, expires_at)
                VALUES (:org, :user, :label, :scopes, now() + make_interval(hours => :hours))
                RETURNING id, label, scopes, created_at, expires_at, last_used_at
                """
            ),
            {
                "org": access.org_id,
                "user": access.user_id,
                "label": body.label,
                "scopes": scopes,
                "hours": body.hours,
            },
        )
    ).one()
    await access.record(
        "mcp_session.created",
        "mcp_session",
        row.id,
        label=body.label,
        scopes=scopes,
        expires_at=row.expires_at,
    )
    signer: TokenSigner = request.app.state.token_signer
    token = signer.issue(
        AiToken(row.id, access.org_id, access.user_id, frozenset(scopes)),
        "autopilot-mcp",
        row.expires_at,
    )
    return CreatedMcpSession(
        **row._mapping,
        user_name=access.session.display_name,
        token=token,
        server_url=settings.mcp_public_url,
    )


@router.get("/mcp-sessions")
async def list_mcp_sessions(access: User) -> list[McpSession]:
    """Working sessions: your own, or everybody's for an organization administrator."""
    rows = await access.conn.execute(
        text(
            """
            SELECT s.id, s.label, s.scopes, u.display_name AS user_name, s.created_at,
                s.expires_at, s.last_used_at
            FROM mcp_sessions s JOIN users u ON u.id = s.user_id
            WHERE s.revoked_at IS NULL AND s.expires_at > now() AND s.diagnosis_id IS NULL
                AND (:all OR s.user_id = :user)
            ORDER BY s.id DESC LIMIT 200
            """
        ),
        {"all": access.org_role is Role.ORG_ADMIN, "user": access.user_id},
    )
    return [McpSession(**row) for row in rows.mappings()]


@router.delete("/mcp-sessions/{session_id}", status_code=204)
async def revoke_mcp_session(session_id: UUID, access: User) -> None:
    """Takes effect at the client's next request."""
    revoked = await access.conn.scalar(
        text(
            "UPDATE mcp_sessions SET revoked_at = now() WHERE id = :id AND revoked_at IS NULL "
            "AND diagnosis_id IS NULL AND (:all OR user_id = :user) RETURNING id"
        ),
        {"id": session_id, "all": access.org_role is Role.ORG_ADMIN, "user": access.user_id},
    )
    if revoked is None:
        raise not_found()
    await access.record("mcp_session.revoked", "mcp_session", session_id)
