"""Decides whether a command may run. Every check happens on this computer."""

from collections.abc import Mapping
from typing import Any

import jwt
from autopilot_action_catalog import CATALOG, Action, validate_params
from autopilot_contracts import ENVELOPE_SECONDS, ENVELOPE_TYPE, CommandClaims
from pydantic import ValidationError

from autopilot_executor.config import Config

CLOCK_TOLERANCE_SECONDS = 60


class Refused(Exception):
    """The command must not run. `authentic` is set once the signature was valid."""

    def __init__(self, code: str, authentic: CommandClaims | None = None) -> None:
        super().__init__(code)
        self.code = code
        self.authentic = authentic


def _authenticate(token: str, config: Config) -> CommandClaims:
    try:
        header = jwt.get_unverified_header(token)
        key = config.public_keys().get(str(header.get("kid")))
        if key is None or header.get("typ") != ENVELOPE_TYPE:
            raise Refused("bad_signature")
        # The algorithm is fixed here and never taken from the message.
        raw: Mapping[str, Any] = jwt.decode(
            token,
            key,
            algorithms=["EdDSA"],
            audience="autopilot-executor",
            issuer="autopilot-dispatcher",
            # Times are checked below, to tell an old command from a wrong clock.
            options={"verify_exp": False, "verify_iat": False, "verify_nbf": False},
        )
        return CommandClaims.model_validate(raw)
    except (jwt.InvalidTokenError, ValidationError):
        raise Refused("bad_signature") from None


def verify(token: str, config: Config, now: float) -> tuple[CommandClaims, Action, dict[str, Any]]:
    """Return a command that may run, or raise Refused."""
    claims = _authenticate(token, config)

    def refuse(code: str) -> Refused:
        return Refused(code, claims)

    if (claims.org_id, claims.computer_id) != (config.org_id, config.computer_id):
        raise refuse("wrong_computer")
    if claims.iat > now + CLOCK_TOLERANCE_SECONDS:
        raise refuse("clock_wrong")
    if claims.exp <= now or not 0 < claims.exp - claims.iat <= ENVELOPE_SECONDS:
        raise refuse("expired")
    action = CATALOG.get(claims.action_key)
    if action is None or action.version != claims.action_version:
        raise refuse("unknown_action")
    if action.key not in config.allowed_actions:
        raise refuse("blocked_by_policy")
    try:
        params = validate_params(action, claims.params)
    except ValidationError:
        raise refuse("invalid_params") from None
    return claims, action, params
