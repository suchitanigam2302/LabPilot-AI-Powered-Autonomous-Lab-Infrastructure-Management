"""Routes for our own MCP server only. Never exposed to the internet."""

import hmac
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import text

from autopilot_server.api.deps import Conn, SettingsDep
from autopilot_server.api.errors import ApiError
from autopilot_server.api.schemas import Request as Body
from autopilot_server.db.context import set_organization
from autopilot_server.tokens import AiToken, BadToken, TokenSigner, exchanged_expiry


async def our_service(request: Request, settings: SettingsDep) -> None:
    scheme, _, secret = request.headers.get("authorization", "").partition(" ")
    expected = settings.mcp_service_secret.get_secret_value()
    if scheme.lower() != "bearer" or not hmac.compare_digest(secret.encode(), expected.encode()):
        raise ApiError(401, "not_authenticated", "This route is for internal services.")


router = APIRouter(prefix="/internal/v1", tags=["internal"], dependencies=[Depends(our_service)])


class ExchangeRequest(Body):
    subject_token: Annotated[str, Field(max_length=4096)]


class ExchangeResponse(BaseModel):
    access_token: str
    expires_in: int


@router.get("/jwks.json")
async def jwks(request: Request) -> dict[str, Any]:
    """The public key that verifies AI clients' tokens."""
    signer: TokenSigner = request.app.state.token_signer
    return signer.jwks()


@router.post("/token-exchange")
async def exchange_token(body: ExchangeRequest, request: Request, conn: Conn) -> ExchangeResponse:
    """Swap an AI client's token for a short one that only the AI API accepts."""
    signer: TokenSigner = request.app.state.token_signer
    try:
        token = signer.verify(body.subject_token, "autopilot-mcp")
    except BadToken:
        raise invalid_token() from None
    session = await active_session(conn, token)
    expires_at = exchanged_expiry(session)
    return ExchangeResponse(
        access_token=signer.issue(token, "autopilot-ai-api", expires_at),
        expires_in=max(0, int((expires_at - datetime.now(UTC)).total_seconds())),
    )


def invalid_token() -> ApiError:
    return ApiError(401, "invalid_token", "Create a new AI client session in the web app.")


async def active_session(conn: Conn, token: AiToken) -> datetime:
    """When the token's session ends. Refuses one that was revoked or has ended."""
    await set_organization(conn, token.org_id)
    row = (
        await conn.execute(
            text(
                """
                SELECT s.expires_at, s.scopes FROM mcp_sessions s JOIN users u ON u.id = s.user_id
                WHERE s.id = :id AND s.user_id = :user AND s.revoked_at IS NULL
                    AND s.expires_at > now() AND u.status = 'active'
                """
            ),
            {"id": token.session_id, "user": token.user_id},
        )
    ).one_or_none()
    if row is None or not token.scopes <= set(row.scopes):
        raise invalid_token()
    expires_at: datetime = row.expires_at
    return expires_at
