"""Requesting, approving, sending and finishing maintenance actions."""

import asyncio
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

import asyncpg
import pytest
from autopilot_server.db.context import set_organization
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine

pytestmark = pytest.mark.db
EngineFor = Callable[[str], AsyncEngine]


def code_of(response: Any) -> tuple[int, str]:
    return response.status_code, response.json()["code"]


class Scene:
    """A college with maintenance on and one ready computer."""

    def __init__(self, world: Any, *keys: str, distinct: bool | None = None) -> None:
        self.world = world
        self.college = world.college()
        self.lab = self.college.add_lab("Lab A")
        self.pc = world.device(self.college, self.lab)
        self.college.maintain(*(keys or ("sync_time",)), distinct=distinct)
        self.pc.heartbeat(executor=True)

    def approved(self, key: str = "sync_time", **params: Any) -> dict[str, Any]:
        request = self.college.ask(self.pc.id, key, **params)
        assert request.status_code == 201, request.text
        response = self.college.approve(request.json())
        assert response.status_code == 200, response.text
        return dict(response.json())

    def sent(self, key: str = "sync_time", **params: Any) -> tuple[str, str]:
        """An approved request that the computer has received: its ID and its command's."""
        request = self.approved(key, **params)
        assert self.world.dispatch() == 1
        command = self.pc.heartbeat(executor=True).json()["command"]
        return request["id"], command["command_id"]

    def status(self, request_id: str) -> tuple[str, str | None]:
        request = self.college.request(request_id)
        return request["status"], (request["result"] or {}).get("code")

    def sql(self, statement: str, *args: Any) -> None:
        self.world.sql(statement, UUID(self.college.id), *args)


# --- Switches ---


def test_a_signed_command_is_not_handed_out_while_maintenance_is_off(world: Any) -> None:
    scene = Scene(world)
    scene.approved()
    assert world.dispatch() == 1
    # Set directly, because the web app would also cancel the request.
    switch = "UPDATE organizations SET maintenance_enabled = {} WHERE id = $1"
    scene.sql(switch.format("false"))
    assert scene.pc.heartbeat(executor=True).json()["command"] is None
    scene.sql(switch.format("true"))
    assert scene.pc.heartbeat(executor=True).json()["command"] is not None


def test_everything_is_off_until_an_administrator_allows_it(world: Any) -> None:
    college = world.college()
    pc = world.device(college, college.add_lab("Lab"))
    pc.heartbeat(executor=True)
    settings = college.admin.get(f"{college.path}/maintenance").json()
    assert (settings["enabled"], settings["require_distinct_approver"]) == (False, True)
    assert not any(p["enabled"] for p in settings["policies"])
    assert len(settings["policies"]) == 6

    def ask() -> tuple[int, str]:
        return code_of(college.ask(pc.id, "sync_time"))

    assert ask() == (403, "maintenance_disabled")
    college.maintain()
    assert ask() == (403, "maintenance_disabled")  # The action itself is still off.
    college.maintain("sync_time")
    assert college.ask(pc.id, "sync_time").status_code == 201
    college.switch(False)
    assert code_of(college.ask(pc.id, "sync_time", x=1))[1] == "invalid_params"
    assert ask() == (403, "monitoring_disabled")


def test_allowing_more_needs_the_password_but_allowing_less_does_not(world: Any) -> None:
    scene = Scene(world)
    college, admin = scene.college, scene.college.admin
    world.sql("UPDATE sessions SET reauthenticated_at = now() - interval '1 hour'")

    def put(path: str, **body: Any) -> Any:
        return admin.call("PUT", f"{college.path}/{path}", {"reason": "Changed", **body})

    needed = (403, "reauthentication_required")
    assert code_of(put("maintenance", enabled=True, require_distinct_approver=False)) == needed
    assert code_of(put("action-policies/flush_dns_cache", enabled=True)) == needed
    assert code_of(put("mcp-access", enabled=True)) == needed
    assert put("action-policies/sync_time", enabled=False).status_code == 200
    assert put("maintenance", enabled=False).status_code == 200
    assert code_of(put("maintenance", enabled=True)) == needed
    assert put("mcp-access", enabled=False).status_code == 200
    assert put("action-policies/run_anything", enabled=True).status_code == 404


@pytest.mark.parametrize("switch", ["maintenance", "policy", "retire"])
def test_switching_off_cancels_everything_the_computer_does_not_have(
    world: Any, switch: str
) -> None:
    scene = Scene(world, "sync_time", "flush_dns_cache")
    college = scene.college
    waiting = college.ask(scene.pc.id, "flush_dns_cache").json()["id"]
    signed = scene.approved()["id"]
    assert world.dispatch() == 1  # Signed, but the computer has not called yet.
    if switch == "maintenance":
        body = {"enabled": False, "reason": "Exam week"}
        assert college.admin.call("PUT", f"{college.path}/maintenance", body).status_code == 200
        expected = {waiting: "cancelled", signed: "cancelled"}
    elif switch == "policy":
        body = {"enabled": False, "reason": "Exam week"}
        path = f"{college.path}/action-policies/sync_time"
        assert college.admin.call("PUT", path, body).status_code == 200
        expected = {waiting: "pending_approval", signed: "cancelled"}
    else:
        path = f"{college.path}/computers/{scene.pc.id}/retire"
        assert college.admin.post(path).status_code == 204
        expected = {waiting: "cancelled", signed: "cancelled"}
    assert {i: college.request(i)["status"] for i in expected} == expected
    if switch != "retire":
        assert scene.pc.heartbeat(executor=True).json()["command"] is None


# --- Requests ---


@pytest.mark.parametrize(
    ("key", "params"),
    [
        ("sync_time", {"command": "whoami"}),
        ("clear_temp_files", {}),
        ("clear_temp_files", {"min_age_days": 0}),
        ("clear_temp_files", {"min_age_days": "7; rm -rf /"}),
        ("clear_temp_files", {"min_age_days": 30, "path": "/home"}),
        ("restart_service", {"service_key": "sshd"}),
        ("restart_service", {"service_key": "print_spooler && whoami"}),
        ("restart_computer", {"delay_seconds": 0}),
        ("restart_computer", {"delay_seconds": True}),
    ],
)
def test_parameters_outside_the_catalog_are_refused(
    world: Any, key: str, params: dict[str, Any]
) -> None:
    scene = Scene(world, key)
    assert code_of(scene.college.ask(scene.pc.id, key, **params)) == (422, "invalid_params")


@pytest.mark.parametrize("key", ["run_command", "sync_time; whoami", "powershell", ""])
def test_actions_outside_the_catalog_do_not_exist(world: Any, key: str) -> None:
    scene = Scene(world)
    assert code_of(scene.college.ask(scene.pc.id, key)) == (422, "validation_failed")


def test_a_computer_must_have_the_maintenance_program(world: Any) -> None:
    scene = Scene(world)
    path = f"{scene.college.path}/computers/{scene.pc.id}/available-actions"

    def look() -> tuple[str | None, list[str]]:
        found = scene.college.admin.get(path).json()
        return found["blocked_by"], [a["action_key"] for a in found["actions"]]

    assert look() == (None, ["sync_time"])
    scene.pc.heartbeat(executor={"flush_dns_cache": 1})
    assert look() == (None, [])
    assert code_of(scene.college.ask(scene.pc.id, "sync_time")) == (409, "action_not_supported")
    scene.pc.heartbeat(executor={"sync_time": 2})
    assert code_of(scene.college.ask(scene.pc.id, "sync_time")) == (409, "action_not_supported")
    scene.pc.heartbeat()
    assert look() == ("executor_not_installed", [])
    assert code_of(scene.college.ask(scene.pc.id, "sync_time")) == (409, "executor_not_installed")


def test_identical_requests_are_not_repeated(world: Any) -> None:
    scene = Scene(world, "clear_temp_files")
    ask = scene.college.ask
    with ThreadPoolExecutor(4) as pool:
        calls = [
            pool.submit(ask, scene.pc.id, "clear_temp_files", min_age_days=30) for _ in range(4)
        ]
        codes = sorted(call.result().status_code for call in calls)
    assert codes == [201, 409, 409, 409]
    assert ask(scene.pc.id, "clear_temp_files", min_age_days=31).status_code == 201


# --- Approval ---

APPROVALS = [
    ("sync_time", {}, (403, 200, 200, 200)),
    ("restart_service", {"service_key": "print_spooler"}, (403, 403, 200, 200)),
    ("restart_computer", {"delay_seconds": 300}, (403, 403, 403, 200)),
]


@pytest.mark.parametrize(("key", "params", "expected"), APPROVALS)
def test_the_risk_decides_who_may_approve(
    world: Any, key: str, params: dict[str, Any], expected: tuple[int, ...]
) -> None:
    scene = Scene(world, key)
    college = scene.college
    asker = college.add(world.person(), "technician")
    people = [
        college.add(world.person(), "viewer"),
        college.add(world.person(), "technician"),
        college.add(world.person(), "lab_admin"),
        college.admin,
    ]
    for person, wanted in zip(people, expected, strict=True):
        request = college.ask(scene.pc.id, key, asker, **params).json()
        shown = person.get(f"{college.path}/action-requests/{request['id']}").json()
        assert shown["can_approve"] == (wanted == 200)
        response = college.approve(request, person)
        assert response.status_code == wanted, response.text
        if wanted == 200:
            assert response.json()["decision"]["self_approved"] is False
        path = f"{college.path}/action-requests/{request['id']}/cancel"
        assert college.admin.post(path).status_code == 200


def test_a_high_risk_action_needs_two_people_and_a_fresh_password(world: Any) -> None:
    scene = Scene(world, "restart_computer")
    college = scene.college
    second = college.add(world.person(), "org_admin").enable_mfa()
    request = college.ask(scene.pc.id, "restart_computer", delay_seconds=300).json()
    assert (request["can_approve"], request["approval_blocked_by"]) == (False, "own_request")
    assert code_of(college.approve(request)) == (403, "distinct_approver_required")
    world.sql("UPDATE sessions SET reauthenticated_at = now() - interval '11 minutes'")
    assert code_of(college.approve(request, second)) == (403, "reauthentication_required")
    body = {"password": "correct horse battery"}
    assert second.post("/auth/reauthenticate", body).status_code in (200, 204)
    approved = college.approve(request, second)
    assert approved.status_code == 200, approved.text
    assert approved.json()["decision"]["by_name"] == second.name


def test_a_single_administrator_can_relax_the_two_person_rule(world: Any) -> None:
    scene = Scene(world, "restart_computer", distinct=False)
    request = scene.approved("restart_computer", delay_seconds=60)
    assert request["decision"]["self_approved"] is True


def test_an_approval_covers_only_what_was_shown(world: Any) -> None:
    scene = Scene(world)
    request = scene.college.ask(scene.pc.id, "sync_time").json()
    changed = {**request, "request_hash": "sha256:" + "0" * 64}
    assert code_of(scene.college.approve(changed)) == (409, "request_changed")
    assert scene.college.approve(request).status_code == 200
    assert code_of(scene.college.approve(request)) == (409, "invalid_state")
    path = f"{scene.college.path}/action-requests/{request['id']}/reject"
    response = scene.college.admin.post(path, {"comment": "Too late"})
    assert code_of(response) == (409, "invalid_state")


def test_two_people_cannot_both_decide(world: Any) -> None:
    scene = Scene(world)
    college = scene.college
    other = college.add(world.person(), "lab_admin")
    request = college.ask(scene.pc.id, "sync_time").json()
    path = f"{college.path}/action-requests/{request['id']}/reject"
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(college.approve, request)
        second = pool.submit(other.post, path, {"comment": "Not during class"})
        codes = sorted([first.result().status_code, second.result().status_code])
    assert codes == [200, 409]


def test_requests_stay_inside_a_persons_labs(world: Any) -> None:
    scene = Scene(world)
    college = scene.college
    outsider = college.add(world.person(), "lab_admin", college.add_lab("Lab B"))
    request = college.ask(scene.pc.id, "sync_time").json()
    path = f"{college.path}/action-requests"
    assert outsider.get(path).json()["items"] == []
    assert outsider.get(f"{path}/{request['id']}").status_code == 404
    assert college.approve(request, outsider).status_code == 404
    assert outsider.post(f"{path}/{request['id']}/cancel").status_code == 404
    assert college.ask(scene.pc.id, "sync_time", outsider).status_code == 404


def test_technicians_cancel_only_their_own_requests(world: Any) -> None:
    scene = Scene(world, "sync_time", "flush_dns_cache")
    college = scene.college
    technician = college.add(world.person(), "technician")
    own = college.ask(scene.pc.id, "sync_time", technician).json()["id"]
    other = college.ask(scene.pc.id, "flush_dns_cache").json()["id"]
    path = f"{college.path}/action-requests"
    assert technician.post(f"{path}/{own}/cancel").json()["status"] == "cancelled"
    assert technician.post(f"{path}/{other}/cancel").status_code == 403


def test_support_staff_can_look_but_not_touch(world: Any) -> None:
    scene = Scene(world)
    college = scene.college
    support = world.support()
    asked = {"organization_slug": college.slug, "reason": "Ticket 1234 printing", "minutes": 30}
    assert support.post("/support/requests", asked).status_code == 202
    grant = college.admin.get(f"{college.path}/support-access").json()["items"][0]["id"]
    path = f"{college.path}/support-access/{grant}/approve"
    assert college.admin.post(path, {"minutes": 30}).status_code == 204
    request = college.ask(scene.pc.id, "sync_time").json()
    assert support.get(f"{college.path}/action-requests").status_code == 200
    assert college.approve(request, support).status_code == 403
    assert college.ask(scene.pc.id, "sync_time", support).status_code == 403
    body = {"label": "Laptop", "scopes": ["computers:read"]}
    assert support.post(f"{college.path}/mcp-sessions", body).status_code == 403


# --- Dispatch ---


def test_a_whole_action_from_request_to_result(world: Any) -> None:
    scene = Scene(world, "clear_temp_files")
    request_id, command_id = scene.sent("clear_temp_files", min_age_days=30)
    pc, college = scene.pc, scene.college
    assert scene.status(request_id) == ("dispatched", None)
    # Offered again until the computer says that it accepted.
    assert pc.heartbeat(executor=True).json()["command"]["command_id"] == command_id
    assert pc.report(command_id, "accepted").status_code == 202
    assert pc.heartbeat(executor=True).json()["command"] is None
    assert scene.status(request_id) == ("running", None)
    college.switch(False)  # The result still counts while monitoring is off.
    assert pc.report(command_id, "succeeded", files_deleted=3, secret=9).status_code == 202
    done = college.request(request_id)
    assert done["status"] == "succeeded"
    assert done["result"] == {"code": "ok", "metrics": {"files_deleted": 3}}
    # Repeats and late events change nothing.
    for status in ("accepted", "succeeded", "failed", "unknown", "rejected"):
        assert pc.report(command_id, status).status_code == 202
    assert college.request(request_id)["status"] == "succeeded"
    assert [e["event_type"] for e in done["events"]] == [
        "action.requested",
        "action.approved",
        "action.dispatched",
        "action.delivered",
        "action.accepted",
        "action.succeeded",
    ]
    assert [e["actor_type"] for e in done["events"]] == [
        "user",
        "user",
        "system",
        "agent",
        "agent",
        "agent",
    ]


def test_nothing_is_signed_without_an_approval(world: Any) -> None:
    scene = Scene(world)
    request = scene.college.ask(scene.pc.id, "sync_time").json()
    assert world.dispatch() == 0
    path = f"{scene.college.path}/action-requests/{request['id']}/reject"
    assert scene.college.admin.post(path, {"comment": "Not now"}).status_code == 200
    assert world.dispatch() == 0
    assert scene.pc.heartbeat(executor=True).json()["command"] is None


def test_one_command_at_a_time_on_each_computer(world: Any) -> None:
    scene = Scene(world, "sync_time", "flush_dns_cache")
    scene.approved("sync_time")
    second = scene.approved("flush_dns_cache")["id"]
    assert world.dispatch() == 1
    assert world.dispatch() == 0
    command_id = scene.pc.heartbeat(executor=True).json()["command"]["command_id"]
    scene.pc.report(command_id, "failed", "failed")
    assert world.dispatch() == 1
    assert scene.status(second)[0] == "dispatched"


def test_two_dispatchers_send_one_command(world: Any) -> None:
    scene = Scene(world)
    request_id = scene.approved()["id"]
    with ThreadPoolExecutor(3) as pool:
        assert sum(pool.map(lambda _: world.dispatch(), range(3))) == 1
    count = world.sql(
        "SELECT count(*) FROM action_commands WHERE action_request_id = $1", UUID(request_id)
    )
    assert count[0][0] == 1


# Each breaks one rule after the approval. The dispatcher must notice.
BROKEN = {
    "action_off": "UPDATE action_policies SET enabled = false WHERE org_id = $1",
    "maintenance_off": "UPDATE organizations SET maintenance_enabled = false WHERE id = $1",
    "computer_retired": "UPDATE computers SET status = 'retired' WHERE org_id = $1",
    "approver_lost_access": "UPDATE role_assignments SET role = 'viewer' WHERE org_id = $1",
    "approval_invalid": "UPDATE action_approvals SET request_hash = 'sha256:x' WHERE org_id = $1",
    "action_not_supported": "UPDATE computers SET executor_actions = '{}' WHERE org_id = $1",
}


@pytest.mark.parametrize("code", BROKEN)
def test_the_dispatcher_checks_every_rule_again(world: Any, code: str) -> None:
    scene = Scene(world)
    request_id = scene.approved()["id"]
    scene.sql(BROKEN[code])
    assert world.dispatch() == 0
    assert scene.status(request_id) == ("cancelled", code)


def test_a_disabled_approver_does_not_count(world: Any) -> None:
    scene = Scene(world)
    college = scene.college
    approver = college.add(world.person(), "lab_admin")
    request = college.ask(scene.pc.id, "sync_time").json()
    assert college.approve(request, approver).status_code == 200
    world.sql("UPDATE users SET status = 'disabled' WHERE email = $1", approver.email)
    assert world.dispatch() == 0
    assert scene.status(request["id"]) == ("cancelled", "approver_lost_access")


def test_the_two_person_rule_is_checked_again_too(world: Any) -> None:
    scene = Scene(world, "restart_computer", distinct=False)
    request_id = scene.approved("restart_computer", delay_seconds=60)["id"]
    scene.college.maintain(distinct=True)
    assert world.dispatch() == 0
    assert scene.status(request_id) == ("cancelled", "distinct_approver_required")


@pytest.mark.parametrize(
    "change",
    [
        "params = '{\"min_age_days\": 7}'",
        "action_key = 'sync_time'",
        "risk = 'low'",
        "action_version = 2",
    ],
)
def test_a_request_edited_behind_our_back_never_runs(world: Any, change: str) -> None:
    scene = Scene(world, "clear_temp_files", "sync_time")
    request_id = scene.approved("clear_temp_files", min_age_days=30)["id"]
    # Even a database administrator has to switch the guard off first.
    statement = f"UPDATE action_requests SET {change} WHERE org_id = $1"
    with pytest.raises(asyncpg.RaiseError, match="cannot be changed"):
        scene.sql(statement)
    world.sql(
        f"DO $$ BEGIN SET LOCAL session_replication_role = replica; "
        f"UPDATE action_requests SET {change} WHERE id = '{request_id}'; END $$"
    )
    assert world.dispatch() == 0
    assert scene.status(request_id) == ("cancelled", "action_changed")


@pytest.mark.parametrize(
    "state",
    [
        "UPDATE computers SET last_seen_at = now() - interval '3 minutes' WHERE org_id = $1",
        "UPDATE computers SET executor_seen_at = now() - interval '3 minutes' WHERE org_id = $1",
        "UPDATE organizations SET monitoring_enabled = false WHERE id = $1",
        "UPDATE organizations SET status = 'suspended' WHERE id = $1",
    ],
)
def test_an_approved_action_waits_while_the_computer_cannot_answer(world: Any, state: str) -> None:
    scene = Scene(world)
    request_id = scene.approved()["id"]
    scene.sql(state)
    assert world.dispatch() == 0
    status = world.sql("SELECT status FROM action_requests WHERE id = $1", UUID(request_id))
    assert status[0][0] == "approved"


# --- Expiry and silence ---


@pytest.mark.parametrize("approve", [False, True])
def test_requests_and_approvals_expire(world: Any, approve: bool) -> None:
    scene = Scene(world)
    request = scene.college.ask(scene.pc.id, "sync_time").json()
    if approve:
        scene.college.approve(request)
    scene.sql(
        "UPDATE action_requests SET expires_at = now() - interval '1 second' WHERE org_id = $1"
    )
    if not approve:
        assert code_of(scene.college.approve(request)) == (409, "invalid_state")
    assert world.dispatch() == 0
    assert scene.status(request["id"]) == ("expired", "expired")


PAST = "now() - interval '6 minutes'"
AGE = (
    "UPDATE action_commands SET issued_at = issued_at - $2::interval, "
    "expires_at = expires_at - $2::interval WHERE org_id = $1"
)


def test_a_command_that_never_left_is_signed_again(world: Any) -> None:
    scene = Scene(world)
    request_id = scene.approved()["id"]
    assert world.dispatch() == 1
    scene.sql(AGE, timedelta(minutes=6))
    # Expired commands are never handed out.
    assert scene.pc.heartbeat(executor=True).json()["command"] is None
    assert world.dispatch() == 0
    assert scene.status(request_id) == ("approved", None)
    assert world.dispatch() == 1
    rows = world.sql(
        "SELECT attempt, outcome FROM action_commands WHERE action_request_id = $1 "
        "ORDER BY attempt",
        UUID(request_id),
    )
    assert [tuple(r) for r in rows] == [(1, "lapsed"), (2, None)]


def test_a_delivered_command_without_an_answer_is_never_sent_again(world: Any) -> None:
    scene = Scene(world)
    request_id, command_id = scene.sent()
    scene.sql(AGE, timedelta(minutes=6))
    world.dispatch()
    assert scene.status(request_id)[0] == "dispatched"  # An answer may still be on its way.
    scene.sql(AGE, timedelta(minutes=2))
    assert world.dispatch() == 0
    assert scene.status(request_id) == ("unknown", "no_reply")
    assert world.dispatch() == 0
    # A late answer still tells the truth.
    scene.pc.report(command_id, "accepted")
    assert scene.status(request_id)[0] == "unknown"
    scene.pc.report(command_id, "succeeded")
    assert scene.status(request_id) == ("succeeded", "ok")


def test_a_command_that_never_finishes_becomes_unknown(world: Any) -> None:
    scene = Scene(world)
    request_id, command_id = scene.sent()
    scene.pc.report(command_id, "accepted")
    world.dispatch()
    assert scene.status(request_id)[0] == "running"
    scene.sql(
        "UPDATE action_commands SET accepted_at = now() - interval '6 minutes' WHERE org_id = $1"
    )
    world.dispatch()
    assert scene.status(request_id) == ("unknown", "no_result")


# --- Results ---


def test_a_refusal_ends_the_request(world: Any) -> None:
    scene = Scene(world)
    request_id, command_id = scene.sent()
    scene.pc.report(command_id, "rejected", "blocked_by_policy")
    assert scene.status(request_id) == ("failed", "blocked_by_policy")


def test_a_computer_cannot_put_its_own_text_into_a_result(world: Any) -> None:
    scene = Scene(world)
    request_id, command_id = scene.sent()
    scene.pc.report(command_id, "failed", "rahul_was_here", students=12)
    done = scene.college.request(request_id)
    assert done["result"] == {"code": "other", "metrics": {}}
    assert "rahul" not in str(done)


def test_a_computer_can_only_answer_for_itself(world: Any) -> None:
    scene = Scene(world)
    other = world.device(scene.college, scene.lab, "LAB-PC02")
    request_id, command_id = scene.sent()
    assert other.heartbeat(executor=True).json()["command"] is None
    assert other.report(command_id, "succeeded").status_code == 404
    assert scene.pc.report(str(uuid4()), "succeeded").status_code == 404
    stranger = Scene(world).pc
    assert stranger.report(command_id, "succeeded").status_code == 404
    assert scene.status(request_id)[0] == "dispatched"


def test_a_computer_without_the_maintenance_program_gets_no_command(world: Any) -> None:
    scene = Scene(world)
    scene.approved()
    assert world.dispatch() == 1
    assert scene.pc.heartbeat().json()["command"] is None


# --- The database's own rules ---


async def attempt(engine: AsyncEngine, org_id: str, *statements: str) -> None:
    async with engine.begin() as conn:
        await set_organization(conn, UUID(org_id))
        for statement in statements:
            await conn.execute(text(statement))


@pytest.mark.parametrize(
    ("decision", "approved_hash"), [("approved", "'sha256:other'"), ("rejected", "request_hash")]
)
async def test_the_database_compares_the_approval_with_the_request(
    world: Any, engine_for: EngineFor, decision: str, approved_hash: str
) -> None:
    scene = await asyncio.to_thread(Scene, world)
    request = (await asyncio.to_thread(scene.college.ask, scene.pc.id, "sync_time")).json()
    api, org = engine_for("app_api"), scene.college.id
    where = f"WHERE id = '{request['id']}'"
    await attempt(
        api,
        org,
        "INSERT INTO action_approvals (org_id, action_request_id, decision, decided_by, "
        "decider_role, request_hash, self_approved) SELECT org_id, id, "
        f"'{decision}', requested_by, 'org_admin', {approved_hash}, true "
        f"FROM action_requests {where}",
    )
    with pytest.raises(DBAPIError, match="matching approval"):
        await attempt(api, org, f"UPDATE action_requests SET status = 'approved' {where}")


async def test_the_database_refuses_shortcuts(world: Any, engine_for: EngineFor) -> None:
    scene = await asyncio.to_thread(Scene, world)
    request = (await asyncio.to_thread(scene.college.ask, scene.pc.id, "sync_time")).json()
    api, dispatcher = engine_for("app_api"), engine_for("app_dispatcher")
    org, where = scene.college.id, f"WHERE id = '{request['id']}'"
    command = (
        "INSERT INTO action_commands (id, org_id, computer_id, action_request_id, attempt, "
        "envelope, key_id, issued_at, expires_at) SELECT uuidv7(), org_id, computer_id, id, 1, "
        "'x', 'x', now(), now() + interval '1 minute' FROM action_requests"
    )
    for engine, statement, message in (
        (api, f"UPDATE action_requests SET status = 'approved' {where}", "matching approval"),
        (dispatcher, f"UPDATE action_requests SET status = 'approved' {where}", "matching"),
        (api, f"UPDATE action_requests SET status = 'dispatched' {where}", "cannot go from"),
        (api, f"UPDATE action_requests SET status = 'succeeded' {where}", "cannot go from"),
        (
            api,
            f"UPDATE action_requests SET expires_at = expires_at + interval '1 hour' {where}",
            "cannot be extended",
        ),
        (dispatcher, command, "needs an approved request"),
    ):
        with pytest.raises(DBAPIError, match=message):
            await attempt(engine, org, statement)
    assert (await asyncio.to_thread(scene.college.approve, request)).status_code == 200
    with pytest.raises(DBAPIError, match="only the dispatcher"):
        await attempt(api, org, f"UPDATE action_requests SET status = 'dispatched' {where}")
    with pytest.raises(DBAPIError, match="permission denied"):
        await attempt(api, org, command)
    for statement in (
        "UPDATE action_requests SET expires_at = now()",
        "UPDATE action_approvals SET decision = 'approved'",
        "INSERT INTO action_approvals DEFAULT VALUES",
        "UPDATE organizations SET maintenance_enabled = true",
    ):
        with pytest.raises(DBAPIError, match="permission denied"):
            await attempt(dispatcher, org, statement)
