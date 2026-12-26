"""The AI API must stay narrow: no names, no approval, no execution, no other college."""

import base64
import json
import re
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import jwt
import pytest
from autopilot_contracts import ai as ai_schemas
from autopilot_server.api.ai import short_os
from autopilot_server.tokens import SCOPES, AiToken, TokenSigner, exchanged_expiry
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.routing import iter_route_contexts
from fastapi.testclient import TestClient
from pydantic import BaseModel

pytestmark = pytest.mark.db
ORIGIN = "https://testserver"
SECRET = "test-service-secret-that-is-long-enough"  # noqa: S105 - test value


class Client:
    """The MCP server, as the API sees it."""

    def __init__(self, world: Any, token: str) -> None:
        self.http = TestClient(world.app, base_url=ORIGIN)
        self.http.portal = world.portal
        self.token = token

    def exchange(self, token: str | None = None, secret: str = SECRET) -> Any:
        return self.http.post(
            "/internal/v1/token-exchange",
            json={"subject_token": token or self.token},
            headers={"Authorization": f"Bearer {secret}"},
        )

    def call(self, method: str, path: str, body: Any = None, token: str | None = None) -> Any:
        if token is None:
            exchanged = self.exchange()
            if exchanged.status_code != 200:
                return exchanged
            token = exchanged.json()["access_token"]
        headers = {"Authorization": f"Bearer {token}"}
        return self.http.request(method, f"/ai/v1{path}", json=body, headers=headers)

    def get(self, path: str) -> Any:
        return self.call("GET", path)

    def propose(self, computer_id: str, key: str = "sync_time", **params: Any) -> Any:
        body = {
            "computer_id": computer_id,
            "action_key": key,
            "params": params,
            "reason": "The clock is wrong",
        }
        return self.call("POST", "/action-proposals", body)


def code_of(response: Any) -> tuple[int, str]:
    return response.status_code, response.json()["code"]


@pytest.fixture
def scene(world: Any) -> Any:
    class Scene:
        college = world.college()
        lab = college.add_lab("Lab A")
        pc = world.device(college, lab)
        technician = college.add(world.person(), "technician")

        def client(self, by: Any = None, *scopes: str) -> Client:
            return Client(world, self.college.ai_session(by or self.technician, *scopes)["token"])

    made = Scene()
    made.college.maintain("sync_time", "flush_dns_cache", "clear_temp_files")
    made.pc.heartbeat(executor=True)
    return made


# --- What it can do ---


def test_the_ai_api_is_exactly_this(world: Any) -> None:
    # A new route needs a security review. Nothing here approves, sends or changes settings.
    routes = {
        (method, context.path)
        for context in iter_route_contexts(world.app.routes)
        if (context.path or "").startswith("/ai/")
        for method in context.methods or ()
    }
    assert routes == {
        ("GET", "/ai/v1/labs"),
        ("GET", "/ai/v1/labs/{lab_id}"),
        ("GET", "/ai/v1/computers"),
        ("GET", "/ai/v1/computers/{computer_id}/alerts"),
        ("GET", "/ai/v1/computers/{computer_id}/summary"),
        ("GET", "/ai/v1/computers/{computer_id}/system-processes"),
        ("GET", "/ai/v1/computers/{computer_id}/metric-summary"),
        ("GET", "/ai/v1/computers/{computer_id}/lab-comparison"),
        ("GET", "/ai/v1/computers/{computer_id}/diagnostic-report"),
        ("GET", "/ai/v1/computers/{computer_id}/available-actions"),
        ("GET", "/ai/v1/computers/{computer_id}/action-history"),
        ("GET", "/ai/v1/action-requests/{request_id}"),
        ("POST", "/ai/v1/action-proposals"),
    }


def test_no_answer_has_a_field_for_a_name_or_an_address() -> None:
    fields = {
        name
        for model in vars(ai_schemas).values()
        if isinstance(model, type) and issubclass(model, BaseModel) and model is not BaseModel
        for name in model.model_fields
    }
    # Reviewed on 2026-12-26. `title` comes from fixed catalogs in the code.
    assert not {f for f in fields if re.search(r"name|host|ip$|addr|email|user|label|text", f)}


def test_nothing_that_identifies_people_or_computers_leaves(world: Any, scene: Any) -> None:
    college = scene.college
    lab = college.add_lab("CANARY-LAB")
    pc = world.device(college, lab, "CANARY-HOST")
    path = f"{college.path}/computers/{pc.id}"
    college.admin.call("PATCH", path, {"display_name": "CANARY-DISPLAY"})
    world.sql(
        "UPDATE computers SET os_version = 'Windows 11 CANARY-OS 10.0.26200' WHERE id = $1",
        UUID(pc.id),
    )
    technician = college.add(world.person("CANARY PERSON"), "technician")
    college.watch("print_spooler")
    pc.processes(print_spooler="stopped")
    pc.send(1, 2, 3, cpu_percent=95)
    pc.heartbeat(executor=True)
    request = college.admin.post(
        f"{path}/action-requests", {"action_key": "sync_time", "reason": "CANARY-REASON"}
    ).json()["id"]
    client = scene.client(technician)
    answers = []
    for context in iter_route_contexts(world.app.routes):
        target = (context.path or "").removeprefix("/ai/v1")
        if not (context.path or "").startswith("/ai/") or context.methods != {"GET"}:
            continue
        target = target.replace("{lab_id}", lab).replace("{computer_id}", pc.id)
        response = client.get(target.replace("{request_id}", request))
        assert response.status_code == 200, (target, response.text)
        answers.append(response.text)
    assert len(answers) == 12
    everything = " ".join(answers)
    assert "canary" not in everything.lower()
    assert technician.email not in everything
    assert "26200" not in everything
    assert '"os":"Windows 11"' in everything
    # Times are relative, so they cannot be matched with other records.
    assert not re.search(r"20\d\d-\d\d-\d\dT", everything)


def test_a_summary_describes_the_computer(world: Any, scene: Any) -> None:
    scene.pc.send(*range(1, 11), cpu_percent=95)
    world.evaluate(scene.college)
    client = scene.client()
    labs = client.get("/labs").json()
    assert labs == [
        {"lab_id": scene.lab, "computer_count": 1, "computers_by_health": {"warning": 1}}
    ]
    problems = client.get(f"/labs/{scene.lab}").json()["open_problems"]
    assert [(p["kind"], p["computer_count"]) for p in problems] == [("cpu_high", 1)]
    assert client.get("/computers?health=healthy").json()["computers"] == []
    summary = client.get(f"/computers/{scene.pc.id}/summary").json()
    assert summary["latest"]["cpu_percent"] == 95
    assert summary["open_findings"][0]["kind"] == "cpu_high"
    metrics = client.get(f"/computers/{scene.pc.id}/metric-summary?window=1h").json()["metrics"]
    assert [(m["metric"], m["sample_count"]) for m in metrics] == [
        ("cpu", 10),
        ("memory", 10),
        ("disk", 10),
    ]
    report = client.get(f"/computers/{scene.pc.id}/diagnostic-report").json()
    assert report["summary"] == "Something needs attention."


def test_a_comparison_needs_enough_other_computers(world: Any, scene: Any) -> None:
    scene.pc.send(1, 2, cpu_percent=90)
    client = scene.client()
    path = f"/computers/{scene.pc.id}/lab-comparison"
    for number in range(5):
        assert client.get(path).json() == {"compared_computers": None, "metrics": []}
        world.device(scene.college, scene.lab, f"PC{number}").send(1, 2, cpu_percent=10 + number)
    found = client.get(path).json()
    assert found["compared_computers"] == 5
    assert found["metrics"][0] == {"metric": "cpu", "this_computer": 90, "lab_median": 12}


@pytest.mark.parametrize(
    ("stored", "shown"),
    [
        ("Windows 11 10.0.26200", "Windows 11"),
        ("Windows Server 2025", "Windows Server 2025"),
        ("Ubuntu 24.04.1 LTS", "Ubuntu 24"),
        ("Rahul's Linux", None),
        ("rahul@Windows 11", "Windows 11"),
    ],
)
def test_only_known_systems_are_named(stored: str, shown: str | None) -> None:
    assert short_os(stored) == shown


# --- Proposals ---


def test_a_proposal_always_waits_for_a_person(world: Any, scene: Any) -> None:
    client = scene.client()
    response = client.propose(scene.pc.id)
    assert response.status_code == 201, response.text
    proposal = response.json()
    assert (proposal["status"], proposal["proposed_by"]) == ("pending_approval", "ai")
    assert world.dispatch() == 0
    assert scene.pc.heartbeat(executor=True).json()["command"] is None
    again = client.propose(scene.pc.id).json()
    assert (again["request_id"], again["already_open"]) == (proposal["request_id"], True)

    shown = scene.college.request(proposal["request_id"])
    assert (shown["requester_type"], shown["risk"]) == ("ai", "low")
    assert shown["events"][0]["actor_type"] == "ai"
    assert scene.college.approve(shown).status_code == 200
    assert world.dispatch() == 1
    found = client.get(f"/action-requests/{proposal['request_id']}").json()
    assert found["status"] == "dispatched"


def test_the_person_behind_an_ai_client_cannot_approve_its_high_risk_proposal(
    world: Any, scene: Any
) -> None:
    scene.college.maintain("restart_computer")
    client = scene.client(scene.college.admin)
    response = client.propose(scene.pc.id, "restart_computer", delay_seconds=300)
    shown = scene.college.request(response.json()["request_id"])
    assert code_of(scene.college.approve(shown)) == (403, "distinct_approver_required")


def test_proposals_are_limited_and_checked(scene: Any) -> None:
    client = scene.client()
    for key, params in (
        ("run_command", {}),
        ("sync_time", {"command": "whoami"}),
        ("clear_temp_files", {"min_age_days": 1}),
    ):
        response = client.propose(scene.pc.id, key, **params)
        assert code_of(response) == (422, "invalid_params"), key
    assert code_of(client.propose(scene.pc.id, "restart_computer", delay_seconds=60)) == (
        403,
        "maintenance_disabled",
    )
    for days in (10, 11, 12):
        response = client.propose(scene.pc.id, "clear_temp_files", min_age_days=days)
        assert response.status_code == 201
    limited = client.propose(scene.pc.id, "clear_temp_files", min_age_days=13)
    assert code_of(limited) == (409, "proposal_limit_reached")
    waiting = scene.college.admin.get(f"{scene.college.path}/action-requests").json()["items"]
    assert len(waiting) == 3


# --- Who gets in ---


def test_an_ai_token_opens_nothing_else(world: Any, scene: Any) -> None:
    client = scene.client()
    short = client.exchange().json()["access_token"]
    request = scene.college.ask(scene.pc.id, "sync_time").json()
    path = f"/api/v1{scene.college.path}/action-requests/{request['id']}/approve"
    for token in (client.token, short):
        headers = {"Authorization": f"Bearer {token}", "Origin": ORIGIN}
        body = {"request_hash": request["request_hash"]}
        assert client.http.post(path, json=body, headers=headers).status_code == 401
        assert client.http.get("/api/v1/me", headers=headers).status_code == 401
        beat = client.http.post("/agent/v1/heartbeat", json={"agent_version": "1"}, headers=headers)
        assert beat.status_code == 401
    # The token of the client itself is not accepted, only an exchanged one.
    assert code_of(client.call("GET", "/labs", token=client.token)) == (401, "invalid_token")
    # And an exchanged one cannot be exchanged again to live longer.
    assert code_of(client.exchange(short)) == (401, "invalid_token")


def test_a_browser_session_is_not_an_ai_client(scene: Any) -> None:
    assert scene.college.admin.http.get("/ai/v1/labs").status_code == 401
    assert scene.college.admin.http.get("/internal/v1/jwks.json").status_code == 401


def test_internal_routes_need_the_service_secret(world: Any, scene: Any) -> None:
    client = scene.client()
    assert client.exchange(secret="wrong").status_code == 401  # noqa: S106
    assert client.exchange(secret="").status_code == 401
    good = {"Authorization": f"Bearer {SECRET}"}
    keys = client.http.get("/internal/v1/jwks.json", headers=good).json()["keys"]
    assert [set(k) for k in keys] == [{"kty", "crv", "x", "kid", "alg", "use"}]


def forge(world: Any, client: Client, **changes: Any) -> str:
    claims = jwt.decode(client.token, options={"verify_signature": False})
    return jwt.encode(claims | changes, world.app.state.token_signer._key, algorithm="EdDSA")


def test_forged_and_altered_tokens_are_refused(world: Any, scene: Any) -> None:
    client = scene.client(None, "computers:read")
    header, payload, signature = client.token.split(".")
    claims = jwt.decode(client.token, options={"verify_signature": False})
    public = base64.urlsafe_b64decode(world.app.state.token_signer.jwks()["keys"][0]["x"] + "=")
    none = base64.urlsafe_b64encode(json.dumps({"alg": "none"}).encode()).decode().rstrip("=")
    more = json.dumps(claims | {"scope": " ".join(SCOPES)}).encode()
    bad = {
        "another key": jwt.encode(claims, Ed25519PrivateKey.generate(), algorithm="EdDSA"),
        "public key as secret": jwt.encode(claims, public, algorithm="HS256"),
        "no signature": f"{none}.{payload}.",
        "altered": f"{header}.{base64.urlsafe_b64encode(more).decode().rstrip('=')}.{signature}",
        "expired": forge(world, client, exp=datetime.now(UTC) - timedelta(seconds=1)),
        "other audience": forge(world, client, aud="something-else"),
        "other issuer": forge(world, client, iss="something-else"),
        "unknown session": forge(world, client, sid=str(uuid4())),
        "another person": forge(world, client, sub=scene.college.admin.id),
        # Correctly signed, but the stored session never had this scope.
        "more scopes": forge(world, client, scope="computers:read actions:propose"),
        "nonsense": "a.b.c",
    }
    for name, token in bad.items():
        assert code_of(client.exchange(token)) == (401, "invalid_token"), name
    assert client.exchange().status_code == 200


def test_scopes_limit_what_a_client_can_do(scene: Any) -> None:
    pc = scene.pc.id
    needs = {
        "computers:read": "/labs",
        "metrics:read": f"/computers/{pc}/metric-summary",
        "actions:read": f"/computers/{pc}/available-actions",
    }
    for scope in needs:
        client = scene.client(None, scope)
        for needed, path in needs.items():
            assert client.get(path).status_code == (200 if needed == scope else 403), (scope, path)
        assert code_of(client.propose(pc)) == (403, "insufficient_scope")


def test_an_ai_client_loses_access_at_once(world: Any, scene: Any) -> None:
    college, technician = scene.college, scene.technician
    client = scene.client()
    short = client.exchange().json()["access_token"]

    def labs() -> tuple[int, Any]:
        response = client.call("GET", "/labs", token=short)
        return response.status_code, response.json()["code"] if response.is_error else None

    def switch(path: str, enabled: bool) -> None:
        body = {"enabled": enabled, "reason": "Exam week"}
        assert college.admin.call("PUT", f"{college.path}/{path}", body).status_code == 200

    assert labs() == (200, None)
    switch("monitoring", False)
    assert labs() == (403, "monitoring_disabled")
    switch("monitoring", True)
    roles = f"{college.path}/members/{technician.id}/roles"
    college.admin.call("PUT", roles, {"roles": [{"role": "viewer"}]})
    assert labs() == (403, "permission_denied")
    college.admin.call("PUT", roles, {"roles": [{"role": "technician"}]})
    assert labs() == (200, None)
    # The switch counts by itself, even if the session were not revoked with it.
    flip = "UPDATE organizations SET mcp_access_enabled = {} WHERE id = $1"
    world.sql(flip.format("false"), UUID(college.id))
    assert labs() == (403, "ai_disabled")
    world.sql(flip.format("true"), UUID(college.id))
    switch("mcp-access", False)
    assert labs()[0] == 401
    switch("mcp-access", True)
    assert labs()[0] == 401  # Turning it on again does not bring old sessions back.

    client = scene.client()
    short = client.exchange().json()["access_token"]
    world.sql("UPDATE users SET status = 'disabled' WHERE email = $1", technician.email)
    assert labs()[0] == 401


def test_people_manage_their_own_ai_sessions(world: Any, scene: Any) -> None:
    college = scene.college
    path = f"{college.path}/mcp-sessions"
    other = college.add(world.person("Other Person"), "technician")
    mine = college.ai_session(scene.technician)
    assert "token" not in json.dumps(scene.technician.get(path).json())
    assert other.get(path).json() == []
    assert other.call("DELETE", f"{path}/{mine['id']}").status_code == 404
    assert [s["id"] for s in college.admin.get(path).json()] == [mine["id"]]
    client = Client(world, mine["token"])
    assert client.get("/labs").status_code == 200
    assert college.admin.call("DELETE", f"{path}/{mine['id']}").status_code == 204
    assert client.get("/labs").status_code == 401
    for _ in range(5):
        college.ai_session(other)
    response = other.post(path, {"label": "Sixth", "scopes": ["computers:read"]})
    assert code_of(response) == (409, "limit_reached")


def test_ai_access_is_off_at_first_and_has_its_own_consent(world: Any) -> None:
    college = world.college()
    settings = college.admin.get(college.path).json()
    assert (settings["mcp_access_enabled"], settings["ai_diagnosis_enabled"]) == (False, False)
    body = {"label": "Laptop", "scopes": ["computers:read"]}
    response = college.admin.post(f"{college.path}/mcp-sessions", body)
    assert code_of(response) == (403, "ai_disabled")


def test_an_ai_client_sees_only_its_owners_labs(world: Any, scene: Any) -> None:
    college = scene.college
    other_lab = college.add_lab("Lab B")
    other_pc = world.device(college, other_lab, "PC2")
    other_pc.heartbeat(executor=True)
    limited = college.add(world.person(), "technician", other_lab)
    # Looking at Lab A in the web app does not let their AI client look there.
    roles = [{"role": "viewer", "lab_id": scene.lab}, {"role": "technician", "lab_id": other_lab}]
    college.admin.call("PUT", f"{college.path}/members/{limited.id}/roles", {"roles": roles})
    client = scene.client(limited)
    assert [lab["lab_id"] for lab in client.get("/labs").json()] == [other_lab]
    assert [c["computer_id"] for c in client.get("/computers").json()["computers"]] == [other_pc.id]
    request = college.ask(scene.pc.id, "sync_time").json()["id"]

    stranger = world.college("South College")
    outside = Client(world, stranger.ai_session()["token"])
    for reader in (client, outside):
        for path in (
            f"/labs/{scene.lab}",
            f"/computers/{scene.pc.id}/summary",
            f"/computers/{scene.pc.id}/system-processes",
            f"/computers/{scene.pc.id}/metric-summary",
            f"/computers/{scene.pc.id}/lab-comparison",
            f"/computers/{scene.pc.id}/diagnostic-report",
            f"/computers/{scene.pc.id}/available-actions",
            f"/computers/{scene.pc.id}/action-history",
            f"/action-requests/{request}",
        ):
            assert reader.get(path).status_code == 404, path
        assert reader.propose(scene.pc.id).status_code == 404
    assert outside.get("/computers").json()["computers"] == []


def test_every_call_is_on_record_even_a_refused_one(world: Any, scene: Any) -> None:
    client = scene.client()
    client.get(f"/computers/{scene.pc.id}/summary")
    client.get(f"/computers/{uuid4()}/summary")
    events = [e for e in world.audit(scene.college) if e == ("mcp.request", "ai")]
    assert len(events) == 2


def test_a_client_in_a_loop_is_slowed_down(
    world: Any, scene: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(world.app.state.ai_limiter, "_per_minute", 2)
    client, other = scene.client(), scene.client()
    codes = [client.get("/labs").status_code for _ in range(4)]
    # The minute may change once in between.
    assert 429 in codes
    assert other.get("/labs").status_code == 200


def test_tokens_die_with_their_session() -> None:
    signer = TokenSigner("x" * 32)
    ends = datetime.now(UTC) + timedelta(seconds=30)
    token = AiToken(uuid4(), uuid4(), uuid4(), frozenset({"computers:read"}))
    assert signer.verify(signer.issue(token, "autopilot-mcp", ends), "autopilot-mcp") == token
    assert exchanged_expiry(ends) == ends
