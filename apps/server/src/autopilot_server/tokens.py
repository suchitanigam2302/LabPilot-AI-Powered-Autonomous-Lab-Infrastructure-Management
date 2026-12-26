"""Tokens of AI clients.

A person creates a session in the web app and gives its token to one AI client.
The MCP server exchanges that token, for each request, for a short one that only
the AI API accepts. So the MCP server never passes on what a client sent it.
"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, get_args
from uuid import UUID, uuid4

import jwt

from autopilot_server.security import key_id, signing_key

ISSUER = "autopilot-api"
Audience = Literal["autopilot-mcp", "autopilot-ai-api"]
EXCHANGED_SECONDS = 300
Scope = Literal["computers:read", "metrics:read", "actions:read", "actions:propose"]
SCOPES: tuple[Scope, ...] = get_args(Scope)


class BadToken(Exception):
    pass


@dataclass(frozen=True)
class AiToken:
    session_id: UUID
    org_id: UUID
    user_id: UUID
    scopes: frozenset[str]


class TokenSigner:
    def __init__(self, secret: str) -> None:
        self._key = signing_key(secret, "ai-token-v1")
        self._public = self._key.public_key()
        self.key_id = key_id(self._public)

    def jwks(self) -> dict[str, Any]:
        jwk = jwt.algorithms.OKPAlgorithm.to_jwk(self._public, as_dict=True)
        return {"keys": [{**jwk, "kid": self.key_id, "alg": "EdDSA", "use": "sig"}]}

    def issue(self, token: AiToken, audience: Audience, expires_at: datetime) -> str:
        claims = {
            "iss": ISSUER,
            "aud": audience,
            "sub": str(token.user_id),
            "org_id": str(token.org_id),
            "sid": str(token.session_id),
            "scope": " ".join(sorted(token.scopes)),
            "iat": datetime.now(UTC),
            "exp": expires_at,
            "jti": str(uuid4()),
        }
        return jwt.encode(claims, self._key, algorithm="EdDSA", headers={"kid": self.key_id})

    def verify(self, raw: str, audience: Audience) -> AiToken:
        try:
            claims = jwt.decode(
                raw,
                self._public,
                algorithms=["EdDSA"],
                audience=audience,
                issuer=ISSUER,
                options={"require": ["exp", "iat", "sub", "sid", "org_id", "scope"]},
            )
            return AiToken(
                UUID(claims["sid"]),
                UUID(claims["org_id"]),
                UUID(claims["sub"]),
                frozenset(claims["scope"].split()) & frozenset(SCOPES),
            )
        except (jwt.InvalidTokenError, ValueError, AttributeError, TypeError) as error:
            raise BadToken from error


def exchanged_expiry(session_ends: datetime) -> datetime:
    return min(session_ends, datetime.now(UTC) + timedelta(seconds=EXCHANGED_SECONDS))
