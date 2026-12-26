"""The only way out of this server: the narrow AI API.

It holds no database login, no signing key and no route that approves or runs
an action.
"""

import time
from typing import Any

import httpx
import jwt
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.provider import AccessToken
from pydantic import TypeAdapter

from autopilot_mcp.config import Settings

KEYS_SECONDS = 3600
KEYS_RETRY_SECONDS = 10
TIMEOUT_SECONDS = 10

# What an AI client is told. Never the API's own text, an address or a stack trace.
PROBLEMS = {
    "not_found": "This does not exist, or this client may not see it. Do not try again.",
    "ai_disabled": "The organization turned AI clients off. Stop and tell the person.",
    "monitoring_disabled": "The organization turned monitoring off. Stop and tell the person.",
    "maintenance_disabled": "The organization has not turned this action on.",
    "executor_not_installed": "This computer has monitoring only and accepts no actions.",
    "action_not_supported": "This computer does not accept this action.",
    "invalid_params": "The action or one of its values is not allowed. "
    "Use list_available_actions to see what is.",
    "validation_failed": "An argument is not valid.",
    "proposal_limit_reached": "Three proposals already wait for a person. Do not propose more.",
    "permission_denied": "The person behind this client may not do this.",
    "insufficient_scope": "This client was not given access to this.",
    "invalid_token": "The session has ended. A person must create a new one in the web app.",
    "mfa_setup_required": "The person must set up two-step verification first.",
    "rate_limited": "Too many calls. Wait a minute.",
}


class ApiProblem(Exception):
    """An expected failure, safe to show to the AI."""

    def __init__(self, code: str) -> None:
        self.code = code if code in PROBLEMS else "temporarily_unavailable"
        message = PROBLEMS.get(code, "The platform did not answer. Try once more later.")
        super().__init__(f"{self.code}: {message}")


class Api:
    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None):
        self._secret = settings.mcp_service_secret.get_secret_value()
        self._http = httpx.AsyncClient(
            base_url=str(settings.api_url),
            transport=transport,
            timeout=TIMEOUT_SECONDS,
            follow_redirects=False,
            # Proxy settings from the environment could send tokens elsewhere.
            trust_env=False,
        )
        self._keys: dict[str, jwt.PyJWK] = {}
        self._keys_at = float("-inf")

    async def _key(self, key_id: str) -> jwt.PyJWK | None:
        age = time.monotonic() - self._keys_at
        # An unknown key may be new. Ask again, but not for every forged token.
        if age > KEYS_SECONDS or (key_id not in self._keys and age > KEYS_RETRY_SECONDS):
            self._keys_at = time.monotonic()
            response = await self._http.get(
                "/internal/v1/jwks.json", headers={"Authorization": f"Bearer {self._secret}"}
            )
            response.raise_for_status()
            self._keys = {
                k.key_id: k for k in jwt.PyJWKSet.from_dict(response.json()).keys if k.key_id
            }
        return self._keys.get(key_id)

    async def verify_token(self, token: str) -> AccessToken | None:
        """Check the client's token, then swap it for one that the AI API accepts.

        The swap also asks whether the session still exists, so a revoked one
        stops working at its next request.
        """
        try:
            key = await self._key(str(jwt.get_unverified_header(token).get("kid")))
            if key is None:
                return None
            claims = jwt.decode(
                token,
                key,
                algorithms=["EdDSA"],
                audience="autopilot-mcp",
                issuer="autopilot-api",
                options={"require": ["exp", "iat", "sub", "sid", "org_id", "scope"]},
            )
        except jwt.InvalidTokenError:
            return None
        response = await self._http.post(
            "/internal/v1/token-exchange",
            json={"subject_token": token},
            headers={"Authorization": f"Bearer {self._secret}"},
        )
        if response.status_code == 401:
            return None
        response.raise_for_status()
        return AccessToken(
            token=token,
            client_id=str(claims["sid"]),
            scopes=str(claims["scope"]).split(),
            expires_at=claims["exp"],
            subject=str(claims["sub"]),
            claims={"iss": claims["iss"], "api_token": response.json()["access_token"]},
        )

    async def call[Result](
        self, method: str, path: str, reply: type[Result], **options: Any
    ) -> Result:
        """Call the AI API as the client of the current request."""
        access = get_access_token()
        if access is None or not access.claims:
            raise ApiProblem("invalid_token")
        try:
            response = await self._http.request(
                method,
                f"/ai/v1{path}",
                headers={"Authorization": f"Bearer {access.claims['api_token']}"},
                **options,
            )
            if response.is_success:
                # Also refuses any field that the shared contract does not name.
                return TypeAdapter(reply).validate_python(response.json())
            code = response.json().get("code", "")
        except (httpx.HTTPError, ValueError):
            raise ApiProblem("temporarily_unavailable") from None
        raise ApiProblem(str(code))
