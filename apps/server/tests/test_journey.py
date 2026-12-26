"""The whole path with the real programs: AI client, MCP server, API, dispatcher, agent, executor.

Only the network between them, and what the actions do to the computer, are replaced.
"""

import base64
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx
import httpx2
import pytest
from autopilot_action_catalog import CATALOG
from autopilot_agent.client import Refused
from autopilot_agent.exchange import Exchange
from autopilot_agent.runner import Runner
from autopilot_agent.store import Buffer
from autopilot_executor.config import Config
from autopilot_executor.handlers import Outcome
from autopilot_executor.journal import Journal
from autopilot_executor.service import Executor
from autopilot_mcp.config import Settings
from autopilot_mcp.server import create_server
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from pydantic import SecretStr

pytestmark = pytest.mark.db
SECRET = "test-service-secret-that-is-long-enough"  # noqa: S105 - test value


class Wire:
    """The agent's connection, through the test client instead of the network."""

    def __init__(self, device: Any) -> None:
        self.device = device

    def post(self, path: str, body: Any, reply: Any) -> Any:
        response = self.device.post(path, body.model_dump(mode="json"))
        if response.is_error:
            raise Refused(response.status_code, response.json()["code"], "")
        return reply.model_validate(response.json())


class LabComputer:
    """A computer that runs the real agent and the real executor."""

    def __init__(self, world: Any, college: Any, lab: str, folder: Path) -> None:
        self.device = world.device(college, lab)
        self.ran: list[tuple[str, dict[str, Any]]] = []
        self.now = 0.0
        exchange = folder / "exchange"
        state = folder / "state"
        for path in (exchange / "inbox", exchange / "outbox", state):
            path.mkdir(parents=True)
        config = Config(
            org_id=UUID(college.id),
            computer_id=UUID(self.device.id),
            dispatcher_keys=[world.signer.public_key],
            allowed_actions=["sync_time", "clear_temp_files", "restart_service"],
        )

        def pretend(key: str) -> Callable[[Mapping[str, Any]], Outcome]:
            def run(params: Mapping[str, Any]) -> Outcome:
                self.ran.append((key, dict(params)))
                return Outcome(metrics={"files_deleted": 7} if key == "clear_temp_files" else {})

            return run

        self.executor = Executor(
            config, Journal(state), exchange, {key: pretend(key) for key in CATALOG}
        )
        self.inbox = exchange / "inbox"
        self.agent = Runner(
            Wire(self.device),
            Buffer(folder),
            exchange=Exchange(exchange),
            monotonic=lambda: self.now,
            jitter=lambda _, high: high if high > 2 else 1.0,
        )

    def tick(self) -> None:
        self.executor.step()
        self.now += 60
        self.agent.step()
        self.executor.step()
        self.now += 40
        self.agent.step()


@pytest.fixture
def scene(world: Any, tmp_path: Path) -> Any:
    class Scene:
        college = world.college()
        lab = college.add_lab("Lab A")

        def __init__(self) -> None:
            self.college.maintain("clear_temp_files", "sync_time")
            self.pc = LabComputer(world, self.college, self.lab, tmp_path)
            self.pc.tick()

    return Scene()


def with_ai_client[Result](
    world: Any, token: str, work: Callable[[Client], Awaitable[Result]]
) -> Result:
    """Connect a real MCP client to the real MCP server, which calls the real API."""

    async def connect() -> Result:
        settings = Settings(
            app_env="test", api_url="https://testserver", mcp_service_secret=SecretStr(SECRET)
        )
        app = create_server(settings, httpx.ASGITransport(app=world.app)).streamable_http_app(
            stateless_http=True, json_response=True
        )
        headers = {"Authorization": f"Bearer {token}"}
        async with (
            app.router.lifespan_context(app),
            httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), headers=headers) as http,
            Client(streamable_http_client("http://localhost:8100/mcp", http_client=http)) as mcp,
        ):
            return await work(mcp)

    result: Result = world.portal.call(connect)
    return result


def test_an_ai_proposal_becomes_a_result_only_through_a_person(world: Any, scene: Any) -> None:
    college, pc = scene.college, scene.pc
    technician = college.add(world.person("Tara Technician"), "technician")
    manager = college.add(world.person("Lee Manager"), "lab_admin")
    token = college.ai_session(technician)["token"]
    seen: list[str] = []

    async def investigate(client: Client) -> str:
        async def call(name: str, **arguments: Any) -> dict[str, Any]:
            result = await client.call_tool(name, arguments)
            assert not result.is_error, result.content
            seen.append(str(result))
            assert result.structured_content is not None
            return result.structured_content

        found = await call("list_computers")
        computer = found["computers"][0]["computer_id"]
        for name in ("get_computer", "get_metrics", "get_diagnostic_report", "compare_with_lab"):
            await call(name, computer_id=computer)
        labs = (await client.read_resource("autopilot://labs")).contents[0]
        assert scene.lab in str(labs)
        actions = await call("list_available_actions", computer_id=computer)
        assert {a["action_key"] for a in actions["actions"]} == {"clear_temp_files", "sync_time"}
        proposal = await call(
            "propose_maintenance_action",
            computer_id=computer,
            action_key="clear_temp_files",
            params={"min_age_days": 30},
            reason="The system drive is 95% full",
        )
        assert proposal["status"] == "pending_approval"
        return str(proposal["request_id"])

    request_id = with_ai_client(world, token, investigate)
    assert not any("LAB-PC01" in text or "Tara" in text for text in seen)

    # Nothing happens until a person decides, and a technician may not decide this one.
    world.dispatch()
    pc.tick()
    assert pc.ran == []
    request = college.request(request_id)
    assert college.approve(request, technician).status_code == 403
    assert college.approve(request, manager).status_code == 200

    assert world.dispatch() == 1
    pc.tick()
    pc.tick()
    assert pc.ran == [("clear_temp_files", {"min_age_days": 30})]
    done = college.request(request_id)
    assert (done["status"], done["result"]) == (
        "succeeded",
        {"code": "ok", "metrics": {"files_deleted": 7}},
    )
    assert [(e["event_type"], e["actor_type"], e["actor_name"]) for e in done["events"]][:3] == [
        ("action.requested", "ai", "Tara Technician"),
        ("action.approved", "user", "Lee Manager"),
        ("action.dispatched", "system", None),
    ]

    async def check(client: Client) -> Any:
        return await client.call_tool("get_action_request", {"request_id": request_id})

    assert with_ai_client(world, token, check).structured_content["status"] == "succeeded"


def test_a_stolen_command_is_useless(world: Any, scene: Any) -> None:
    """Whoever controls the API or the network still cannot make a computer do anything new."""
    college, pc = scene.college, scene.pc
    assert college.approve(college.ask(pc.device.id, "sync_time").json()).status_code == 200
    assert world.dispatch() == 1
    pc.tick()
    assert len(pc.ran) == 1
    row = world.sql("SELECT id, envelope FROM action_commands WHERE org_id = $1", UUID(college.id))[
        0
    ]
    # Replayed on the same computer.
    (pc.inbox / f"{row['id']}.command").write_text(row["envelope"])
    pc.executor.step()
    # Rewritten by someone who controls the database but not the dispatcher's key.
    header, payload, signature = row["envelope"].split(".")
    text = base64.urlsafe_b64decode(payload + "==").replace(b"sync_time", b"restart_computer")
    forged = base64.urlsafe_b64encode(text).decode().rstrip("=")
    (pc.inbox / f"{row['id']}.command").write_text(f"{header}.{forged}.{signature}")
    pc.executor.step()
    assert len(pc.ran) == 1
    # Sent to another computer of the same college.
    other = LabComputer(world, college, scene.lab, pc.inbox.parent.parent / "other")
    (other.inbox / f"{row['id']}.command").write_text(row["envelope"])
    other.executor.step()
    assert other.ran == []


def test_the_local_policy_wins_over_the_server(world: Any, scene: Any) -> None:
    college, pc = scene.college, scene.pc
    college.maintain("restart_computer", distinct=False)
    # The computer never offered this action, so the web app refuses it.
    refused = college.ask(pc.device.id, "restart_computer", delay_seconds=60)
    assert refused.json()["code"] == "action_not_supported"
    # Even with a server that pretends otherwise, the executor says no.
    pc.device.heartbeat(executor=True)
    request = college.ask(pc.device.id, "restart_computer", delay_seconds=60).json()
    assert college.approve(request).status_code == 200
    assert world.dispatch() == 1
    pc.tick()
    pc.tick()
    assert pc.ran == []
    done = college.request(request["id"])
    assert (done["status"], done["result"]["code"]) == ("failed", "blocked_by_policy")


def test_maintenance_can_be_stopped_until_the_last_moment(world: Any, scene: Any) -> None:
    college, pc = scene.college, scene.pc
    assert college.approve(college.ask(pc.device.id, "sync_time").json()).status_code == 200
    assert world.dispatch() == 1
    body = {"enabled": False, "reason": "Exam starts now"}
    assert college.admin.call("PUT", f"{college.path}/maintenance", body).status_code == 200
    pc.tick()
    assert pc.ran == []
