import argparse
import asyncio
import json
from datetime import UTC, datetime
from uuid import uuid4

import httpx
import pytest
from autopilot_contracts import CommandEvent, HeartbeatRequest, Sample
from autopilot_simulator import SCENARIOS, Report, SimulatedComputer, local_server, sample


@pytest.mark.parametrize("scenario", SCENARIOS)
def test_invented_samples_follow_the_contract(scenario: str) -> None:
    Sample.model_validate(sample(scenario, datetime(2026, 12, 26, 9, tzinfo=UTC)))


def test_simulated_computers_stay_on_this_machine() -> None:
    assert local_server("http://localhost:8000")
    with pytest.raises(argparse.ArgumentTypeError):
        local_server("https://lab.example.com")


@pytest.mark.parametrize("executor", [True, False])
def test_only_computers_with_an_executor_answer_commands(executor: bool) -> None:
    command = str(uuid4())
    events: list[str] = []

    def server(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if request.url.path.endswith("/heartbeat"):
            assert (HeartbeatRequest.model_validate(body).executor is not None) == executor
            offered = {"command_id": command, "envelope": "signed"} if executor else None
            return httpx.Response(200, json={"config": {"process_keys": []}, "command": offered})
        assert request.url.path == f"/agent/v1/commands/{command}/events"
        events.append(CommandEvent.model_validate(body).status)
        return httpx.Response(202, json={"accepted": True})

    async def beat() -> None:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(server), base_url="http://localhost"
        ) as http:
            await SimulatedComputer(http, Report(), "SIM", "healthy", executor).heartbeat()

    asyncio.run(beat())
    assert events == (["accepted", "succeeded"] if executor else [])


def test_a_dropped_connection_does_not_end_the_simulation(monkeypatch: pytest.MonkeyPatch) -> None:
    paths: list[str] = []

    def server(request: httpx.Request) -> httpx.Response:
        paths.append(request.url.path)
        if len(paths) <= 2:
            raise httpx.RemoteProtocolError("Server disconnected")
        return httpx.Response(200, json={"config": {"process_keys": []}})

    async def no_waiting(_: float) -> None:
        return None

    monkeypatch.setattr(asyncio, "sleep", no_waiting)
    report = Report()

    async def run() -> None:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(server), base_url="http://localhost"
        ) as http:
            computer = SimulatedComputer(http, report, "SIM", "healthy", executor=True)
            await computer.live(asyncio.get_running_loop().time() + 60)

    asyncio.run(run())
    assert report.connection_errors == 2
    assert len(paths) > 8
