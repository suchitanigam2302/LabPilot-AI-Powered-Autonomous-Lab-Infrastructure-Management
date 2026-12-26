"""The executor loop: take a command, check it, write it down, run it, report."""

import json
import logging
import os
import subprocess
import threading
import time
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

import psutil
from autopilot_action_catalog import CATALOG
from autopilot_contracts import MAX_ENVELOPE_CHARS, CommandEvent, CommandResult, ExecutorStatus
from autopilot_contracts.exchange import (
    COMMAND_SUFFIX,
    EVENT_SUFFIX,
    INBOX,
    OUTBOX,
    STATUS_FILE,
    STATUS_SECONDS,
)
from pydantic import BaseModel

from autopilot_executor import __version__, handlers
from autopilot_executor.config import Config
from autopilot_executor.envelope import Refused, verify
from autopilot_executor.journal import Entry, Journal

log = logging.getLogger("autopilot_executor")

RESTART_GRACE_SECONDS = 900
KEEP_EVENTS_SECONDS = 2 * 86400


class Executor:
    def __init__(
        self,
        config: Config,
        journal: Journal,
        exchange: Path,
        actions: Mapping[str, handlers.Handler] = handlers.HANDLERS,
        *,
        clock: Callable[[], float] = time.time,
        boot_marker: Callable[[], str] = handlers.boot_marker,
    ) -> None:
        self._config = config
        self._journal = journal
        self._inbox = exchange / INBOX
        self._outbox = exchange / OUTBOX
        self._actions = actions
        self._clock = clock
        self._boot_marker = boot_marker
        self._status_at = 0.0
        for entry in journal.unfinished():
            if entry.boot is None:
                # Stopped in the middle. Running it again could do harm, so ask a person.
                self._finish(entry.command_id, "unknown", handlers.Outcome("executor_restarted"))

    def run(self, stop: threading.Event) -> None:
        log.info("executor %s started", __version__)
        while not stop.is_set():
            self.step()
            stop.wait(1)
        log.info("executor stopped")

    def step(self) -> None:
        if time.monotonic() - self._status_at >= STATUS_SECONDS or not self._status_at:
            self._status_at = time.monotonic()
            self._announce()
        self._check_restarts()
        for path in sorted(self._inbox.glob(f"*{COMMAND_SUFFIX}")):
            self._take(path)

    def _announce(self) -> None:
        actions = {key: CATALOG[key].version for key in self._config.allowed_actions}
        self._write(STATUS_FILE, ExecutorStatus(version=__version__, actions=actions))
        self._journal.prune()
        for path in self._outbox.glob(f"*{EVENT_SUFFIX}"):
            if (
                path.name != STATUS_FILE
                and path.stat().st_mtime < time.time() - KEEP_EVENTS_SECONDS
            ):
                path.unlink(missing_ok=True)

    def _take(self, path: Path) -> None:
        try:
            command_id = str(UUID(path.name.removesuffix(COMMAND_SUFFIX)))
            token = self._read(path)
        except (OSError, ValueError):
            token = None
        # Deleted first, so a command that crashes the executor is not tried again.
        try:
            path.unlink()
        except OSError as error:
            log.error("cannot empty the inbox: %s", type(error).__name__)
            return
        if token is not None:
            self._handle(command_id, token)

    @staticmethod
    def _read(path: Path) -> str:
        # The agent's account can write here, so never follow a link it planted.
        handle = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(handle, "rb") as file:
            return file.read(MAX_ENVELOPE_CHARS + 1).decode("ascii")

    def _handle(self, file_id: str, token: str) -> None:
        try:
            claims, action, params = verify(token, self._config, self._clock())
            if str(claims.command_id) != file_id:
                raise Refused("bad_signature")
        except Refused as refusal:
            log.warning("refused %s: %s", file_id, refusal.code)
            claims_ = refusal.authentic
            # Written down, so a command that was refused once can never run later.
            if claims_ and str(claims_.command_id) == file_id:
                self._journal.begin(file_id, claims_.action_key, "rejected", refusal.code)
                self._publish(file_id)
            elif self._journal.get(file_id) is None:
                self._report(Entry(file_id, "rejected", refusal.code, {}, None, None))
            return
        if not self._journal.begin(file_id, action.key):
            # A repeat. Report what happened the first time, and do nothing.
            log.info("already handled %s", file_id)
            self._publish(file_id)
            return
        self._publish(file_id)
        log.info("running %s %s", action.key, file_id)
        try:
            if action.key == "restart_computer":
                deadline = self._clock() + params["delay_seconds"] + RESTART_GRACE_SECONDS
                self._journal.await_restart(file_id, self._boot_marker(), deadline)
            outcome = self._actions[action.key](params)
        except subprocess.TimeoutExpired:
            outcome = handlers.Outcome("timed_out")
        except (OSError, psutil.Error, RuntimeError, ValueError) as error:
            log.error("%s failed: %s", action.key, type(error).__name__)
            outcome = handlers.Outcome("failed")
        if action.key == "restart_computer" and outcome.code == "ok":
            return  # Confirmed after the restart, in _check_restarts.
        self._finish(file_id, "succeeded" if outcome.code == "ok" else "failed", outcome)

    def _check_restarts(self) -> None:
        for entry in self._journal.unfinished():
            if entry.boot is None or entry.deadline is None:
                continue
            if self._boot_marker() != entry.boot:
                self._finish(entry.command_id, "succeeded", handlers.Outcome())
            elif self._clock() > entry.deadline:
                outcome = handlers.Outcome("restart_not_confirmed")
                self._finish(entry.command_id, "failed", outcome)

    def _finish(self, command_id: str, status: str, outcome: handlers.Outcome) -> None:
        self._journal.finish(command_id, status, outcome.code, outcome.metrics)  # type: ignore[arg-type]
        log.info("%s %s: %s", status, command_id, outcome.code)
        self._publish(command_id)

    def _publish(self, command_id: str) -> None:
        if entry := self._journal.get(command_id):
            self._report(entry)

    def _report(self, entry: Entry) -> None:
        event = CommandEvent(
            status=entry.status,
            occurred_at=datetime.now(UTC),
            result=CommandResult(code=entry.code, metrics=entry.metrics),
        )
        self._write(f"{entry.command_id}{EVENT_SUFFIX}", event)

    def _write(self, name: str, message: BaseModel) -> None:
        temporary = self._outbox / f".{name}.tmp"
        temporary.unlink(missing_ok=True)
        handle = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o640)
        with os.fdopen(handle, "w", encoding="utf-8") as file:
            json.dump(message.model_dump(mode="json"), file)
        os.chmod(temporary, 0o640)  # The agent's group may read it, whatever the umask.
        os.replace(temporary, self._outbox / name)
