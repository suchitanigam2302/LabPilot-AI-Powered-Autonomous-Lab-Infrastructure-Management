"""Requests must never wait for a connection that another waiting request holds."""

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import httpx
import pytest
from autopilot_server.api.main import create_app
from fastapi.testclient import TestClient

pytestmark = pytest.mark.db
PASSWORD = "correct horse battery"  # noqa: S105 - test value


@pytest.fixture
def narrow(world: Any) -> Iterator[Any]:
    """The same world with one database connection, so needing a second one always fails."""
    app = create_app(world.settings(database_connections=1))
    with TestClient(app, base_url="https://testserver") as main:
        yield type(world)(app, main.portal)


def test_no_request_needs_two_connections(narrow: Any) -> None:
    # Registration, second factor, organization, lab and enrollment.
    college = narrow.college()
    lab = college.add_lab("A")
    device = narrow.device(college, lab)
    assert device.heartbeat().status_code == 200
    college.add(narrow.person(), "viewer")

    # Signing in, confirming a password and changing it.
    admin = college.admin
    admin.forget_used_codes()
    assert admin.login().status_code == 200
    assert admin.post("/auth/mfa/verify", {"code": admin.code()}).status_code == 200
    admin.refresh_csrf()
    assert admin.post("/auth/reauthenticate", {"password": PASSWORD}).status_code == 204
    body = {"current_password": PASSWORD, "new_password": "a different phrase"}
    assert admin.call("PUT", "/me/password", body).status_code == 204

    # A copied computer, which is refused but recorded.
    device.http.headers["X-Agent-Fingerprint"] = "sha256:" + "0" * 64
    assert device.heartbeat().status_code == 409
    row = narrow.sql("SELECT identity_conflict_at FROM computers WHERE id = $1::uuid", device.id)[0]
    assert row["identity_conflict_at"] is not None


def ai_client(world: Any, college: Any) -> Any:
    session = college.ai_session()
    secret = world.settings().mcp_service_secret.get_secret_value()
    exchanged = world.http.post(
        "/internal/v1/token-exchange",
        json={"subject_token": session["token"]},
        headers={"Authorization": f"Bearer {secret}"},
    )
    assert exchanged.status_code == 200, exchanged.text
    return {"Authorization": f"Bearer {exchanged.json()['access_token']}"}


@pytest.mark.parametrize("connections", [1, 15])
def test_many_ai_requests_at_once_all_succeed(world: Any, connections: int) -> None:
    app = create_app(world.settings(database_connections=connections))
    with TestClient(app, base_url="https://testserver") as http:
        crowd = type(world)(app, http.portal)
        crowd.http = http
        college = crowd.college()
        college.add_lab("A")
        headers = ai_client(crowd, college)
        with ThreadPoolExecutor(40) as pool:
            replies = list(pool.map(lambda _: http.get("/ai/v1/labs", headers=headers), range(40)))
    assert [r.status_code for r in replies] == [200] * 40
    assert all(len(r.json()) == 1 for r in replies)
    assert crowd.audit(college).count(("mcp.request", "ai")) == 40


def test_support_requests_need_one_connection(narrow: Any) -> None:
    college, support = narrow.college(), narrow.support()
    body = {"organization_slug": college.slug, "reason": "Ticket 4711: no data", "minutes": 60}
    asked = support.post("/support/requests", body)
    assert asked.status_code < 300, asked.text
    path = f"{college.path}/support-access"
    grant = college.admin.get(path).json()["items"][0]["id"]
    assert college.admin.post(f"{path}/{grant}/approve", {"minutes": 30}).status_code == 204
    assert support.get(f"{college.path}/labs").status_code == 200
    assert ("support.request", "support") in narrow.audit(college)


def test_a_full_pool_is_reported_as_busy(narrow: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    pool = narrow.app.state.engine.sync_engine.pool
    monkeypatch.setattr(pool, "_timeout", 0.1)

    async def hold_and_ask() -> Any:
        async with narrow.app.state.engine.connect():
            transport = httpx.ASGITransport(narrow.app)
            async with httpx.AsyncClient(transport=transport, base_url="https://testserver") as c:
                return await c.post("/agent/v1/heartbeat", json={"agent_version": "1"})

    response = narrow.portal.call(hold_and_ask)
    # Agents and the MCP server treat this as "try again", never as a refusal.
    assert (response.status_code, response.json()["code"]) == (503, "busy")
    assert response.headers["Retry-After"] == "5"
