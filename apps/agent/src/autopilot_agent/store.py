"""Files the agent keeps: its credential, and samples waiting to be sent."""

import json
import os
import sqlite3
import sys
import time
from pathlib import Path

from autopilot_contracts import MAX_SAMPLE_AGE_HOURS, Sample
from pydantic import BaseModel

MAX_BUFFERED = MAX_SAMPLE_AGE_HOURS * 60


def default_folder() -> Path:
    if sys.platform == "win32":
        return Path(os.environ.get("ProgramData", r"C:\ProgramData")) / "AILabAutopilot"
    return Path("/var/lib/autopilot-agent")


def prepare_folder(folder: Path) -> None:
    # 0o700 limits the folder to this account on Linux, and on Windows from Python 3.12.4.
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    if sys.platform != "win32" and folder.stat().st_mode & 0o077:
        raise PermissionError(f"Other accounts can open {folder}. Run: chmod 700 {folder}")


class Identity(BaseModel):
    server_url: str
    computer_id: str
    credential: str
    # Read by the executor's installer. Missing in enrollments made before Phase 3.
    org_id: str | None = None

    @staticmethod
    def path(folder: Path) -> Path:
        return folder / "identity.json"

    def save(self, folder: Path) -> None:
        temporary = folder / "identity.tmp"
        temporary.unlink(missing_ok=True)
        handle = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(handle, "w", encoding="utf-8") as file:
            file.write(self.model_dump_json())
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, self.path(folder))

    @classmethod
    def load(cls, folder: Path) -> "Identity | None":
        try:
            return cls.model_validate_json(cls.path(folder).read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None


class Settings(BaseModel):
    """The last instructions from the server, kept for starts without a network."""

    # Nothing is collected until the server has said that monitoring is on.
    monitoring_enabled: bool = False
    heartbeat_seconds: int = 30
    snapshot_seconds: int = 300
    process_keys: list[str] = []


class Buffer:
    """Samples stay here until the server confirms them."""

    def __init__(self, folder: Path) -> None:
        path = folder / "buffer.sqlite3"
        try:
            self._db = self._open(path)
        except sqlite3.DatabaseError:
            # Damaged, for example by a power cut. Losing it beats never starting.
            path.unlink()
            self._db = self._open(path)

    @staticmethod
    def _open(path: Path) -> sqlite3.Connection:
        db = sqlite3.connect(path, isolation_level=None)
        try:
            db.execute("PRAGMA secure_delete = ON")
            db.execute("CREATE TABLE IF NOT EXISTS samples (ts TEXT PRIMARY KEY, body TEXT)")
            db.execute("CREATE TABLE IF NOT EXISTS settings (id INTEGER PRIMARY KEY, body TEXT)")
            db.execute("CREATE TABLE IF NOT EXISTS reported (event TEXT PRIMARY KEY, at INTEGER)")
        except sqlite3.DatabaseError:
            db.close()
            raise
        return db

    def add(self, sample: Sample) -> None:
        self._db.execute(
            "INSERT OR IGNORE INTO samples VALUES (?, ?)",
            (sample.ts.isoformat(), sample.model_dump_json()),
        )
        self._db.execute(
            "DELETE FROM samples WHERE ts NOT IN (SELECT ts FROM samples ORDER BY ts DESC LIMIT ?)",
            (MAX_BUFFERED,),
        )

    def oldest(self, limit: int) -> list[tuple[str, dict[str, object]]]:
        rows = self._db.execute("SELECT ts, body FROM samples ORDER BY ts LIMIT ?", (limit,))
        return [(ts, json.loads(body)) for ts, body in rows]

    def remove(self, keys: list[str]) -> None:
        self._db.executemany("DELETE FROM samples WHERE ts = ?", [(key,) for key in keys])

    def clear(self) -> None:
        self._db.execute("DELETE FROM samples")

    def __len__(self) -> int:
        count: int = self._db.execute("SELECT count(*) FROM samples").fetchone()[0]
        return count

    def load_settings(self) -> Settings:
        row = self._db.execute("SELECT body FROM settings WHERE id = 1").fetchone()
        return Settings.model_validate_json(row[0]) if row else Settings()

    def save_settings(self, settings: Settings) -> None:
        self._db.execute(
            "INSERT OR REPLACE INTO settings VALUES (1, ?)", (settings.model_dump_json(),)
        )

    def was_reported(self, event: str) -> bool:
        found = self._db.execute("SELECT 1 FROM reported WHERE event = ?", (event,))
        return found.fetchone() is not None

    def mark_reported(self, event: str) -> None:
        now = int(time.time())
        self._db.execute("INSERT OR REPLACE INTO reported VALUES (?, ?)", (event, now))
        self._db.execute("DELETE FROM reported WHERE at < ?", (now - 30 * 86400,))

    def close(self) -> None:
        self._db.close()
