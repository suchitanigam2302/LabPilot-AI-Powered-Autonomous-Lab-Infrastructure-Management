"""Routes for our own MCP server only. Never exposed to the internet."""

import hmac
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field, SecretStr
from sqlalchemy import text

from autopilot_server.api.deps import Conn, SettingsDep
from autopilot_server.api.errors import ApiError
from autopilot_server.api.schemas import Request as Body
from autopilot_server.db.context import set_organization
from autopilot_server.tokens import SCOPES, AiToken, BadToken, TokenSigner, exchanged_expiry


def _require(request: Request, expected: SecretStr) -> None:
    scheme, _, secret = request.headers.get("authorization", "").partition(" ")
    known = expected.get_secret_value()
    if scheme.lower() != "bearer" or not hmac.compare_digest(secret.encode(), known.encode()):
        raise ApiError(401, "not_authenticated", "This route is for internal services.")


async def our_service(request: Request, settings: SettingsDep) -> None:
    _require(request, settings.mcp_service_secret)


async def our_worker(request: Request, settings: SettingsDep) -> None:
    # A separate secret: the MCP server must never create tokens.
    _require(request, settings.worker_service_secret)


router = APIRouter(prefix="/internal/v1", tags=["internal"], dependencies=[Depends(our_service)])
worker_router = APIRouter(
    prefix="/internal/v1", tags=["internal"], dependencies=[Depends(our_worker)]
)
DIAGNOSIS_TOKEN_MINUTES = 5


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
    expires_at = exchanged_expiry(session.expires_at)
    return ExchangeResponse(
        access_token=signer.issue(token, "autopilot-ai-api", expires_at),
        expires_in=max(0, int((expires_at - datetime.now(UTC)).total_seconds())),
    )


def invalid_token() -> ApiError:
    return ApiError(401, "invalid_token", "Create a new AI client session in the web app.")


class DiagnosisTokenRequest(Body):
    org_id: UUID


@worker_router.post("/diagnoses/{diagnosis_id}/mcp-token")
async def create_diagnosis_token(
    diagnosis_id: UUID, body: DiagnosisTokenRequest, request: Request, conn: Conn
) -> ExchangeResponse:
    """A token for one running diagnosis. It works for that computer only."""
    await set_organization(conn, body.org_id)
    row = (
        await conn.execute(
            text(
                """
                INSERT INTO mcp_sessions
                    (org_id, user_id, label, scopes, expires_at, diagnosis_id, computer_id)
                SELECT org_id, requested_by, 'AI diagnosis', :scopes,
                    now() + make_interval(mins => :minutes), id, computer_id
                FROM diagnoses WHERE id = :id AND status = 'running'
                ON CONFLICT (diagnosis_id) DO NOTHING
                RETURNING id, user_id, expires_at
                """
            ),
            {"id": diagnosis_id, "scopes": list(SCOPES), "minutes": DIAGNOSIS_TOKEN_MINUTES},
        )
    ).one_or_none()
    if row is None:
        # Unknown, not running, or it already has its one token.
        raise ApiError(409, "invalid_state", "This diagnosis cannot get a token.")
    signer: TokenSigner = request.app.state.token_signer
    token = AiToken(row.id, body.org_id, row.user_id, frozenset(SCOPES))
    return ExchangeResponse(
        access_token=signer.issue(token, "autopilot-mcp", row.expires_at),
        expires_in=DIAGNOSIS_TOKEN_MINUTES * 60,
    )


@dataclass(frozen=True)
class AiSession:
    expires_at: datetime
    # Set when the session belongs to one AI diagnosis.
    computer_id: UUID | None


async def active_session(conn: Conn, token: AiToken) -> AiSession:
    """The token's session. Refuses one that was revoked or has ended."""
    await set_organization(conn, token.org_id)
    row = (
        await conn.execute(
            text(
                """
                SELECT s.expires_at, s.scopes, s.computer_id
                FROM mcp_sessions s JOIN users u ON u.id = s.user_id
                WHERE s.id = :id AND s.user_id = :user AND s.revoked_at IS NULL
                    AND s.expires_at > now() AND u.status = 'active'
                    -- Stopping a diagnosis also stops its token.
                    AND (s.diagnosis_id IS NULL OR EXISTS (SELECT FROM diagnoses d
                        WHERE d.id = s.diagnosis_id AND d.status = 'running'))
                """
            ),
            {"id": token.session_id, "user": token.user_id},
        )
    ).one_or_none()
    if row is None or not token.scopes <= set(row.scopes):
        raise invalid_token()
    return AiSession(row.expires_at, row.computer_id)
