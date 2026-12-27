"""The monitoring loop: measure every minute, send, and obey the off switch."""

import logging
import random
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

import psutil
from autopilot_contracts import (
    MAX_SAMPLE_AGE_HOURS,
    MAX_SAMPLES,
    HeartbeatRequest,
    HeartbeatResponse,
    MetricsRequest,
    MetricsResponse,
    ProcessReading,
    Sample,
    SnapshotRequest,
)
from pydantic import BaseModel

from autopilot_agent import __version__, collectors, identity
from autopilot_agent.client import Refused, Unavailable
from autopilot_agent.exchange import Exchange
from autopilot_agent.processes import ProcessReader
from autopilot_agent.store import Buffer, Settings

log = logging.getLogger("autopilot_agent")

UPLOAD_SECONDS = 60
# Between batches after an outage. Stays well inside the server's limit.
CATCH_UP_SECONDS = 4
INVENTORY_SECONDS = 86400
PAUSED_CHECK_SECONDS = 300
# How often to look for results from the maintenance program.
RESULTS_SECONDS = 3
FIRST_BACKOFF_SECONDS = 5
MAX_BACKOFF_SECONDS = 300
# Windows allows only a few seconds during a shutdown.
GOODBYE_SECONDS = 3


class Accepted(BaseModel):
    pass


class Poster(Protocol):
    def post(self, path: str, body: BaseModel, reply: Any, timeout: float = ...) -> Any: ...


class Readings:
    """Everything the agent can measure. Replaced in tests."""

    def __init__(self) -> None:
        self._processes = ProcessReader()

    def start(self) -> None:
        collectors.start_measuring()

    def sample(self, minute: datetime) -> Sample:
        return collectors.sample(minute)

    def processes(self, keys: list[str]) -> list[ProcessReading]:
        return self._processes.read(keys)


class Runner:
    def __init__(
        self,
        client: Poster,
        buffer: Buffer,
        readings: Readings | None = None,
        *,
        exchange: Exchange | None = None,
        monotonic: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        jitter: Callable[[float, float], float] = random.uniform,
        accepted: Callable[[], None] | None = None,
    ) -> None:
        self._client = client
        self._buffer = buffer
        self._readings = readings or Readings()
        self._exchange = exchange
        self._monotonic = monotonic
        self._wall_clock = wall_clock
        self._jitter = jitter
        # Called once, when the server has accepted this computer.
        self._accepted = accepted
        self._settings = buffer.load_settings()
        # Lab clocks are often wrong, so samples use the server's time.
        self._offset = timedelta()
        self._failures = 0
        self._retry_at = 0.0
        now = monotonic()
        tasks = ("heartbeat", "results", "upload", "snapshot", "inventory")
        self._due = dict.fromkeys(tasks, now)
        self._last_minute: datetime | None = None

    def run(self, stop: threading.Event) -> None:
        log.info("agent %s started", __version__)
        while not stop.is_set():
            self.step()
            stop.wait(1)
        self._say_goodbye()
        log.info("agent stopped")

    def _say_goodbye(self) -> None:
        """Tell the server that the silence that follows is intended. Tried only once."""
        if not self._settings.monitoring_enabled:
            return
        body = HeartbeatRequest(agent_version=__version__, shutting_down=True)
        try:
            self._client.post("/heartbeat", body, HeartbeatResponse, timeout=GOODBYE_SECONDS)
        except (Unavailable, Refused) as reason:
            log.info("the server was not told about the stop: %s", reason)

    def step(self) -> None:
        """Do whatever is due now."""
        if self._settings.monitoring_enabled:
            self._measure()
        if self._monotonic() < self._retry_at:
            return
        try:
            # The heartbeat goes first, so the off switch is learned before sending.
            self._when_due("heartbeat", self._heartbeat)
            # Even while monitoring is off: someone approved this action and needs its outcome.
            self._when_due("results", self._results)
            if self._settings.monitoring_enabled:
                self._when_due("upload", self._upload)
                self._when_due("snapshot", self._snapshot)
                self._when_due("inventory", self._inventory)
            self._failures = 0
        except Unavailable as reason:
            self._back_off(str(reason))
        except Refused as refusal:
            self._pause(refusal)

    def _when_due(self, task: str, work: Callable[[], float]) -> None:
        now = self._monotonic()
        if now >= self._due[task]:
            # Spread out, so a whole lab does not call at the same moment.
            self._due[task] = now + work() * self._jitter(0.8, 1.2)

    def _measure(self) -> None:
        minute = (self._wall_clock() + self._offset).replace(second=0, microsecond=0)
        previous, self._last_minute = self._last_minute, minute
        if previous == minute:
            return
        if previous is None or not timedelta() < minute - previous <= timedelta(minutes=2):
            # Just started, woke from sleep, or the clock changed.
            self._readings.start()
            return
        try:
            # The readings describe the minute that just ended.
            self._buffer.add(self._readings.sample(minute - timedelta(minutes=1)))
        except (OSError, psutil.Error, ValueError) as error:
            log.warning("measuring failed: %s", type(error).__name__)

    def _heartbeat(self) -> float:
        started = self._wall_clock()
        boot = executor = None
        if self._settings.monitoring_enabled:
            boot = datetime.fromtimestamp(psutil.boot_time(), UTC)
            executor = self._exchange.status() if self._exchange else None
        reply: HeartbeatResponse = self._client.post(
            "/heartbeat",
            HeartbeatRequest(agent_version=__version__, boot_time=boot, executor=executor),
            HeartbeatResponse,
        )
        finished = self._wall_clock()
        if self._accepted:
            self._accepted()
            self._accepted = None
        self._offset = reply.server_time - (started + (finished - started) / 2)
        if not reply.monitoring_enabled:
            self._buffer.clear()
        self._apply(
            Settings(
                monitoring_enabled=reply.monitoring_enabled,
                heartbeat_seconds=reply.config.heartbeat_seconds,
                snapshot_seconds=reply.config.snapshot_seconds,
                process_keys=reply.config.process_keys if reply.monitoring_enabled else [],
            )
        )
        if not reply.monitoring_enabled:
            return PAUSED_CHECK_SECONDS
        if reply.command and self._exchange:
            self._exchange.deliver(reply.command)
        return reply.config.heartbeat_seconds

    def _apply(self, new: Settings) -> None:
        old, self._settings = self._settings, new
        if not new.monitoring_enabled:
            self._last_minute = None
        if new == old:
            return
        self._buffer.save_settings(new)
        if new.monitoring_enabled != old.monitoring_enabled:
            log.info("monitoring is %s", "on" if new.monitoring_enabled else "off")
        if new.process_keys != old.process_keys:
            self._due["snapshot"] = self._monotonic()

    def _results(self) -> float:
        for command_id, event in self._exchange.events() if self._exchange else ():
            name = f"{command_id}:{event.status}"
            if self._buffer.was_reported(name):
                continue
            try:
                self._client.post(f"/commands/{command_id}/events", event, Accepted)
            except Refused as refusal:
                if refusal.status not in (404, 409, 422):
                    raise
                log.warning("result refused: %s", refusal.code)
            self._buffer.mark_reported(name)
            # The action may have changed what we report.
            self._due["snapshot"] = self._due["inventory"] = self._monotonic()
        return RESULTS_SECONDS

    def _upload(self) -> float:
        waiting = self._buffer.oldest(MAX_SAMPLES)
        if not waiting:
            return UPLOAD_SECONDS
        keys = [key for key, _ in waiting]
        try:
            reply: MetricsResponse = self._client.post(
                "/metrics", MetricsRequest(samples=[body for _, body in waiting]), MetricsResponse
            )
        except Refused as refusal:
            if refusal.status not in (413, 422):
                raise
            # Never accepted, so keeping them would block everything behind them.
            log.warning("samples refused: %s", refusal.code)
        else:
            if reply.rejected:
                log.warning("server rejected %d samples", reply.rejected)
        self._buffer.remove(keys)
        return CATCH_UP_SECONDS if len(self._buffer) else UPLOAD_SECONDS

    def _snapshot(self) -> float:
        if self._settings.process_keys:
            readings = self._readings.processes(self._settings.process_keys)
            self._client.post("/snapshot", SnapshotRequest(system_processes=readings), Accepted)
        return self._settings.snapshot_seconds

    def _inventory(self) -> float:
        self._client.post("/snapshot", SnapshotRequest(inventory=identity.inventory()), Accepted)
        return INVENTORY_SECONDS

    def _back_off(self, reason: str) -> None:
        self._failures += 1
        limit = min(MAX_BACKOFF_SECONDS, FIRST_BACKOFF_SECONDS * 2 ** min(self._failures, 10))
        delay = self._jitter(FIRST_BACKOFF_SECONDS, limit)
        self._retry_at = self._monotonic() + delay
        log.warning("server unavailable (%s), retrying in %.0f s", reason, delay)

    def _pause(self, refusal: Refused) -> None:
        """Measure nothing until the server agrees again.

        Only the off switch deletes readings. Any other refusal may be a mistake
        that is corrected later, such as a restored database.
        """
        log.error("paused: %s", refusal)
        self._apply(self._settings.model_copy(update={"monitoring_enabled": False}))
        now, wait = self._monotonic(), PAUSED_CHECK_SECONDS * self._jitter(0.8, 1.2)
        if refusal.code == "monitoring_disabled":
            self._buffer.clear()
            self._due["heartbeat"] = now + wait
            return
        oldest = self._wall_clock() + self._offset - timedelta(hours=MAX_SAMPLE_AGE_HOURS)
        self._buffer.forget_before(oldest)
        # Everything waits, so a result that is refused too cannot delay the next heartbeat.
        self._due["heartbeat"] = now
        self._retry_at = now + wait
