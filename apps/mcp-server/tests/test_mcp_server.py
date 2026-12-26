"""Also serves as the smoke test for the pinned MCP SDK."""

import pytest
from autopilot_mcp import main as entrypoint
from autopilot_mcp.server import SERVER_NAME, create_server
from mcp import Client
from starlette.testclient import TestClient


async def test_speaks_the_approved_protocol_revision() -> None:
    async with Client(create_server()) as client:
        assert client.protocol_version == "2026-07-28"
        assert client.server_info is not None
        assert client.server_info.name == SERVER_NAME


async def test_exposes_nothing_in_phase_0() -> None:
    # Growing this surface needs a deliberate review (docs/MCP_SPECIFICATION.md 4.3).
    async with Client(create_server()) as client:
        assert (await client.list_tools()).tools == []
        assert (await client.list_resources()).resources == []
        assert (await client.list_prompts()).prompts == []


def test_healthz() -> None:
    with TestClient(create_server().streamable_http_app()) as client:
        assert client.get("/healthz").json()["status"] == "ok"


@pytest.mark.parametrize("env", ["staging", "production"])
def test_refuses_to_run_without_authentication_outside_development(
    env: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("APP_ENV", env)
    monkeypatch.setattr(entrypoint.uvicorn, "run", lambda *_, **__: pytest.fail("started"))
    with pytest.raises(SystemExit, match="no authentication"):
        entrypoint.main()
