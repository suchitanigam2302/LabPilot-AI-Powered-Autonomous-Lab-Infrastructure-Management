import json
import threading
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any, ClassVar
from uuid import UUID, uuid4

import pytest
from autopilot_agent import cli
from autopilot_agent.client import Client, Refused, Unavailable
from autopilot_agent.runner import Accepted, Readings, Runner
from autopilot_agent.shutdown import on_console_event
from autopilot_agent.store import MAX_BUFFERED, Buffer, Identity, Settings
from autopilot_contracts import (
    CommandEvent,
    CommandResult,
    HeartbeatRequest,
    HeartbeatResponse,
    MetricsResponse,
    ProcessReading,
    Sample,
)

START = datetime(2026, 12, 26, 9, 0, 0, tzinfo=UTC)


class FakeReadings(Readings):
    def __init__(self) -> None:
        self.asked_for: list[list[str]] = []

    def start(self) -> None:
        pass

    def sample(self, minute: datetime) -> Sample:
        return Sample(ts=minute, cpu_percent=1, memory_percent=2)

    def processes(self, keys: list[str]) -> list[ProcessReading]:
        self.asked_for.append(keys)
        return [ProcessReading(process_key=key, state="running") for key in keys]


class Lab:
    """A runner with a fake server and a clock that tests move forward."""

    def __init__(self, folder: Path) -> None:
        self.seconds = 0.0
        self.clock_error = timedelta()
        self.monitoring = True
        self.process_keys: list[str] = []
        self.failure: Exception | None = None
        self.sent: list[tuple[str, dict[str, Any]]] = []
        self.buffer = Buffer(folder)
        self.readings = FakeReadings()
        self.runner = self.start()

    def start(self) -> Runner:
        return Runner(
            self,
            self.buffer,
            self.readings,
            monotonic=lambda: self.seconds,
            wall_clock=lambda: self.true_time() + self.clock_error,
            jitter=lambda low, high: (low + high) / 2,
        )

    def true_time(self) -> datetime:
        return START + timedelta(seconds=self.seconds)

    def post(self, path: str, body: Any, reply: Any, timeout: float = 15) -> Any:
        if self.failure:
            raise self.failure
        self.sent.append((path, body.model_dump(mode="json")))
        if path == "/heartbeat":
            return HeartbeatResponse.model_validate(
                {
                    "server_time": self.true_time(),
                    "monitoring_enabled": self.monitoring,
                    "config": {"process_keys": self.process_keys},
                }
            )
        if path == "/metrics":
            return MetricsResponse(accepted=len(body.samples), duplicates=0, rejected=0)
        return Accepted()

    def run(self, minutes: float) -> None:
        for _ in range(int(minutes * 60)):
            self.seconds += 1
            self.runner.step()

    def times(self) -> list[str]:
        return [s["ts"] for path, body in self.sent if path == "/metrics" for s in body["samples"]]

    def count(self, path: str) -> int:
        return sum(sent == path for sent, _ in self.sent)


@pytest.fixture
def lab(tmp_path: Path) -> Iterator[Lab]:
    lab = Lab(tmp_path)
    yield lab
    lab.buffer.close()


def test_samples_arrive_once_a_minute(lab: Lab) -> None:
    lab.run(10.5)
    times = lab.times()
    assert len(times) == len(set(times)) >= 9
    assert 19 <= lab.count("/heartbeat") <= 22
    assert lab.readings.asked_for == []


def test_nothing_is_collected_before_the_server_allows_it(lab: Lab) -> None:
    lab.failure = Unavailable("offline")
    lab.run(5)
    assert len(lab.buffer) == 0


def test_an_outage_loses_nothing(lab: Lab) -> None:
    lab.run(3)
    lab.failure = Unavailable("offline")
    lab.run(6 * 60)
    assert len(lab.buffer) >= 355
    lab.failure = None
    lab.run(10)
    times = lab.times()
    assert len(times) == len(set(times)) >= 370
    assert len(lab.buffer) <= 1


def test_the_buffer_keeps_only_the_last_day(lab: Lab) -> None:
    for minute in range(MAX_BUFFERED + 5):
        lab.buffer.add(Sample(ts=START + timedelta(minutes=minute)))
    assert len(lab.buffer) == MAX_BUFFERED
    assert lab.buffer.oldest(1)[0][0] == (START + timedelta(minutes=5)).isoformat()


def test_a_wrong_clock_is_corrected(lab: Lab) -> None:
    lab.clock_error = timedelta(days=-400)
    lab.run(5)
    assert lab.times()
    assert all(t.startswith("2026-12-26T09:0") for t in lab.times())


def test_the_off_switch_stops_everything_within_a_minute(lab: Lab) -> None:
    lab.process_keys = ["os_update"]
    lab.run(5)
    assert lab.readings.asked_for
    lab.monitoring = False
    lab.run(1)
    lab.sent.clear()
    lab.readings.asked_for.clear()
    lab.run(30)
    assert len(lab.buffer) == 0
    assert {path for path, _ in lab.sent} == {"/heartbeat"}
    assert 5 <= len(lab.sent) <= 7
    assert all(body["boot_time"] is None for _, body in lab.sent)
    assert lab.readings.asked_for == []
    lab.monitoring = True
    lab.run(10)
    assert lab.times()


def test_a_restart_remembers_the_off_switch(lab: Lab) -> None:
    lab.monitoring = False
    lab.run(1)
    lab.failure = Unavailable("offline")
    lab.runner = lab.start()
    lab.run(5)
    assert len(lab.buffer) == 0


def test_a_refusal_because_monitoring_is_off_deletes_the_buffer(lab: Lab) -> None:
    lab.run(3)
    lab.failure = Unavailable("offline")
    lab.run(10)
    lab.failure = Refused(403, "monitoring_disabled", "Off.")
    lab.run(6)
    assert len(lab.buffer) == 0
    assert lab.buffer.load_settings().monitoring_enabled is False


@pytest.mark.parametrize(
    ("status", "code"),
    [
        (401, "credential_revoked"),
        (403, "organization_suspended"),
        (409, "identity_conflict"),
        (426, "agent_upgrade_required"),
    ],
)
def test_any_other_refusal_pauses_but_keeps_the_buffer(lab: Lab, status: int, code: str) -> None:
    lab.run(3)
    lab.failure = Unavailable("offline")
    lab.run(60)
    lab.failure = Refused(status, code, "No.")
    lab.run(10)
    waiting = len(lab.buffer)
    assert waiting >= 55
    lab.run(30)
    assert len(lab.buffer) == waiting  # Nothing new is measured.
    assert lab.buffer.load_settings().monitoring_enabled is False
    # The mistake is corrected, and the agent notices within minutes.
    lab.failure = None
    lab.run(8)
    assert len(lab.times()) >= 55
    assert len(lab.buffer) <= 1


def test_a_refused_agent_deletes_readings_after_a_day(lab: Lab) -> None:
    lab.run(3)
    lab.failure = Unavailable("offline")
    lab.run(10)
    lab.failure = Refused(401, "credential_revoked", "No.")
    lab.run(10)
    assert len(lab.buffer) > 0
    lab.seconds += 24 * 3600
    lab.run(1)
    assert len(lab.buffer) == 0


def test_a_refused_result_does_not_delay_the_next_heartbeat(lab: Lab) -> None:
    class OneResult:
        def status(self) -> None:
            return None

        def events(self) -> list[tuple[UUID, CommandEvent]]:
            result = CommandResult(code="ok")
            return [(uuid4(), CommandEvent(status="failed", occurred_at=START, result=result))]

    lab.run(1)
    lab.runner._exchange = OneResult()  # type: ignore[assignment]
    lab.failure = Refused(401, "credential_revoked", "No.")
    lab.run(10)
    lab.failure = None
    lab.sent.clear()
    lab.run(7)
    assert lab.count("/heartbeat") > 0


def fill_drive(buffer: Buffer) -> None:
    """Stop the file from growing. SQLite then reports "database or disk is full"."""
    assert buffer._db
    buffer._db.execute("PRAGMA max_page_count = 1")


def test_a_full_drive_never_stops_the_agent(lab: Lab, tmp_path: Path) -> None:
    lab.run(3)
    fill_drive(lab.buffer)
    lab.failure = Unavailable("offline")
    lab.run(3 * 60)
    assert lab.buffer._saved is False
    assert len(lab.buffer) >= 175
    lab.failure = None
    lab.run(10)
    times = lab.times()
    assert len(times) == len(set(times)) >= 185
    assert len(lab.buffer) <= 1
    # With space again, everything is on the drive for the next start.
    assert lab.buffer._db
    lab.buffer._db.execute("PRAGMA max_page_count = 100000")
    lab.failure = Unavailable("offline")
    lab.run(30)
    lab.buffer.close()
    lab.buffer = Buffer(tmp_path)
    assert len(lab.buffer) >= 28
    assert lab.buffer.load_settings().monitoring_enabled is True


def test_the_off_switch_works_on_a_full_drive(lab: Lab, tmp_path: Path) -> None:
    lab.run(3)
    lab.failure = Unavailable("offline")
    lab.run(60)
    fill_drive(lab.buffer)
    lab.run(60)
    assert lab.buffer._saved is False
    lab.failure = None
    lab.monitoring = False
    lab.run(6)
    assert len(lab.buffer) == 0
    lab.buffer.close()
    lab.buffer = Buffer(tmp_path)
    assert len(lab.buffer) == 0
    assert lab.buffer.load_settings().monitoring_enabled is False


def test_the_agent_starts_without_a_usable_drive(tmp_path: Path) -> None:
    buffer = Buffer(tmp_path / "missing")
    buffer.save_settings(Settings(monitoring_enabled=True))
    buffer.add(Sample(ts=START))
    assert len(buffer) == 1
    (tmp_path / "missing").mkdir()
    buffer.add(Sample(ts=START + timedelta(minutes=1)))
    buffer.close()
    reopened = Buffer(tmp_path / "missing")
    assert len(reopened) == 2
    assert reopened.load_settings().monitoring_enabled is True
    reopened.close()


def test_retries_slow_down(lab: Lab) -> None:
    attempts = 0

    def post(*_: Any) -> None:
        nonlocal attempts
        attempts += 1
        raise Unavailable("offline")

    lab.post = post  # type: ignore[method-assign]
    lab.run(60)
    assert 10 < attempts < 40


def test_it_says_goodbye_once(lab: Lab) -> None:
    stop = threading.Event()
    stop.set()
    lab.run(1)
    lab.runner.run(stop)
    goodbyes = [path for path, body in lab.sent if body.get("shutting_down")]
    assert goodbyes == ["/heartbeat"]
    # A server that cannot be reached does not hold up the shutdown.
    lab.failure = Unavailable("offline")
    lab.runner.run(stop)
    lab.failure = None

    lab.monitoring = False
    lab.run(1)
    sent = len(lab.sent)
    lab.runner.run(stop)
    assert len(lab.sent) == sent


def test_windows_waits_for_the_goodbye() -> None:
    stop, finished = threading.Event(), threading.Event()
    assert on_console_event(0, stop, finished) is False  # Ctrl+C has its own handler.
    assert not stop.is_set()

    def agent() -> None:
        stop.wait(5)
        finished.set()

    threading.Thread(target=agent).start()
    assert on_console_event(6, stop, finished) is True
    assert finished.is_set()


def test_a_damaged_buffer_is_replaced(tmp_path: Path) -> None:
    (tmp_path / "buffer.sqlite3").write_bytes(b"not a database" * 100)
    buffer = Buffer(tmp_path)
    assert buffer.load_settings() == Settings()
    buffer.close()


def test_enrolling_twice_needs_permission(tmp_path: Path) -> None:
    folder = tmp_path / "data"
    folder.mkdir(mode=0o700)
    Identity(server_url="https://x", computer_id="c", credential="s").save(folder)
    with pytest.raises(SystemExit, match="already enrolled"):
        cli.main(["--data-dir", str(folder), "enroll", "--server", "https://x.example"])
    with pytest.raises(SystemExit, match=r"not enrolled|as root"):
        cli.main(["--data-dir", str(tmp_path), "run"])


@pytest.fixture
def web() -> Iterator[Any]:
    """A real local web server whose answer tests choose."""

    class Handler(BaseHTTPRequestHandler):
        answer: tuple[int, dict[str, str], bytes] = (200, {}, b"{}")
        requests: ClassVar[list[tuple[str, dict[str, str]]]] = []

        def do_POST(self) -> None:
            self.rfile.read(int(self.headers["Content-Length"]))
            Handler.requests.append((self.path, dict(self.headers)))
            status, headers, body = Handler.answer
            self.send_response(status)
            for name, value in {**headers, "Content-Length": str(len(body))}.items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_: Any) -> None:
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    Handler.requests = []
    Handler.url = f"http://127.0.0.1:{server.server_port}"  # type: ignore[attr-defined]
    yield Handler
    server.shutdown()
    server.server_close()


def beat(web: Any) -> Any:
    body = HeartbeatRequest(agent_version="1")
    return Client(web.url, "sha256:x", "ald_secret").post("/heartbeat", body, HeartbeatResponse)


def test_redirects_never_receive_the_credential(web: Any) -> None:
    web.answer = (307, {"Location": f"{web.url}/elsewhere"}, b"")
    with pytest.raises(Unavailable):
        beat(web)
    assert [path for path, _ in web.requests] == ["/agent/v1/heartbeat"]
    assert web.requests[0][1]["Authorization"] == "Bearer ald_secret"


def test_only_our_server_can_stop_the_agent(web: Any) -> None:
    # A Wi-Fi sign-in page or proxy must not make the agent delete its samples.
    for status in (200, 401, 403, 502):
        web.answer = (status, {}, b"<html>Sign in to Wi-Fi</html>")
        with pytest.raises(Unavailable):
            beat(web)
    web.answer = (401, {}, json.dumps({"code": "credential_revoked", "detail": "No."}).encode())
    with pytest.raises(Refused):
        beat(web)
    web.answer = (429, {}, json.dumps({"code": "rate_limited"}).encode())
    with pytest.raises(Unavailable):
        beat(web)
