"""Remembers every command, so none can ever run twice."""

import json
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from autopilot_contracts import CommandState

KEEP_SECONDS = 90 * 86400


@dataclass(frozen=True)
class Entry:
    command_id: str
    status: CommandState
    code: str
    metrics: dict[str, int]
    # Set while waiting for a restart: this boot's marker, and when to give up.
    boot: str | None
    deadline: float | None


class Journal:
    def __init__(self, state: Path) -> None:
        # A damaged journal stops the executor. Starting empty could allow a replay.
        self._db = sqlite3.connect(state / "journal.sqlite3", isolation_level=None)
        self._db.execute("PRAGMA synchronous = FULL")
        self._db.execute(
            """
            CREATE TABLE IF NOT EXISTS commands (
                command_id TEXT PRIMARY KEY, action_key TEXT NOT NULL, status TEXT NOT NULL,
                code TEXT NOT NULL, metrics TEXT NOT NULL DEFAULT '{}', boot TEXT, deadline REAL,
                at REAL NOT NULL
            )
            """
        )

    def begin(
        self, command_id: str, action_key: str, status: CommandState = "accepted", code: str = "ok"
    ) -> bool:
        """Record a command before acting on it. Returns False if it was seen before."""
        try:
            self._db.execute(
                "INSERT INTO commands (command_id, action_key, status, code, at) "
                "VALUES (?, ?, ?, ?, ?)",
                (command_id, action_key, status, code, time.time()),
            )
        except sqlite3.IntegrityError:
            return False
        return True

    def await_restart(self, command_id: str, boot: str, deadline: float) -> None:
        self._db.execute(
            "UPDATE commands SET boot = ?, deadline = ? WHERE command_id = ?",
            (boot, deadline, command_id),
        )

    def finish(
        self, command_id: str, status: CommandState, code: str, metrics: dict[str, int]
    ) -> None:
        self._db.execute(
            "UPDATE commands SET status = ?, code = ?, metrics = ?, boot = NULL, deadline = NULL "
            "WHERE command_id = ?",
            (status, code, json.dumps(metrics), command_id),
        )

    def _read(self, where: str, *values: Any) -> list[Entry]:
        rows = self._db.execute(
            "SELECT command_id, status, code, metrics, boot, deadline FROM commands "  # noqa: S608 - `where` is fixed text
            "WHERE " + where,
            values,
        )
        return [Entry(r[0], r[1], r[2], json.loads(r[3]), r[4], r[5]) for r in rows]

    def get(self, command_id: str) -> Entry | None:
        found = self._read("command_id = ?", command_id)
        return found[0] if found else None

    def unfinished(self) -> list[Entry]:
        return self._read("status = 'accepted'")

    def prune(self) -> None:
        # Far longer than any envelope lives, so forgetting cannot allow a replay.
        self._db.execute("DELETE FROM commands WHERE at < ?", (time.time() - KEEP_SECONDS,))

    def close(self) -> None:
        self._db.close()
