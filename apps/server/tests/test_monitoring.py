"""Agents, stored readings and the monitoring switches, against real PostgreSQL."""

import asyncio
import json
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from autopilot_server.db.context import set_organization
from autopilot_server.worker import tasks
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

pytestmark = pytest.mark.db
EngineFor = Callable[[str], AsyncEngine]


def code_of(response: Any) -> tuple[int, str]:
    return response.status_code, response.json()["code"]


def detail(college: Any, device: Any) -> Any:
    response = college.admin.get(f"{college.path}/computers/{device.id}")
    assert response.status_code == 200, response.text
    return response.json()


def open_findings(college: Any, device: Any) -> dict[str, str]:
    findings = detail(college, device)["findings"]
    return {f["kind"]: f["severity"] for f in findings if f["resolved_at"] is None}


# --- Enrollment and identity ---


def test_enrollment_puts_a_computer_in_the_tokens_lab(world: Any) -> None:
    college = world.college()
    lab = college.add_lab("Physics")
    device = world.device(college, lab, "PHY-01")
    computer = detail(college, device)
    assert (computer["lab_id"], computer["name"], computer["health"]) == (lab, "PHY-01", "waiting")
    assert ("computer.enrolled", "agent") in world.audit(college)
    stored = world.sql(
        "SELECT token_hash FROM agent_credentials WHERE org_id = $1::uuid", college.id
    )
    credential = device.http.headers["Authorization"].removeprefix("Bearer ")
    assert credential.encode() not in stored[0]["token_hash"]


def test_a_token_stops_working(world: Any) -> None:
    college = world.college()
    lab = college.add_lab("A")
    refused = (401, "invalid_enrollment_token")
    token = college.token(lab)
    assert world.new_device(token).enroll().status_code == 201
    assert code_of(world.new_device(token).enroll()) == refused  # Used up.
    assert code_of(world.new_device("ale_" + "x" * 43).enroll()) == refused

    path = f"{college.path}/labs/{lab}/enrollment-tokens"
    revoked = college.admin.post(path, {}).json()
    assert "token" not in college.admin.get(path).json()[0]
    revoke = college.admin.call("DELETE", f"{college.path}/enrollment-tokens/{revoked['id']}")
    assert revoke.status_code == 204
    assert code_of(world.new_device(revoked["token"]).enroll()) == refused

    expired = college.token(lab)
    world.sql("UPDATE enrollment_tokens SET expires_at = now() WHERE org_id = $1::uuid", college.id)
    assert code_of(world.new_device(expired).enroll()) == refused


def test_parallel_enrollments_cannot_exceed_the_limit(world: Any) -> None:
    college = world.college()
    token = college.token(college.add_lab("A"), max_uses=3)
    devices = [world.new_device(token, f"PC-{n}") for n in range(12)]
    with ThreadPoolExecutor(12) as pool:
        statuses = sorted(r.status_code for r in pool.map(lambda d: d.enroll(), devices))
    assert statuses == [201] * 3 + [401] * 9


def test_guessing_tokens_is_slowed_down(world: Any) -> None:
    world.sql(
        "INSERT INTO login_attempts (kind, subject_hash, ip) "
        "SELECT 'enroll', sha256(n::text::bytea), 'testclient' FROM generate_series(1, 300) n"
    )
    response = world.new_device("ale_" + "x" * 43).enroll()
    assert code_of(response) == (429, "rate_limited")
    assert int(response.headers["Retry-After"]) > 0


def test_a_computer_cannot_be_enrolled_twice(world: Any) -> None:
    college = world.college()
    lab = college.add_lab("A")
    first = world.device(college, lab)
    again = world.new_device(college.token(lab))
    again.fingerprint = first.fingerprint
    assert code_of(again.enroll()) == (409, "identity_conflict")
    assert first.heartbeat().status_code == 200
    # After an administrator retires the old record, it works.
    path = f"{college.path}/computers/{first.id}/retire"
    assert college.admin.post(path).status_code == 204
    again.token = college.token(lab)
    assert again.enroll().status_code == 201


def test_a_reinstalled_computer_gets_its_record_back(world: Any) -> None:
    college = world.college()
    lab = college.add_lab("A")
    college.maintain("sync_time")
    old = world.device(college, lab, "PC-07")
    old.send(*range(12), cpu_percent=99)
    old.heartbeat(executor=True)
    path = f"{college.path}/computers/{old.id}"
    college.admin.call("PATCH", path, {"display_name": "Next to the door"})
    waiting = college.ask(old.id, "sync_time").json()
    world.evaluate(college)
    assert open_findings(college, old) == {"cpu_high": "warning"}

    new = world.new_device(college.token(lab, max_uses=2, reinstall=True), "DESKTOP-X1")
    new.fingerprint = old.fingerprint
    new.http.headers["X-Agent-Fingerprint"] = old.fingerprint
    world.sql(
        "UPDATE computers SET last_seen_at = now() - interval '6 minutes' WHERE id = $1::uuid",
        old.id,
    )
    assert new.enroll().status_code == 201
    assert new.id == old.id
    assert code_of(old.heartbeat()) == (401, "credential_revoked")
    assert new.heartbeat().status_code == 200
    computer = detail(college, new)
    assert (computer["name"], computer["hostname"]) == ("Next to the door", "DESKTOP-X1")
    # The new installation has no maintenance program, and old problems are not assumed.
    assert computer["executor_version"] is None
    assert open_findings(college, new) == {}
    assert college.request(waiting["id"])["status"] == "cancelled"
    history = college.admin.get(f"{path}/metrics").json()["points"]
    assert any(point["cpu"] == 99 for point in history)
    assert ("computer.reinstalled", "agent") in world.audit(college)
    assert world.sql("SELECT count(*) FROM computers WHERE org_id = $1::uuid", college.id) == [(1,)]

    # The same token also takes a computer that is new, up to its limit.
    fresh = world.new_device(new.token, "PC-08")
    assert fresh.enroll().status_code == 201
    assert fresh.id != old.id
    assert code_of(new.enroll()) == (401, "invalid_enrollment_token")


def test_a_working_computer_cannot_be_taken_over(world: Any) -> None:
    """Two computers with the same identifiers must not take turns with one record."""
    college = world.college()
    lab = college.add_lab("A")
    device = world.device(college, lab)
    twin = world.new_device(college.token(lab, reinstall=True))
    twin.fingerprint = device.fingerprint
    refused = twin.enroll()
    assert code_of(refused) == (409, "identity_conflict")
    assert "still working" in refused.json()["detail"]
    assert device.heartbeat().status_code == 200
    # Someone who has just switched it off to reinstall it need not wait.
    assert device.shut_down().status_code == 200
    assert twin.enroll().status_code == 201
    assert twin.id == device.id


def test_a_reinstall_token_is_limited_to_its_lab(world: Any) -> None:
    college, stranger = world.college(), world.college("South College")
    lab, other = college.add_lab("A"), college.add_lab("B")
    device = world.device(college, lab)
    copy = world.new_device(college.token(other, reinstall=True))
    copy.fingerprint = device.fingerprint
    assert code_of(copy.enroll()) == (409, "identity_conflict")
    assert device.heartbeat().status_code == 200
    listed = college.admin.get(f"{college.path}/labs/{other}/enrollment-tokens").json()
    # The refused attempt did not use it up.
    assert [(t["reinstall"], t["used_count"]) for t in listed] == [(True, 0)]
    # Another organization neither reaches nor notices the record.
    copy.token = stranger.token(stranger.add_lab("A"), reinstall=True)
    assert copy.enroll().status_code == 201
    assert copy.id != device.id
    assert device.heartbeat().status_code == 200


def test_a_reinstall_token_needs_a_recent_password(world: Any) -> None:
    college = world.college()
    path = f"{college.path}/labs/{college.add_lab('A')}/enrollment-tokens"
    world.sql(
        "UPDATE sessions SET reauthenticated_at = now() - interval '1 day' "
        "WHERE user_id = $1::uuid",
        college.admin.id,
    )
    assert college.admin.post(path, {}).status_code == 201
    refused = college.admin.post(path, {"reinstall": True})
    assert code_of(refused) == (403, "reauthentication_required")


def test_a_copied_identity_is_refused_and_reported(world: Any) -> None:
    college = world.college()
    device = world.device(college, college.add_lab("A"))
    original = device.http.headers["X-Agent-Fingerprint"]
    device.http.headers["X-Agent-Fingerprint"] = "sha256:" + "0" * 64
    for response in (device.heartbeat(), device.send(1), device.processes()):
        assert code_of(response) == (409, "identity_conflict")
    device.http.headers["X-Agent-Fingerprint"] = original
    # The real computer keeps working.
    assert device.send(1).json()["accepted"] == 1
    world.evaluate(college)
    assert open_findings(college, device) == {"identity_conflict": "critical"}


def test_a_retired_computer_loses_access_at_once(world: Any) -> None:
    college = world.college()
    lab = college.add_lab("A")
    device = world.device(college, lab)
    assert code_of(college.admin.call("DELETE", f"{college.path}/labs/{lab}")) == (
        409,
        "lab_has_computers",
    )
    assert college.admin.post(f"{college.path}/computers/{device.id}/retire").status_code == 204
    assert code_of(device.heartbeat()) == (401, "credential_revoked")
    assert college.admin.get(f"{college.path}/computers/{device.id}").status_code == 404
    assert college.admin.call("DELETE", f"{college.path}/labs/{lab}").status_code == 204


def test_credentials_work_only_on_their_own_api(world: Any) -> None:
    college = world.college()
    device = world.device(college, college.add_lab("A"))
    assert device.http.get(f"/api/v1{college.path}/computers").status_code == 401
    # A signed-in browser is not an agent.
    response = college.admin.http.post("/agent/v1/heartbeat", json={"agent_version": "1"})
    assert code_of(response) == (401, "credential_revoked")


def test_agents_of_a_suspended_organization_are_refused(world: Any) -> None:
    college = world.college()
    device = world.device(college, college.add_lab("A"))
    world.sql("UPDATE organizations SET status = 'suspended' WHERE id = $1::uuid", college.id)
    assert code_of(device.heartbeat()) == (403, "organization_suspended")


# --- Ingest ---


def test_uploads_can_be_repeated(world: Any) -> None:
    college = world.college()
    device = world.device(college, college.add_lab("A"))
    assert device.send(1, 2, 3).json() == {"accepted": 3, "duplicates": 0, "rejected": 0}
    assert device.send(1, 2, 3, 4).json() == {"accepted": 1, "duplicates": 3, "rejected": 0}


def test_one_bad_sample_does_not_block_the_rest(world: Any) -> None:
    college = world.college()
    device = world.device(college, college.add_lab("A"))
    now = datetime.now(UTC).replace(second=0, microsecond=0)
    ages = {"good": 1, "too old": 26 * 60, "future": -10}
    samples: list[dict[str, Any]] = [
        {"ts": (now - timedelta(minutes=age)).isoformat(), "cpu_percent": 1}
        for age in ages.values()
    ]
    samples += [{"ts": "nonsense"}, {"ts": now.isoformat(), "cpu_percent": 900}]
    response = device.post("/metrics", {"samples": samples})
    assert response.json() == {"accepted": 1, "duplicates": 0, "rejected": 4}
    # Drives nobody could read are unknown, not empty.
    assert detail(college, device)["latest"]["disk_max_percent"] is None


def test_an_outage_of_a_whole_day_is_filled_in(world: Any) -> None:
    college = world.college()
    device = world.device(college, college.add_lab("A"))
    for start in range(1, 24 * 60, 60):
        assert device.send(*range(start, start + 60)).json()["rejected"] == 0


def test_limits_on_requests(world: Any) -> None:
    college = world.college()
    device = world.device(college, college.add_lab("A"))
    assert device.send(*range(61)).status_code == 422
    large = device.http.post("/agent/v1/metrics", content=b" " * 300_000)
    assert code_of(large) == (413, "request_too_large")
    chunked = device.http.post("/agent/v1/metrics", content=iter([b"{}"]))
    assert code_of(chunked) == (411, "length_required")
    old = device.post("/heartbeat", {"agent_version": "0.1.0", "protocol_version": 0})
    assert code_of(old) == (426, "agent_upgrade_required")
    statuses = [device.heartbeat().status_code for _ in range(45)]
    assert statuses[0] == 200 and statuses[-1] == 429


def test_extra_fields_are_never_stored(world: Any) -> None:
    college = world.college()
    device = world.device(college, college.add_lab("A"))
    college.watch("os_update")
    canary = "CANARY-asha"
    device.send(
        1,
        user=canary,
        volumes=[
            {"name": "system", "total_bytes": 10, "free_bytes": 5, "mount": f"/home/{canary}"}
        ],
    )
    device.post(
        "/snapshot",
        {
            "inventory": {"hostname": "PC", "os_version": "11", "user": canary},
            "system_processes": [{"process_key": "os_update", "state": "running", "path": canary}],
            "windows": [canary],
        },
    )
    for table in ("metric_samples", "computer_snapshots", "computers"):
        rows = world.sql(
            f"SELECT t::text AS row FROM {table} t WHERE org_id = $1::uuid",
            college.id,
        )
        assert rows and canary not in str(rows), table


# --- Switches ---


def test_monitoring_off_stores_nothing(world: Any) -> None:
    college = world.college()
    lab = college.add_lab("A")
    device = world.device(college, lab)
    token = college.token(lab)
    device.send(5, cpu_percent=50)
    college.switch(False)
    seen = detail(college, device)["last_seen_at"]
    reply = device.heartbeat().json()
    assert reply["monitoring_enabled"] is False
    off = (403, "monitoring_disabled")
    assert code_of(device.send(1)) == off
    assert code_of(device.processes(os_update="running")) == off
    assert code_of(world.new_device(token).enroll()) == off
    computer = detail(college, device)
    assert (computer["health"], computer["last_seen_at"]) == ("monitoring_off", seen)
    count = "SELECT count(*) AS n FROM metric_samples WHERE org_id = $1::uuid"
    assert world.sql(count, college.id)[0]["n"] == 1

    # An agent that was offline during the pause cannot deliver it later.
    world.sql(
        "UPDATE monitoring_pauses SET started_at = now() - interval '30 minutes' "
        "WHERE org_id = $1::uuid",
        college.id,
    )
    college.switch(True)
    assert device.send(40, 20, 10, 1).json() == {"accepted": 1, "duplicates": 0, "rejected": 3}
    events = [event for event, _ in world.audit(college)]
    assert events[-2:] == ["monitoring.disabled", "monitoring.enabled"]


def test_the_switch_waits_for_data_being_stored(world: Any) -> None:
    """Uploads racing with the switch are either stored before it or refused."""
    college = world.college()
    devices = [world.device(college, college.add_lab(str(n)), str(n)) for n in range(4)]
    with ThreadPoolExecutor(5) as pool:
        uploads = [pool.submit(d.send, n) for n in range(1, 9) for d in devices]
        off = pool.submit(college.switch, False)
        statuses = {u.result().status_code for u in uploads}
        off.result()
    assert statuses <= {202, 403}
    late = world.sql(
        "SELECT count(*) AS n FROM metric_samples m JOIN audit_events a USING (org_id) "
        "WHERE m.org_id = $1::uuid AND a.event_type = 'monitoring.disabled' "
        "AND m.received_at > a.occurred_at",
        college.id,
    )
    assert late[0]["n"] == 0


def test_processes_are_off_until_chosen_and_filtered_by_the_server(world: Any) -> None:
    college = world.college()
    device = world.device(college, college.add_lab("A"))
    everything = {"antimalware_engine": "running", "os_update": "running", "chrome": "running"}
    assert device.heartbeat().json()["config"]["process_keys"] == []
    device.processes(**everything)
    assert detail(college, device)["processes_at"] is None

    assert college.watch("os_update").status_code == 200
    assert device.heartbeat().json()["config"]["process_keys"] == ["os_update"]
    device.processes(**everything)
    processes = detail(college, device)["processes"]
    assert [p["process_key"] for p in processes] == ["os_update"]
    # The catalog allows usage only for the antivirus engine.
    assert (processes[0]["cpu_percent"], processes[0]["memory_bytes"]) == (None, None)

    assert college.watch().status_code == 200
    stored = "SELECT count(*) AS n FROM computer_snapshots WHERE org_id = $1::uuid"
    assert world.sql(stored, college.id)[0]["n"] == 0


def test_only_catalog_processes_can_be_chosen(world: Any) -> None:
    college = world.college()
    path = f"{college.path}/process-monitoring"
    for keys in (["chrome"], ["os_update", "svchost.exe"], []):
        body = {"enabled": True, "process_keys": keys, "reason": "Test"}
        assert college.admin.call("PUT", path, body).status_code == 422
    assert college.admin.get(path).json()["enabled"] is False


def test_collecting_more_needs_the_password_but_less_does_not(world: Any) -> None:
    college = world.college()
    assert college.watch("os_update", "time_service").status_code == 200
    world.sql(
        "UPDATE sessions SET reauthenticated_at = now() - interval '1 hour' "
        "WHERE user_id = $1::uuid",
        college.admin.id,
    )
    assert code_of(college.watch("os_update", "print_spooler")) == (
        403,
        "reauthentication_required",
    )
    assert college.watch("os_update").status_code == 200
    college.switch(False)
    assert college.watch().status_code == 200
    changes = [e for e, _ in world.audit(college) if e == "process_monitoring.changed"]
    assert len(changes) == 3


# --- Health, charts and reports ---


def test_a_sustained_problem_opens_a_finding_and_recovery_closes_it(
    world: Any,
) -> None:
    college = world.college()
    device = world.device(college, college.add_lab("A"))
    full = [{"name": "system", "total_bytes": 100, "free_bytes": 3}]
    device.send(*range(1, 5), volumes=full, cpu_percent=99)
    world.evaluate(college)
    assert open_findings(college, device) == {}  # Not for long enough.
    device.send(*range(5, 11), volumes=full, cpu_percent=99)
    world.evaluate(college)
    world.evaluate(college)
    assert open_findings(college, device) == {"cpu_high": "warning", "disk_full": "critical"}
    assert detail(college, device)["health"] == "critical"
    device.send(0)
    world.evaluate(college)
    assert open_findings(college, device) == {}
    computer = detail(college, device)
    assert computer["health"] == "healthy"
    assert {f["kind"] for f in computer["findings"]} == {"cpu_high", "disk_full"}


def test_old_data_never_raises_a_finding(world: Any) -> None:
    college = world.college()
    device = world.device(college, college.add_lab("A"))
    device.send(*range(20, 60), cpu_percent=100)
    world.evaluate(college)
    assert open_findings(college, device) == {}


def test_a_stopped_antivirus_engine_is_found(world: Any) -> None:
    college = world.college()
    device = world.device(college, college.add_lab("A"))
    college.watch("antimalware_engine")
    device.processes(antimalware_engine="stopped")
    world.evaluate(college)
    assert open_findings(college, device) == {"antimalware_engine_stopped": "warning"}
    device.processes(antimalware_engine="running")
    world.evaluate(college)
    assert open_findings(college, device) == {}


def test_silent_computers_become_offline(world: Any) -> None:
    college = world.college()
    lab = college.add_lab("A")
    quiet, busy = world.device(college, lab, "QUIET"), world.device(college, lab, "BUSY")
    busy.send(1)
    world.sql(
        "UPDATE computers SET last_seen_at = now() - interval '6 minutes' WHERE id = $1::uuid",
        quiet.id,
    )
    world.evaluate(college)
    counts = college.admin.get(f"{college.path}/overview").json()
    assert {c["health"]: c["count"] for c in counts} == {"offline": 1, "healthy": 1}
    search = college.admin.get(f"{college.path}/computers?health=offline").json()["items"]
    assert [c["name"] for c in search] == ["QUIET"]
    assert len(college.admin.get(f"{college.path}/computers?q=bus").json()["items"]) == 1
    assert college.admin.get(f"{college.path}/computers?q=%25").json()["items"] == []


def test_lab_roles_see_only_their_computers(world: Any) -> None:
    college = world.college()
    mine, other = college.add_lab("Mine"), college.add_lab("Other")
    here, there = world.device(college, mine, "HERE"), world.device(college, other, "THERE")
    person = college.add(world.person(), "lab_admin", mine)
    listed = person.get(f"{college.path}/computers").json()["items"]
    assert [c["name"] for c in listed] == ["HERE"]
    assert sum(c["count"] for c in person.get(f"{college.path}/overview").json()) == 1
    for suffix in ("", "/metrics", "/diagnostic-report"):
        assert person.get(f"{college.path}/computers/{there.id}{suffix}").status_code == 404
    # Moving needs rights in both labs.
    path = f"{college.path}/computers/{here.id}"
    assert person.call("PATCH", path, {"lab_id": other}).status_code == 404
    assert college.admin.call("PATCH", path, {"lab_id": other}).status_code == 200
    assert person.get(path).status_code == 404


async def test_charts_use_raw_data_then_hourly_summaries(world: Any, engine_for: EngineFor) -> None:
    def prepare() -> tuple[Any, str]:
        college = world.college()
        device = world.device(college, college.add_lab("A"))
        device.send(*range(1, 31), cpu_percent=20)
        device.send(*range(31, 61), cpu_percent=40)
        world.evaluate(college)
        return college, f"{college.path}/computers/{device.id}"

    college, path = await asyncio.to_thread(prepare)
    async with engine_for("app_worker").begin() as conn:
        await set_organization(conn, UUID(college.id))
        await tasks.roll_up(conn, UUID(college.id))
        await tasks.roll_up(conn, UUID(college.id))  # Safe to repeat.

    def check() -> None:
        for period in ("24h", "7d", "30d", "90d"):
            series = college.admin.get(f"{path}/metrics?period={period}").json()
            values = [p["cpu"] for p in series["points"]]
            assert values and all(20 <= v <= 40 for v in values), period
        report = college.admin.get(f"{path}/diagnostic-report").json()
        assert report["metrics"][0]["average"] == pytest.approx(30)
        assert report["summary"] == "No problems were found."
        assert any("System process data" in line for line in report["limitations"])

    await asyncio.to_thread(check)


async def test_housekeeping_creates_and_expires_partitions(engine_for: EngineFor) -> None:
    names = text(
        "SELECT inhrelid::regclass::text FROM pg_inherits "
        "WHERE inhparent = 'metric_samples'::regclass"
    )
    day = datetime.now(UTC).date()
    old = day - timedelta(days=20)
    async with engine_for("app_migrator").begin() as conn:
        await conn.execute(
            text(
                f"CREATE TABLE metric_samples_{old:%Y%m%d} PARTITION OF metric_samples "
                f"FOR VALUES FROM ('{old}') TO ('{old + timedelta(days=1)}')"
            )
        )
        await conn.execute(text(f"DROP TABLE metric_samples_{day + timedelta(days=7):%Y%m%d}"))
    async with engine_for("app_worker").begin() as conn:
        await tasks.Scheduler.enqueue(conn, "metrics.clean_up")
    await tasks.clean_up(engine_for("app_worker"), None)  # type: ignore[arg-type]
    async with engine_for("app_migrator").connect() as conn:
        found = set((await conn.scalars(names)).all())
    assert f"metric_samples_{old:%Y%m%d}" not in found
    assert f"metric_samples_{day + timedelta(days=7):%Y%m%d}" in found


async def test_the_scheduler_skips_paused_organizations(world: Any, engine_for: EngineFor) -> None:
    def prepare() -> tuple[str, str]:
        on, off = world.college("On"), world.college("Off")
        off.switch(False)
        return on.id, off.id

    on, off = await asyncio.to_thread(prepare)
    async with engine_for("app_worker").begin() as conn:
        await tasks.Scheduler.enqueue(conn, "health.evaluate")
        await tasks.Scheduler.enqueue(conn, "health.evaluate")
        rows = await conn.scalars(text("SELECT org_id FROM jobs WHERE kind = 'health.evaluate'"))
        found = [str(r) for r in rows]
    await asyncio.to_thread(world.sql, "DELETE FROM jobs")
    assert found.count(on) == 1
    assert off not in found


def test_the_agent_api_carries_only_signed_commands(world: Any) -> None:
    schema = world.app.openapi()
    paths = {p for p in schema["paths"] if p.startswith("/agent/")}
    names = ("enroll", "heartbeat", "metrics", "snapshot", "commands/{command_id}/events")
    assert paths == {f"/agent/v1/{p}" for p in names}
    reply = json.dumps(schema["components"]["schemas"]["HeartbeatResponse"])
    assert set(json.loads(reply)["properties"]) == {
        "server_time",
        "monitoring_enabled",
        "config",
        "command",
    }
    assert set(schema["components"]["schemas"]["Command"]["properties"]) == {
        "command_id",
        "envelope",
    }
    config = schema["components"]["schemas"]["AgentConfig"]["properties"]
    assert set(config) == {"heartbeat_seconds", "snapshot_seconds", "process_keys"}


def stop_worker(world: Any, college: Any, column: str = "health_checked_at") -> None:
    """Pretend that one of the checks last ran ten minutes ago."""
    world.sql(
        f"UPDATE organizations SET {column} = now() - interval '10 minutes', "
        "created_at = now() - interval '1 day' WHERE id = $1::uuid",
        college.id,
    )
    world.sql(
        "UPDATE computers SET created_at = now() - interval '1 day' WHERE org_id = $1::uuid",
        college.id,
    )


@pytest.mark.parametrize("column", ["health_checked_at", "alerts_checked_at"])
def test_a_stopped_worker_is_never_shown_as_healthy(world: Any, column: str) -> None:
    college = world.college()
    device = world.device(college, college.add_lab("A"))
    device.send(1, cpu_percent=99)  # Not for long enough to be a problem.
    # Just enrolled: the first check has not run yet.
    assert detail(college, device)["health"] == "waiting"
    world.evaluate(college)
    assert detail(college, device)["health"] == "healthy"
    assert college.admin.get(f"{college.path}/dashboard").json()["checks_delayed"] is False

    stop_worker(world, college, column)
    device.send(*range(11), cpu_percent=99)
    assert detail(college, device)["health"] == "unchecked"
    dashboard = college.admin.get(f"{college.path}/dashboard").json()
    assert dashboard["checks_delayed"] is True
    report = college.admin.get(f"{college.path}/computers/{device.id}/diagnostic-report").json()
    assert "delayed" in report["summary"]

    world.evaluate(college)
    assert detail(college, device)["health"] == "warning"
    assert college.admin.get(f"{college.path}/dashboard").json()["checks_delayed"] is False


def test_an_unsupported_agent_learns_who_must_upgrade(world: Any) -> None:
    college = world.college()
    device = world.device(college, college.add_lab("A"))
    body = {"agent_version": "0.1.0"}
    old = device.post("/heartbeat", {**body, "protocol_version": 0})
    assert code_of(old) == (426, "agent_upgrade_required")
    # The agent retries after a 5xx and keeps its readings.
    new = device.post("/heartbeat", {**body, "protocol_version": 99})
    assert code_of(new) == (503, "server_upgrade_required")


def test_the_previous_protocol_version_still_works(
    world: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    college = world.college()
    device = world.device(college, college.add_lab("A"))
    monkeypatch.setattr("autopilot_server.api.agent.PROTOCOL_VERSION", 2)
    assert device.heartbeat().status_code == 200
    assert device.send(1).json()["accepted"] == 1
