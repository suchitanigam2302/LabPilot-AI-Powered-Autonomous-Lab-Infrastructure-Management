"""Settings fixed at installation: whom this computer obeys, and what it may do."""

import base64
import hashlib
import os
import sys
from pathlib import Path
from uuid import UUID

from autopilot_action_catalog import CATALOG
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from pydantic import BaseModel, ConfigDict, field_validator


def default_state() -> Path:
    if sys.platform == "win32":
        base = os.environ.get("ProgramFiles", r"C:\Program Files")
        return Path(base) / "AILabAutopilotExecutor" / "state"
    return Path("/var/lib/autopilot-executor")


def decode_key(value: str) -> bytes:
    raw = base64.b64decode(value, validate=True)
    if len(raw) != 32:
        raise ValueError("The dispatcher key must be 32 bytes in base64.")
    return raw


def key_id(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()[:16]


class Config(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    org_id: UUID
    computer_id: UUID
    # More than one only while the dispatcher changes its key.
    dispatcher_keys: list[str]
    # The local policy: the server cannot widen it.
    allowed_actions: list[str]

    @field_validator("dispatcher_keys")
    @classmethod
    def usable(cls, keys: list[str]) -> list[str]:
        if not keys:
            raise ValueError("At least one dispatcher key is needed.")
        for key in keys:
            decode_key(key)
        return keys

    @field_validator("allowed_actions")
    @classmethod
    def known(cls, keys: list[str]) -> list[str]:
        if unknown := set(keys) - set(CATALOG):
            raise ValueError(f"Unknown actions: {', '.join(sorted(unknown))}")
        return keys

    def public_keys(self) -> dict[str, Ed25519PublicKey]:
        raw_keys = [decode_key(key) for key in self.dispatcher_keys]
        return {key_id(raw): Ed25519PublicKey.from_public_bytes(raw) for raw in raw_keys}

    @staticmethod
    def path(state: Path) -> Path:
        return state / "config.json"

    @classmethod
    def load(cls, state: Path) -> "Config":
        path = cls.path(state)
        if sys.platform != "win32":
            # Whoever can edit these files decides what runs as root.
            for item in (state, path):
                info = item.lstat()
                if info.st_uid != os.geteuid() or info.st_mode & 0o022:
                    raise PermissionError(f"Only the executor's account may change {item}.")
        return cls.model_validate_json(path.read_text(encoding="utf-8"))
