"""Creates the signed envelope that an executor accepts."""

import base64
from datetime import datetime
from typing import Any
from uuid import UUID

import jwt
from autopilot_contracts import ENVELOPE_TYPE, CommandClaims

from autopilot_server.security import key_id, signing_key


class CommandSigner:
    def __init__(self, secret: str) -> None:
        self._key = signing_key(secret, "command-signing-v1")
        self._public = self._key.public_key()
        self.key_id = key_id(self._public)

    @property
    def public_key(self) -> str:
        """What an administrator pins on each computer when installing the executor."""
        return base64.b64encode(self._public.public_bytes_raw()).decode()

    def sign(
        self,
        *,
        command_id: UUID,
        action_request_id: UUID,
        org_id: UUID,
        computer_id: UUID,
        action_key: str,
        action_version: int,
        params: dict[str, Any],
        issued_at: datetime,
        expires_at: datetime,
    ) -> str:
        claims = CommandClaims(
            iss="autopilot-dispatcher",
            aud="autopilot-executor",
            command_id=command_id,
            action_request_id=action_request_id,
            org_id=org_id,
            computer_id=computer_id,
            action_key=action_key,
            action_version=action_version,
            params=params,
            iat=int(issued_at.timestamp()),
            exp=int(expires_at.timestamp()),
        )
        return jwt.encode(
            claims.model_dump(mode="json"),
            self._key,
            algorithm="EdDSA",
            headers={"typ": ENVELOPE_TYPE, "kid": self.key_id},
        )
