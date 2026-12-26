"""Passes signed commands to the separate maintenance program, if it is installed.

The agent cannot read, change or create commands. It moves files and reports
what the maintenance program wrote.
"""

import logging
import os
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from uuid import UUID

from autopilot_contracts import Command, CommandEvent, ExecutorStatus
from autopilot_contracts.exchange import (
    COMMAND_SUFFIX,
    EVENT_SUFFIX,
    INBOX,
    OUTBOX,
    STATUS_FILE,
    STATUS_SECONDS,
)

log = logging.getLogger("autopilot_agent")
MAX_FILE_BYTES = 16 * 1024


class Exchange:
    def __init__(self, folder: Path) -> None:
        self._inbox = folder / INBOX
        self._outbox = folder / OUTBOX

    def status(self) -> ExecutorStatus | None:
        path = self._outbox / STATUS_FILE
        try:
            if time.time() - path.stat().st_mtime > 3 * STATUS_SECONDS:
                return None  # Installed but not running.
            return ExecutorStatus.model_validate_json(self._read(path))
        except (OSError, ValueError):
            return None

    def deliver(self, command: Command) -> None:
        name = f"{command.command_id}{COMMAND_SUFFIX}"
        temporary = self._inbox / f".{name}.tmp"
        try:
            temporary.write_text(command.envelope, encoding="ascii")
            if sys.platform != "win32":
                temporary.chmod(0o600)
            os.replace(temporary, self._inbox / name)
        except (OSError, ValueError) as error:
            # The server offers the command again until it expires.
            log.error("cannot pass on a command: %s", type(error).__name__)

    def events(self) -> Iterator[tuple[UUID, CommandEvent]]:
        for path in sorted(self._outbox.glob(f"*{EVENT_SUFFIX}")):
            if path.name == STATUS_FILE:
                continue
            try:
                yield UUID(path.stem), CommandEvent.model_validate_json(self._read(path))
            except (OSError, ValueError):
                continue

    @staticmethod
    def _read(path: Path) -> bytes:
        with path.open("rb") as file:
            return file.read(MAX_FILE_BYTES)
