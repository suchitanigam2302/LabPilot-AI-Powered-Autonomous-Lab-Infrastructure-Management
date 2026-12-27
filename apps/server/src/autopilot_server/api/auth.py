from typing import Any
from uuid import UUID

import pyotp
from fastapi import APIRouter, Request, Response
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from autopilot_server import audit, throttle
from autopilot_server.api.deps import (
    BriefSession,
    Conn,
    CurrentSession,
    EngineDep,
    PendingSession,
    Public,
    SecretBoxDep,
    Session,
    SettingsDep,
    actor_for,
    client_ip,
    start_session,
)
from autopilot_server.api.errors import ApiError, not_found
from autopilot_server.api.schemas import (
    ChangePasswordRequest,
    LoginRequest,
    LoginResponse,
    Me,
    MfaSetupResponse,
    MfaVerifyRequest,
    MyOrganization,
    PasswordRequest,
    RecoveryCodesResponse,
    RegisterRequest,
    RoleScope,
    SessionInfo,
    TotpRequest,
)
from autopilot_server.authz import Role
from autopilot_server.db.context import set_organization, set_user
from autopilot_server.security import (
    BrowserMark,
    SecretBox,
    csrf_token,
    hash_password,
    matching_totp_step,
    needs_rehash,
    new_recovery_codes,
    password_problem,
    recovery_code_digest,
    totp_uri,
    verify_password,
)

router = APIRouter(prefix="/api/v1", tags=["authentication"])
# How long a browser keeps its own limit for failed sign-ins.
BROWSER_DAYS = 180


async def create_user(
    conn: AsyncConnection, email: str, password_hash: str, display_name: str
) -> UUID:
    try:
        async with conn.begin_nested():
            user_id: UUID = (
                await conn.execute(
                    text(
                        "INSERT INTO users (email, password_hash, display_name) "
                        "VALUES (:email, :hash, :name) RETURNING id"
                    ),
                    {"email": email, "hash": password_hash, "name": display_name},
                )
            ).scalar_one()
    except IntegrityError:
        raise ApiError(409, "email_taken", "An account with this email already exists.") from None
    return user_id


def check_new_password(password: str, email: str, display_name: str) -> None:
    detail = password_problem(password, email.split("@")[0], *display_name.split())
    if detail:
        raise ApiError(422, "weak_password", detail)


async def audit_for_user(
    conn: AsyncConnection, request: Request, user_id: UUID, event_type: str, **data: Any
) -> None:
    """Record an account event in the log of every organization the user belongs to."""
    await set_user(conn, user_id)
    organizations = await conn.scalars(
        # A fixed order prevents deadlocks between concurrent requests.
        text("SELECT DISTINCT org_id FROM role_assignments WHERE user_id = :u ORDER BY org_id"),
        {"u": user_id},
    )
    for org_id in organizations.all():
        await set_organization(conn, org_id)
        await audit.record(
            conn,
            actor_for(request, user_id),
            event_type,
            target_type="user",
            target_id=user_id,
            data=data,
        )


async def check_password(
    engine: AsyncEngine, request: Request, session: Session, given: str
) -> None:
    """Confirm the signed-in user's password. The caller must not hold a connection."""
    async with engine.begin() as conn:
        attempt = await throttle.begin_attempt(
            conn, "reauth", session.email, client_ip(request), throttle.REAUTH
        )
        stored = await conn.scalar(
            text("SELECT password_hash FROM users WHERE id = :id"), {"id": session.user_id}
        )
    if not await verify_password(stored, given):
        raise ApiError(403, "wrong_password", "That password is not correct.")
    async with engine.begin() as conn:
        await throttle.succeed(conn, attempt)


@router.post("/auth/register", status_code=201, dependencies=[Public])
async def register(
    body: RegisterRequest,
    request: Request,
    response: Response,
    settings: SettingsDep,
    engine: EngineDep,
) -> LoginResponse:
    if not settings.open_registration:
        raise ApiError(403, "registration_closed", "Ask your administrator for an invitation.")
    per_ip = settings.registrations_per_hour_per_ip
    async with engine.begin() as conn:
        await throttle.begin_attempt(
            conn,
            "register",
            client_ip(request),
            client_ip(request),
            throttle.Limits(per_ip, per_ip, minutes=60),
        )
    password = body.password.get_secret_value()
    check_new_password(password, body.email, body.display_name)
    password_hash = await hash_password(password)
    async with engine.begin() as conn:
        user_id = await create_user(conn, body.email, password_hash, body.display_name)
        await start_session(conn, request, response, settings, user_id)
    return LoginResponse(status="signed_in")


@router.post("/auth/login", dependencies=[Public])
async def login(
    body: LoginRequest,
    request: Request,
    response: Response,
    settings: SettingsDep,
    engine: EngineDep,
) -> LoginResponse:
    marks: BrowserMark = request.app.state.browser_mark
    browser = marks.browser(request.cookies.get(settings.browser_cookie, ""), body.email)
    async with engine.begin() as conn:
        attempt = await throttle.begin_attempt(
            conn,
            "device" if browser else "password",
            browser or body.email,
            client_ip(request),
            throttle.DEVICE if browser else throttle.PASSWORD,
        )
        user = (
            await conn.execute(
                text(
                    """
                    SELECT u.id, u.password_hash, u.status, m.enabled_at IS NOT NULL AS mfa
                    FROM users u LEFT JOIN user_mfa m ON m.user_id = u.id
                    WHERE u.email = :email
                    """
                ),
                {"email": body.email},
            )
        ).one_or_none()
    # The connection is released before hashing, which is deliberately slow.
    password = body.password.get_secret_value()
    correct = await verify_password(user.password_hash if user else None, password)
    if user is None or not correct or user.status != "active":
        raise ApiError(401, "invalid_credentials", "The email or password is not correct.")
    new_hash = await hash_password(password) if needs_rehash(user.password_hash) else None
    async with engine.begin() as conn:
        await throttle.succeed(conn, attempt)
        if new_hash:
            await conn.execute(
                text("UPDATE users SET password_hash = :hash WHERE id = :id"),
                {"hash": new_hash, "id": user.id},
            )
        await start_session(conn, request, response, settings, user.id, mfa_pending=user.mfa)
        if not user.mfa:
            await audit_for_user(conn, request, user.id, "user.signed_in", mfa=False)
    response.set_cookie(
        settings.browser_cookie,
        marks.issue(body.email, browser),
        max_age=BROWSER_DAYS * 86400,
        httponly=True,
        secure=settings.secure_cookies,
        samesite="lax",
        path="/",
    )
    return LoginResponse(status="mfa_required" if user.mfa else "signed_in")


async def use_second_factor(
    conn: AsyncConnection, box: SecretBox, user_id: UUID, body: MfaVerifyRequest
) -> bool:
    if body.recovery_code is not None:
        used = await conn.scalar(
            text(
                "UPDATE user_recovery_codes SET used_at = now() "
                "WHERE user_id = :u AND code_hash = :h AND used_at IS NULL RETURNING id"
            ),
            {"u": user_id, "h": recovery_code_digest(body.recovery_code)},
        )
        return used is not None
    sealed = await conn.scalar(
        text("SELECT secret_encrypted FROM user_mfa WHERE user_id = :u AND enabled_at IS NOT NULL"),
        {"u": user_id},
    )
    if sealed is None or body.code is None:
        return False
    return await use_totp(conn, box.open(sealed, user_id), user_id, body.code)


async def use_totp(conn: AsyncConnection, secret: str, user_id: UUID, code: str) -> bool:
    step = matching_totp_step(secret, code)
    if step is None:
        return False
    # Each code works once, even if two requests arrive together.
    used = await conn.scalar(
        text(
            "UPDATE user_mfa SET last_used_step = :step "
            "WHERE user_id = :u AND last_used_step < :step RETURNING user_id"
        ),
        {"step": step, "u": user_id},
    )
    return used is not None


async def begin_code_attempt(conn: AsyncConnection, request: Request, session: Session) -> UUID:
    """Call before any other change, because this commits."""
    attempt = await throttle.begin_attempt(
        conn, "mfa", str(session.user_id), client_ip(request), throttle.MFA
    )
    await conn.commit()
    await set_user(conn, session.user_id)
    return attempt


def wrong_code() -> ApiError:
    return ApiError(403, "wrong_code", "That code is not correct, or was already used.")


@router.post("/auth/mfa/verify")
async def verify_mfa(
    body: MfaVerifyRequest,
    request: Request,
    response: Response,
    settings: SettingsDep,
    box: SecretBoxDep,
    session: PendingSession,
    conn: Conn,
) -> LoginResponse:
    """Finish signing in with an authentication code or a recovery code."""
    attempt = await begin_code_attempt(conn, request, session)
    if not await use_second_factor(conn, box, session.user_id, body):
        raise wrong_code()
    await throttle.succeed(conn, attempt)
    await conn.execute(
        text("UPDATE sessions SET revoked_at = now() WHERE id = :id"), {"id": session.id}
    )
    await start_session(conn, request, response, settings, session.user_id, mfa_verified=True)
    await audit_for_user(
        conn,
        request,
        session.user_id,
        "user.signed_in",
        mfa=True,
        recovery_code=body.recovery_code is not None,
    )
    return LoginResponse(status="signed_in")


@router.post("/auth/logout", status_code=204)
async def logout(
    response: Response, settings: SettingsDep, session: CurrentSession, conn: Conn
) -> None:
    await conn.execute(
        text("UPDATE sessions SET revoked_at = now() WHERE id = :id"), {"id": session.id}
    )
    response.delete_cookie(
        settings.session_cookie, path="/", secure=settings.secure_cookies, httponly=True
    )


@router.post("/auth/reauthenticate", status_code=204)
async def reauthenticate(
    body: PasswordRequest, request: Request, engine: EngineDep, session: BriefSession
) -> None:
    await check_password(engine, request, session, body.password.get_secret_value())
    async with engine.begin() as conn:
        await conn.execute(
            text("UPDATE sessions SET reauthenticated_at = now() WHERE id = :id"),
            {"id": session.id},
        )


async def revoke_other_sessions(conn: AsyncConnection, session: Session) -> None:
    await conn.execute(
        text(
            "UPDATE sessions SET revoked_at = now() "
            "WHERE user_id = :u AND id <> :id AND revoked_at IS NULL"
        ),
        {"u": session.user_id, "id": session.id},
    )


@router.put("/me/password", status_code=204)
async def change_password(
    body: ChangePasswordRequest, request: Request, engine: EngineDep, session: BriefSession
) -> None:
    """Change the password and sign out everywhere else."""
    await check_password(engine, request, session, body.current_password.get_secret_value())
    password = body.new_password.get_secret_value()
    check_new_password(password, session.email, session.display_name)
    new_hash = await hash_password(password)
    async with engine.begin() as conn:
        await set_user(conn, session.user_id)
        await conn.execute(
            text("UPDATE users SET password_hash = :hash, updated_at = now() WHERE id = :id"),
            {"hash": new_hash, "id": session.user_id},
        )
        await revoke_other_sessions(conn, session)
        await audit_for_user(conn, request, session.user_id, "user.password_changed")


# --- Two-step verification ---


@router.post("/me/mfa/setup")
async def set_up_mfa(session: CurrentSession, conn: Conn, box: SecretBoxDep) -> MfaSetupResponse:
    """Create a secret. It has no effect until a code from it is confirmed."""
    session.require_recent_authentication()
    secret = pyotp.random_base32()
    stored = await conn.scalar(
        text(
            """
            INSERT INTO user_mfa (user_id, secret_encrypted) VALUES (:u, :sealed)
            ON CONFLICT (user_id) DO UPDATE SET secret_encrypted = excluded.secret_encrypted
                WHERE user_mfa.enabled_at IS NULL
            RETURNING user_id
            """
        ),
        {"u": session.user_id, "sealed": box.seal(secret, session.user_id)},
    )
    if stored is None:
        raise ApiError(409, "invalid_state", "Two-step verification is already on.")
    return MfaSetupResponse(secret=secret, otpauth_uri=totp_uri(secret, session.email))


async def replace_recovery_codes(conn: AsyncConnection, user_id: UUID) -> list[str]:
    codes = new_recovery_codes()
    await conn.execute(text("DELETE FROM user_recovery_codes WHERE user_id = :u"), {"u": user_id})
    await conn.execute(
        text("INSERT INTO user_recovery_codes (user_id, code_hash) VALUES (:u, :h)"),
        [{"u": user_id, "h": recovery_code_digest(code)} for code in codes],
    )
    return codes


@router.post("/me/mfa/enable")
async def enable_mfa(
    body: TotpRequest,
    request: Request,
    session: CurrentSession,
    conn: Conn,
    box: SecretBoxDep,
) -> RecoveryCodesResponse:
    session.require_recent_authentication()
    attempt = await begin_code_attempt(conn, request, session)
    sealed = await conn.scalar(
        text(
            "SELECT secret_encrypted FROM user_mfa "
            "WHERE user_id = :u AND enabled_at IS NULL FOR UPDATE"
        ),
        {"u": session.user_id},
    )
    if sealed is None:
        raise ApiError(409, "invalid_state", "Start the setup first.")
    if not await use_totp(conn, box.open(sealed, session.user_id), session.user_id, body.code):
        raise wrong_code()
    await throttle.succeed(conn, attempt)
    await conn.execute(
        text("UPDATE user_mfa SET enabled_at = now() WHERE user_id = :u"), {"u": session.user_id}
    )
    await conn.execute(
        text("UPDATE sessions SET mfa_verified_at = now() WHERE id = :id"), {"id": session.id}
    )
    # Other sessions never passed the second step.
    await revoke_other_sessions(conn, session)
    codes = await replace_recovery_codes(conn, session.user_id)
    await audit_for_user(conn, request, session.user_id, "user.mfa_enabled")
    return RecoveryCodesResponse(recovery_codes=codes)


@router.post("/me/mfa/recovery-codes")
async def regenerate_recovery_codes(
    request: Request, session: CurrentSession, conn: Conn
) -> RecoveryCodesResponse:
    session.require_recent_authentication()
    if not session.mfa_verified:
        raise ApiError(409, "invalid_state", "Turn on two-step verification first.")
    codes = await replace_recovery_codes(conn, session.user_id)
    await audit_for_user(conn, request, session.user_id, "user.recovery_codes_replaced")
    return RecoveryCodesResponse(recovery_codes=codes)


@router.post("/me/mfa/disable", status_code=204)
async def disable_mfa(request: Request, session: CurrentSession, conn: Conn) -> None:
    session.require_recent_authentication()
    is_admin = await conn.scalar(
        text(
            "SELECT EXISTS (SELECT FROM role_assignments WHERE user_id = :u AND role = 'org_admin')"
        ),
        {"u": session.user_id},
    )
    if is_admin or session.is_support:
        raise ApiError(409, "mfa_required_for_role", "Your role requires two-step verification.")
    await conn.execute(
        text("DELETE FROM user_recovery_codes WHERE user_id = :u"), {"u": session.user_id}
    )
    await conn.execute(text("DELETE FROM user_mfa WHERE user_id = :u"), {"u": session.user_id})
    # The flag must not outlive the second factor it stands for.
    await conn.execute(
        text("UPDATE sessions SET mfa_verified_at = NULL WHERE user_id = :u"),
        {"u": session.user_id},
    )
    await audit_for_user(conn, request, session.user_id, "user.mfa_disabled")


# --- Profile and sessions ---


@router.get("/me")
async def me(session: CurrentSession, conn: Conn) -> Me:
    rows = (
        await conn.execute(
            text(
                """
                SELECT o.id, o.name, o.slug, r.role, r.lab_id, g.expires_at AS support_expires_at
                FROM organizations o
                LEFT JOIN role_assignments r ON r.org_id = o.id AND r.user_id = :u
                LEFT JOIN LATERAL (
                    SELECT max(expires_at) AS expires_at FROM support_access_grants
                    WHERE org_id = o.id AND support_user_id = :u
                        AND status = 'approved' AND expires_at > now()
                ) g ON r.id IS NULL
                WHERE o.status = 'active' AND (r.id IS NOT NULL OR :is_support)
                ORDER BY o.name, o.id
                """
            ),
            {"u": session.user_id, "is_support": session.is_support},
        )
    ).all()
    organizations: dict[UUID, MyOrganization] = {}
    for row in rows:
        entry = organizations.setdefault(
            row.id,
            MyOrganization(
                id=row.id,
                name=row.name,
                slug=row.slug,
                roles=[],
                support_expires_at=row.support_expires_at,
                mfa_setup_required=row.role is None and not session.mfa_verified,
            ),
        )
        if row.role is not None:
            entry.roles.append(RoleScope(role=row.role, lab_id=row.lab_id))
            if row.role == Role.ORG_ADMIN and not session.mfa_verified:
                entry.mfa_setup_required = True
    return Me(
        id=session.user_id,
        email=session.email,
        display_name=session.display_name,
        is_support=session.is_support,
        # Signing in always demands the second step when it is on.
        mfa_enabled=session.mfa_verified,
        csrf_token=csrf_token(session.token),
        organizations=list(organizations.values()),
    )


@router.get("/me/sessions")
async def list_sessions(session: CurrentSession, conn: Conn) -> list[SessionInfo]:
    rows = await conn.execute(
        text(
            """
            SELECT id, id = :current AS current, created_at, last_seen_at, host(ip) AS ip,
                user_agent
            FROM sessions WHERE user_id = :u AND state = 'active' AND revoked_at IS NULL
                AND expires_at > now() AND last_seen_at > now() - interval '2 hours'
            ORDER BY last_seen_at DESC
            """
        ),
        {"u": session.user_id, "current": session.id},
    )
    return [SessionInfo(**row._mapping) for row in rows]


@router.delete("/me/sessions/{session_id}", status_code=204)
async def revoke_session(session_id: UUID, session: CurrentSession, conn: Conn) -> None:
    revoked = await conn.scalar(
        text(
            "UPDATE sessions SET revoked_at = now() "
            "WHERE id = :id AND user_id = :u AND revoked_at IS NULL RETURNING id"
        ),
        {"id": session_id, "u": session.user_id},
    )
    if revoked is None:
        raise not_found()


@router.post("/me/sessions/revoke-others", status_code=204)
async def sign_out_elsewhere(session: CurrentSession, conn: Conn) -> None:
    await revoke_other_sessions(conn, session)
