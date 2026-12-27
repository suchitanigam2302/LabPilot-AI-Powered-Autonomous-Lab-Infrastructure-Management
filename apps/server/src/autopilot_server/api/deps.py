"""Authentication and authorization shared by all routes.

Every route must depend on exactly one of: public_route, CurrentSession,
PendingSession, CurrentAgent, RequireOrg, AiClient or OurService. A test enforces this.
"""

import hmac
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import datetime
from ipaddress import ip_address
from typing import Annotated, Any
from uuid import UUID

from fastapi import Depends, Request, Response
from sqlalchemy import RowMapping, text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from autopilot_server import audit
from autopilot_server.api.errors import ApiError, not_found, permission_denied
from autopilot_server.authz import SUPPORT_ROLE, Permission, Role, allows, highest
from autopilot_server.config import ApiSettings
from autopilot_server.db.context import set_organization, set_user
from autopilot_server.security import SecretBox, csrf_token, digest, new_token

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
SESSION_HOURS = 12
IDLE_HOURS = 2
MFA_PENDING_MINUTES = 5
REAUTHENTICATION_MINUTES = 10


def get_settings(request: Request) -> ApiSettings:
    settings: ApiSettings = request.app.state.settings
    return settings


def get_engine(request: Request) -> AsyncEngine:
    engine: AsyncEngine = request.app.state.engine
    return engine


def get_secret_box(request: Request) -> SecretBox:
    box: SecretBox = request.app.state.secret_box
    return box


SettingsDep = Annotated[ApiSettings, Depends(get_settings)]
EngineDep = Annotated[AsyncEngine, Depends(get_engine)]
SecretBoxDep = Annotated[SecretBox, Depends(get_secret_box)]


async def transaction(engine: EngineDep) -> AsyncIterator[AsyncConnection]:
    # A request may commit early, for a record that must survive a refusal. So it never
    # needs a second connection, which could be one that another waiting request holds.
    async with engine.connect() as conn:
        yield conn
        await conn.commit()


# "function" scope commits before the response is sent, so a client is never told
# that something succeeded when the commit then fails.
Conn = Annotated[AsyncConnection, Depends(transaction, scope="function")]


def client_ip(request: Request) -> str:
    # Behind a proxy, main.py has already replaced this with the forwarded address.
    return request.client.host if request.client else "unknown"


def actor_for(request: Request, user_id: UUID, role: str | None = None) -> audit.Actor:
    return audit.Actor("user", user_id, role, request.state.request_id, client_ip(request))


def public_route() -> None:
    """Marks a route that deliberately needs no session."""


Public = Depends(public_route)


@dataclass(frozen=True)
class Session:
    id: UUID
    user_id: UUID
    email: str
    display_name: str
    is_support: bool
    email_verified: bool
    mfa_verified: bool
    recently_authenticated: bool
    token: str

    def require_recent_authentication(self) -> None:
        if not self.recently_authenticated:
            raise ApiError(
                403, "reauthentication_required", "Enter your password again to continue."
            )


def not_authenticated() -> ApiError:
    return ApiError(401, "not_authenticated", "Sign in to continue.")


async def load_session(
    request: Request, settings: ApiSettings, conn: AsyncConnection, state: str
) -> Session:
    token = request.cookies.get(settings.session_cookie)
    if not token:
        raise not_authenticated()
    row = (
        (
            await conn.execute(
                text(
                    """
                SELECT s.id, s.user_id, s.state, u.email, u.display_name,
                    u.platform_role IS NOT DISTINCT FROM 'support' AS is_support,
                    u.email_verified_at IS NOT NULL AS email_verified,
                    s.mfa_verified_at IS NOT NULL AS mfa_verified,
                    s.reauthenticated_at > now() - make_interval(mins => :reauth)
                        AS recently_authenticated,
                    s.last_seen_at < now() - interval '1 minute' AS stale
                FROM sessions s JOIN users u ON u.id = s.user_id
                WHERE s.token_hash = :hash AND s.revoked_at IS NULL AND s.expires_at > now()
                    AND s.last_seen_at > now() - make_interval(hours => :idle)
                    AND u.status = 'active'
                """
                ),
                {"hash": digest(token), "idle": IDLE_HOURS, "reauth": REAUTHENTICATION_MINUTES},
            )
        )
        .mappings()
        .one_or_none()
    )
    if row is None:
        raise not_authenticated()
    if row["state"] != state:
        if row["state"] == "mfa_pending":
            raise ApiError(401, "mfa_required", "Enter your authentication code.")
        raise ApiError(409, "invalid_state", "You are already signed in.")
    if request.method not in SAFE_METHODS:
        supplied = request.headers.get("x-csrf-token", "")
        # The pending state has no CSRF token yet; the Origin check covers it.
        if state == "active" and not hmac.compare_digest(
            supplied.encode(), csrf_token(token).encode()
        ):
            raise ApiError(403, "csrf_failed", "Reload the page and try again.")
    if row["stale"]:
        await conn.execute(
            text("UPDATE sessions SET last_seen_at = now() WHERE id = :id"), {"id": row["id"]}
        )
    await set_user(conn, row["user_id"])
    fields = {k: v for k, v in row.items() if k not in ("state", "stale")}
    return Session(**fields, token=token)


async def current_session(request: Request, settings: SettingsDep, conn: Conn) -> Session:
    return await load_session(request, settings, conn, "active")


async def pending_session(request: Request, settings: SettingsDep, conn: Conn) -> Session:
    return await load_session(request, settings, conn, "mfa_pending")


async def brief_session(request: Request, settings: SettingsDep, engine: EngineDep) -> Session:
    """Like current_session, for routes that check a password.

    Hashing is slow on purpose, so these routes must not hold a connection meanwhile.
    """
    async with engine.begin() as conn:
        return await load_session(request, settings, conn, "active")


CurrentSession = Annotated[Session, Depends(current_session, scope="function")]
BriefSession = Annotated[Session, Depends(brief_session, scope="function")]
PendingSession = Annotated[Session, Depends(pending_session, scope="function")]


async def start_session(
    conn: AsyncConnection,
    request: Request,
    response: Response,
    settings: ApiSettings,
    user_id: UUID,
    *,
    mfa_pending: bool = False,
    mfa_verified: bool = False,
) -> None:
    """Always issues a new token, so a planted cookie can never become a session."""
    token = new_token()
    await conn.execute(
        text(
            """
            INSERT INTO sessions
                (user_id, token_hash, state, mfa_verified_at, expires_at, ip, user_agent)
            VALUES (:user_id, :hash, :state, CASE WHEN :verified THEN now() END,
                now() + make_interval(mins => :minutes), CAST(:ip AS inet), :agent)
            """
        ),
        {
            "user_id": user_id,
            "hash": digest(token),
            "state": "mfa_pending" if mfa_pending else "active",
            "verified": mfa_verified,
            "minutes": MFA_PENDING_MINUTES if mfa_pending else SESSION_HOURS * 60,
            "ip": as_inet(client_ip(request)),
            "agent": request.headers.get("user-agent", "")[:200],
        },
    )
    response.set_cookie(
        settings.session_cookie,
        token,
        max_age=SESSION_HOURS * 3600,
        httponly=True,
        secure=settings.secure_cookies,
        samesite="lax",
        path="/",
    )


def as_inet(value: str) -> str | None:
    try:
        return str(ip_address(value))
    except ValueError:
        return None


@dataclass(frozen=True)
class Access:
    """Confirmed access to one organization, by a person or their AI client."""

    conn: AsyncConnection
    org_id: UUID
    user_id: UUID
    actor: audit.Actor
    org_role: Role | None
    lab_roles: dict[UUID, Role]
    # Set for an AI diagnosis, which may see one computer only.
    only_computer: UUID | None = field(default=None, kw_only=True)

    def role_in(self, lab_id: UUID) -> Role | None:
        return highest(self.org_role, self.lab_roles.get(lab_id))

    async def lab(self, lab_id: UUID, permission: Permission) -> RowMapping:
        """Load a lab the caller may use. Labs they cannot see look nonexistent."""
        role = self.role_in(lab_id)
        if role is None:
            raise not_found()
        query = "SELECT * FROM labs WHERE id = :id AND archived_at IS NULL"
        if permission is not Permission.LABS_READ:
            query += " FOR UPDATE"
        row = (await self.conn.execute(text(query), {"id": lab_id})).mappings().one_or_none()
        if row is None:
            raise not_found()
        if not allows(role, permission):
            raise permission_denied()
        return row

    async def record(
        self,
        event_type: str,
        target_type: str | None = None,
        target_id: UUID | None = None,
        *,
        action_request_id: UUID | None = None,
        **data: Any,
    ) -> None:
        await audit.record(
            self.conn,
            self.actor,
            event_type,
            target_type=target_type,
            target_id=target_id,
            data=data,
            action_request_id=action_request_id,
        )


@dataclass(frozen=True)
class OrgAccess(Access):
    """A person using the web app. AI clients never get this."""

    session: Session


async def load_roles(
    conn: AsyncConnection, org_id: UUID, user_id: UUID
) -> tuple[Role | None, dict[UUID, Role]]:
    """A person's current roles: for the whole organization, and for single labs."""
    org_role: Role | None = None
    lab_roles: dict[UUID, Role] = {}
    for role, lab_id in await conn.execute(
        text("SELECT role, lab_id FROM role_assignments WHERE org_id = :o AND user_id = :u"),
        {"o": org_id, "u": user_id},
    ):
        if lab_id is None:
            org_role = Role(role)
        else:
            lab_roles[lab_id] = Role(role)
    return org_role, lab_roles


async def _support_expiry(conn: AsyncConnection, org_id: UUID, user_id: UUID) -> datetime | None:
    expiry: datetime | None = await conn.scalar(
        text(
            """
            SELECT max(expires_at) FROM support_access_grants
            WHERE org_id = :org AND support_user_id = :user
                AND status = 'approved' AND expires_at > now()
            """
        ),
        {"org": org_id, "user": user_id},
    )
    return expiry


class RequireOrg:
    """Requires a permission in the organization named by the URL.

    With any_lab=True, holding the permission in at least one lab is enough and
    the route must narrow its results by lab.
    """

    def __init__(self, permission: Permission, *, any_lab: bool = False) -> None:
        self.permission = permission
        self.any_lab = any_lab

    async def __call__(
        self, org_id: UUID, request: Request, session: CurrentSession, conn: Conn
    ) -> OrgAccess:
        org_role, lab_roles = await load_roles(conn, org_id, session.user_id)

        support = False
        if org_role is None and not lab_roles:
            if not session.is_support or not await _support_expiry(conn, org_id, session.user_id):
                raise not_found()
            support = True
            org_role = SUPPORT_ROLE

        if (support or org_role is Role.ORG_ADMIN) and not session.mfa_verified:
            raise ApiError(
                403,
                "mfa_setup_required",
                "Set up two-step verification to use this organization.",
            )

        await set_organization(conn, org_id)
        status = await conn.scalar(
            text("SELECT status FROM organizations WHERE id = :id"), {"id": org_id}
        )
        if status != "active":
            raise ApiError(403, "organization_suspended", "This organization is suspended.")

        role = highest(org_role, *lab_roles.values())
        actor = audit.Actor(
            "support" if support else "user",
            session.user_id,
            "support" if support else role,
            request.state.request_id,
            client_ip(request),
        )
        if support:
            await audit.record(
                conn,
                actor,
                "support.request",
                data={"method": request.method, "path": request.url.path},
            )
            # Now, so even refused or failed requests stay on record.
            await conn.commit()
            await set_user(conn, session.user_id)
            await set_organization(conn, org_id)

        granted = allows(role if self.any_lab else org_role, self.permission)
        if not granted:
            raise permission_denied()
        return OrgAccess(conn, org_id, session.user_id, actor, org_role, lab_roles, session)
