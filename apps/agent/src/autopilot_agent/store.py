"""Files the agent keeps: its credential, and samples waiting to be sent."""

import json
import logging
import os
import sqlite3
import sys
import time
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path

from autopilot_contracts import MAX_SAMPLE_AGE_HOURS, Sample
from pydantic import BaseModel

from autopilot_agent.hardware import Hardware

log = logging.getLogger("autopilot_agent")

MAX_BUFFERED = MAX_SAMPLE_AGE_HOURS * 60


def default_folder() -> Path:
    if sys.platform == "win32":
        # Unlike ProgramData, ordinary users cannot prepare a folder here.
        programs = Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
        return programs / "AILabAutopilot" / "data"
    return Path("/var/lib/autopilot-agent")


def prepare_folder(folder: Path) -> None:
    # 0o700 limits the folder to this account on Linux, and on Windows from Python 3.12.4.
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    if sys.platform != "win32" and folder.stat().st_mode & 0o077:
        raise PermissionError(f"Other accounts can open {folder}. Run: chmod 700 {folder}")


def write_private(path: Path, content: str) -> None:
    """Replace a file in one step. Only its folder's owner can read it."""
    temporary = path.with_suffix(".tmp")
    temporary.unlink(missing_ok=True)
    handle = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(handle, "w", encoding="utf-8") as file:
        if sys.platform != "win32" and os.geteuid() == 0:
            # Written by an administrator for the agent, which has its own account.
            owner = path.parent.stat()
            os.fchown(file.fileno(), owner.st_uid, owner.st_gid)
        file.write(content)
        file.flush()
        os.fsync(file.fileno())
    os.replace(temporary, path)


class Identity(BaseModel):
    server_url: str
    computer_id: str
    credential: str
    # Read by the executor's installer. Missing in enrollments made before Phase 3.
    org_id: str | None = None
    # Linux only: the fingerprint of the enrollment, and what it was enrolled on.
    fingerprint: str | None = None
    hardware: Hardware | None = None

    @staticmethod
    def path(folder: Path) -> Path:
        return folder / "identity.json"

    def save(self, folder: Path) -> None:
        write_private(self.path(folder), self.model_dump_json())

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
    """Samples stay here until the server confirms them.

    Memory holds the working copy and the file only a backup of it. So a full or
    broken drive, which the agent must be able to report, never stops the agent.
    """

    def __init__(self, folder: Path) -> None:
        self._path = folder / "buffer.sqlite3"
        self._db: sqlite3.Connection | None = None
        # Whether the file has everything that memory has.
        self._saved = True
        self._samples: dict[str, str] = {}
        self._settings: Settings | None = None
        self._reported: dict[str, int] = {}
        # The file is read once. Later, memory is right and the file may be out of date.
        self._loaded = False
        try:
            self._connect()
        except (sqlite3.Error, OSError) as error:
            self._keep_in_memory(error)

    def _connect(self) -> sqlite3.Connection:
        if self._db:
            return self._db
        try:
            db = self._open()
        except sqlite3.OperationalError:
            raise  # For example a full drive. The file itself may be fine.
        except (sqlite3.DatabaseError, ValueError):
            # Damaged, for example by a power cut. Losing it beats never starting.
            self._delete_file()
            db = self._open()
        self._db = db
        return db

    def _open(self) -> sqlite3.Connection:
        db = sqlite3.connect(self._path, isolation_level=None)
        try:
            db.execute("PRAGMA secure_delete = ON")
            db.execute("CREATE TABLE IF NOT EXISTS samples (ts TEXT PRIMARY KEY, body TEXT)")
            db.execute("CREATE TABLE IF NOT EXISTS settings (id INTEGER PRIMARY KEY, body TEXT)")
            db.execute("CREATE TABLE IF NOT EXISTS reported (event TEXT PRIMARY KEY, at INTEGER)")
            samples = dict(db.execute("SELECT ts, body FROM samples"))
            settings = db.execute("SELECT body FROM settings WHERE id = 1").fetchone()
            reported = dict(db.execute("SELECT event, at FROM reported"))
            stored = Settings.model_validate_json(settings[0]) if settings else None
        except (sqlite3.Error, ValueError):
            db.close()
            raise
        if not self._loaded:
            self._samples = samples | self._samples
            self._settings = self._settings or stored
            self._reported = reported | self._reported
            self._loaded = True
        return db

    def _delete_file(self) -> None:
        if self._db:
            self._db.close()
            self._db = None
        for name in (self._path, self._path.with_name(self._path.name + "-journal")):
            name.unlink(missing_ok=True)

    def _keep_in_memory(self, error: Exception) -> None:
        if self._saved:
            log.warning("cannot save readings, keeping them in memory: %s", error)
        self._saved = False

    def _save(self, sql: str, rows: list[tuple[object, ...]]) -> None:
        """Apply a change to the file too, or bring the whole file up to date."""
        try:
            if self._saved and self._db:
                self._write(self._db, [(sql, rows)])
                return
            db = self._connect()
            settings = [(self._settings.model_dump_json(),)] if self._settings else []
            self._write(
                db,
                [
                    ("DELETE FROM samples", [()]),
                    ("DELETE FROM settings", [()]),
                    ("DELETE FROM reported", [()]),
                    ("INSERT INTO samples VALUES (?, ?)", list(self._samples.items())),
                    ("INSERT INTO settings VALUES (1, ?)", settings),
                    ("INSERT INTO reported VALUES (?, ?)", list(self._reported.items())),
                ],
            )
            self._saved = True
            log.info("readings are saved again")
        except (sqlite3.Error, OSError) as error:
            self._keep_in_memory(error)
            if isinstance(error, sqlite3.DatabaseError) and not isinstance(
                error, sqlite3.OperationalError
            ):
                self._try_to_delete_file()  # Damaged. The next change writes a new one.

    @staticmethod
    def _write(
        db: sqlite3.Connection, changes: Sequence[tuple[str, Sequence[tuple[object, ...]]]]
    ) -> None:
        try:
            db.execute("BEGIN")
            for sql, rows in changes:
                db.executemany(sql, rows)
            db.execute("COMMIT")
        except sqlite3.Error:
            if db.in_transaction:
                db.execute("ROLLBACK")
            raise

    def _try_to_delete_file(self) -> None:
        try:
            self._delete_file()
        except OSError as error:
            log.error("cannot delete saved readings: %s", type(error).__name__)

    def add(self, sample: Sample) -> None:
        key, body = sample.ts.isoformat(), sample.model_dump_json()
        if key in self._samples:
            return
        self._samples[key] = body
        self._save("INSERT INTO samples VALUES (?, ?)", [(key, body)])
        self.remove(sorted(self._samples)[:-MAX_BUFFERED])

    def oldest(self, limit: int) -> list[tuple[str, dict[str, object]]]:
        return [(ts, json.loads(self._samples[ts])) for ts in sorted(self._samples)[:limit]]

    def remove(self, keys: list[str]) -> None:
        if not keys:
            return
        for key in keys:
            self._samples.pop(key, None)
        self._save("DELETE FROM samples WHERE ts = ?", [(key,) for key in keys])

    def forget_before(self, moment: datetime) -> None:
        self.remove([ts for ts in self._samples if datetime.fromisoformat(ts) < moment])

    def clear(self) -> None:
        """Delete every reading. If the file cannot be changed, delete the file."""
        self._samples.clear()
        self._loaded = True
        if self._saved:
            self._save("DELETE FROM samples", [()])
        if not self._saved:
            # Needs no free space. Losing the settings is safe: they start as "off".
            self._try_to_delete_file()

    def __len__(self) -> int:
        return len(self._samples)

    def load_settings(self) -> Settings:
        return self._settings or Settings()

    def save_settings(self, settings: Settings) -> None:
        self._settings = settings
        self._save("INSERT OR REPLACE INTO settings VALUES (1, ?)", [(settings.model_dump_json(),)])

    def was_reported(self, event: str) -> bool:
        return event in self._reported

    def mark_reported(self, event: str) -> None:
        now = int(time.time())
        self._reported[event] = now
        self._save("INSERT OR REPLACE INTO reported VALUES (?, ?)", [(event, now)])
        old = [name for name, at in self._reported.items() if at < now - 30 * 86400]
        if old:
            for name in old:
                del self._reported[name]
            self._save("DELETE FROM reported WHERE event = ?", [(name,) for name in old])

    def close(self) -> None:
        if self._db:
            self._db.close()
            self._db = None
