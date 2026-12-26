"""The agent passes commands on. It cannot read, change or create them."""

import json
import os
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from autopilot_agent.client import Refused
from autopilot_agent.exchange import Exchange
from autopilot_agent.runner import Runner
from autopilot_agent.store import Buffer
from autopilot_contracts import AgentConfig, Command, HeartbeatResponse


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    for name in ("inbox", "outbox"):
        (tmp_path / "exchange" / name).mkdir(parents=True)
    return tmp_path / "exchange"


def write_event(folder: Path, command_id: UUID, status: str = "succeeded") -> None:
    event = {
        "status": status,
        "occurred_at": datetime.now(UTC).isoformat(),
        "result": {"code": "ok"},
    }
    (folder / "outbox" / f"{command_id}.json").write_text(json.dumps(event))


def test_without_the_executor_nothing_happens(tmp_path: Path) -> None:
    exchange = Exchange(tmp_path / "missing")
    exchange.deliver(Command(command_id=uuid4(), envelope="a.b.c"))
    assert exchange.status() is None
    assert list(exchange.events()) == []
    assert not (tmp_path / "missing").exists()


def test_a_stopped_executor_does_not_count(folder: Path) -> None:
    path = folder / "outbox" / "status.json"
    path.write_text(json.dumps({"version": "0.1.0", "actions": {"sync_time": 1}}))
    status = Exchange(folder).status()
    assert status is not None
    assert status.actions == {"sync_time": 1}
    os.utime(path, (time.time() - 600,) * 2)
    assert Exchange(folder).status() is None


def test_commands_are_passed_on_unchanged(folder: Path) -> None:
    command = Command(command_id=uuid4(), envelope="a.b.c")
    Exchange(folder).deliver(command)
    assert [p.name for p in (folder / "inbox").iterdir()] == [f"{command.command_id}.command"]
    assert (folder / "inbox" / f"{command.command_id}.command").read_text() == "a.b.c"


def test_damaged_results_are_skipped(folder: Path) -> None:
    good = uuid4()
    write_event(folder, good)
    (folder / "outbox" / f"{uuid4()}.json").write_text("{")
    (folder / "outbox" / "notes.json").write_text("{}")
    assert [command_id for command_id, _ in Exchange(folder).events()] == [good]


class FakeServer:
    def __init__(self) -> None:
        self.sent: list[tuple[str, Any]] = []
        self.command: Command | None = None
        self.on = True
        self.refuse: Refused | None = None

    def post(self, path: str, body: Any, reply: Any) -> Any:
        self.sent.append((path, body))
        if path == "/heartbeat":
            return HeartbeatResponse(
                server_time=datetime.now(UTC),
                monitoring_enabled=self.on,
                config=AgentConfig(),
                command=self.command,
            )
        if path.startswith("/commands/") and self.refuse:
            raise self.refuse
        return reply()


class Clock:
    now = 0.0

    def __call__(self) -> float:
        return self.now


def runner(folder: Path, server: FakeServer, clock: Clock, tmp_path: Path) -> Runner:
    return Runner(
        server,
        Buffer(tmp_path),
        exchange=Exchange(folder),
        monotonic=clock,
        jitter=lambda low, high: 1.0 if high < 2 else high,
    )


def events(server: FakeServer) -> list[str]:
    return [body.status for path, body in server.sent if path.startswith("/commands/")]


def test_the_runner_delivers_commands_and_reports_each_result_once(
    folder: Path, tmp_path: Path
) -> None:
    server, clock = FakeServer(), Clock()
    server.command = Command(command_id=uuid4(), envelope="a.b.c")
    agent = runner(folder, server, clock, tmp_path)
    agent.step()
    assert len(list((folder / "inbox").iterdir())) == 1
    for status in ("accepted", "accepted", "succeeded", "succeeded"):
        write_event(folder, server.command.command_id, status)
        clock.now += 5
        agent.step()
    assert events(server) == ["accepted", "succeeded"]
    # Remembered across a restart of the agent.
    runner(folder, server, clock, tmp_path).step()
    assert events(server) == ["accepted", "succeeded"]


def test_results_are_reported_while_monitoring_is_off_but_no_command_is_taken(
    folder: Path, tmp_path: Path
) -> None:
    server, clock = FakeServer(), Clock()
    server.on = False
    server.command = Command(command_id=uuid4(), envelope="a.b.c")
    write_event(folder, uuid4())
    runner(folder, server, clock, tmp_path).step()
    assert events(server) == ["succeeded"]
    assert list((folder / "inbox").iterdir()) == []


def test_a_refused_result_is_not_sent_forever(folder: Path, tmp_path: Path) -> None:
    server, clock = FakeServer(), Clock()
    server.refuse = Refused(404, "not_found", "Gone")
    write_event(folder, uuid4())
    agent = runner(folder, server, clock, tmp_path)
    for _ in range(3):
        agent.step()
        clock.now += 5
    assert events(server) == ["succeeded"]
