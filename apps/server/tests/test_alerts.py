"""Alert rules: exactly the expected alerts, once each."""

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from autopilot_server.alerts import Window, is_offline, opened_at, over_limit
from autopilot_server.api.dashboard import find_outages
from autopilot_server.api.schemas import HealthCount, LabSummary

NOW = datetime(2026, 12, 21, 10, 0, tzinfo=UTC)  # A Monday, 15:30 in India.
RULE = {"duration_minutes": 10, "threshold": 90, "recovery_threshold": 80}
HOURS = {"mon": {"opens": "09:00", "closes": "17:00"}}


@pytest.mark.parametrize(
    ("window", "active", "expected"),
    [
        (Window(10, 95, 96), False, True),
        (Window(8, 95, 96), False, False),
        (Window(10, 40, 96), False, False),
        (Window(10, 85, 85), False, False),
        (Window(10, 85, 85), True, True),
        (Window(10, 70, 79), True, False),
        (Window(0, None, None), True, True),
        (Window(0, None, None), False, False),
    ],
)
def test_limits_and_recovery(window: Window, active: bool, expected: bool) -> None:
    assert over_limit(RULE, window, active) is expected


@pytest.mark.parametrize(
    ("clock", "opened"),
    [
        ("2026-12-21T03:29", None),
        ("2026-12-21T03:30", "2026-12-21T03:30"),
        ("2026-12-21T11:29", "2026-12-21T03:30"),
        ("2026-12-21T11:30", None),
        ("2026-12-22T06:00", None),
    ],
)
def test_operating_hours_use_the_labs_clock(clock: str, opened: str | None) -> None:
    now = datetime.fromisoformat(clock).replace(tzinfo=UTC)
    expected = datetime.fromisoformat(opened).replace(tzinfo=UTC) if opened else None
    assert opened_at(HOURS, "Asia/Kolkata", now) == expected


@pytest.mark.parametrize(
    ("silent_minutes", "hours", "now", "resumed_minutes", "active", "expected"),
    [
        (11, {}, NOW, None, False, True),
        (9, {}, NOW, None, False, False),
        (11, HOURS, NOW, None, False, True),
        # Closed: computers are supposed to be off.
        (600, HOURS, NOW + timedelta(hours=8), None, False, False),
        # Just opened: people are still switching computers on.
        (900, HOURS, datetime(2026, 12, 21, 3, 35, tzinfo=UTC), None, False, False),
        (900, HOURS, datetime(2026, 12, 21, 3, 41, tzinfo=UTC), None, False, True),
        # Monitoring just came back on.
        (600, {}, NOW, 5, False, False),
        (600, {}, NOW, 13, False, True),
        # An open alert ends only when the computer reports again.
        (600, HOURS, NOW + timedelta(hours=8), None, True, True),
        (1, {}, NOW, None, True, False),
    ],
)
def test_offline(
    silent_minutes: int,
    hours: Any,
    now: datetime,
    resumed_minutes: int | None,
    active: bool,
    expected: bool,
) -> None:
    computer = {
        "last_seen_at": now - timedelta(minutes=silent_minutes),
        "operating_hours": hours,
        "timezone": "Asia/Kolkata",
    }
    resumed = now - timedelta(minutes=resumed_minutes) if resumed_minutes else None
    assert is_offline(computer, 10, active, now, resumed) is expected


@pytest.mark.parametrize(("offline", "total", "found"), [(2, 2, 0), (3, 5, 1), (3, 6, 0)])
def test_a_lab_that_goes_silent_together_is_one_outage(
    offline: int, total: int, found: int
) -> None:
    lab = LabSummary(
        id="01a2b25d-b922-7b07-a798-aeec9af8ecbd",  # type: ignore[arg-type]
        name="Lab A",
        location="",
        computers=total,
        health=[HealthCount(health="offline", count=offline)],
        reporting=0,
        cpu_percent=None,
        memory_percent=None,
        disk_max_percent=None,
        active_alerts=offline,
    )
    assert len(find_outages([lab])) == found


# --- With the database ---


def code(response: Any) -> tuple[int, str]:
    return response.status_code, response.json()["code"]


def active(college: Any, **filters: str) -> list[dict[str, Any]]:
    query = "&".join(["status=open&status=acknowledged", *(f"{k}={v}" for k, v in filters.items())])
    found: list[dict[str, Any]] = college.admin.get(f"{college.path}/alerts?{query}").json()[
        "items"
    ]
    return found


@pytest.mark.db
def test_each_scenario_opens_exactly_its_alert_once(world: Any) -> None:
    college = world.college()
    college.watch("antimalware_engine")
    lab = college.add_lab("Lab A")
    healthy = world.device(college, lab, "HEALTHY")
    busy = world.device(college, lab, "BUSY")
    memory = world.device(college, lab, "MEMORY")
    disk = world.device(college, lab, "DISK")
    virus = world.device(college, lab, "VIRUS")
    late = world.device(college, lab, "LATE")
    past = range(0, 12)
    healthy.send(*past)
    busy.send(*past, cpu_percent=97)
    memory.send(*past, memory_percent=94)
    disk.send(*past, volumes=[{"name": "system", "total_bytes": 100, "free_bytes": 4}])
    virus.send(*past)
    virus.processes(antimalware_engine="stopped")
    # An old problem that arrives late is history, not an alert.
    late.send(*range(200, 230), cpu_percent=99)
    world.evaluate(college)
    world.sql(
        "UPDATE health_findings SET opened_at = now() - interval '6 minutes' WHERE org_id = $1",
        college.id,
    )
    # Repeating the check, as after a restart of the worker, changes nothing.
    for _ in range(3):
        world.evaluate(college)
    assert sorted((a["computer_name"], a["rule"]["metric"]) for a in active(college)) == [
        ("BUSY", "cpu_percent"),
        ("DISK", "disk_max_percent"),
        ("MEMORY", "memory_percent"),
        ("VIRUS", "service_down"),
    ]
    alert = active(college, computer_id=busy.id)[0]
    assert (alert["trigger_value"], alert["severity"], alert["status"]) == (97, "warning", "open")

    # Recovery ends it, and a new problem opens a new one.
    busy.send(0, cpu_percent=5)
    world.sql("UPDATE metric_samples SET cpu_percent = 5 WHERE computer_id = $1", busy.id)
    world.evaluate(college)
    assert active(college, computer_id=busy.id) == []
    ended = college.admin.get(f"{college.path}/alerts/{alert['id']}").json()
    assert (ended["status"], ended["resolution"]) == ("resolved", "recovered")


@pytest.mark.db
def test_offline_respects_operating_hours_and_the_dashboard_groups_an_outage(world: Any) -> None:
    college = world.college()
    open_lab, closed_lab = college.add_lab("Open"), college.add_lab("Closed")
    today = datetime.now(UTC).strftime("%a").lower()
    other = "mon" if today != "mon" and today != "sun" else "wed"
    hours = {other: {"opens": "09:00", "closes": "10:00"}}
    path = f"{college.path}/labs/{closed_lab}"
    assert college.admin.call("PATCH", path, {"operating_hours": hours}).status_code == 200
    devices = [world.device(college, open_lab, f"OPEN-{n}") for n in range(3)]
    world.device(college, closed_lab, "CLOSED-1")
    world.sql(
        "UPDATE computers SET last_seen_at = now() - interval '20 minutes' WHERE org_id = $1",
        college.id,
    )
    world.evaluate(college)
    assert {a["lab_name"] for a in active(college)} == {"Open"}
    dashboard = college.admin.get(f"{college.path}/dashboard").json()
    assert dashboard["outages"] == [
        {"lab_id": open_lab, "lab_name": "Open", "offline": 3, "computers": 3}
    ]
    assert dashboard["alerts"] == {"critical": 3, "warning": 0, "info": 0}
    devices[0].heartbeat()
    world.evaluate(college)
    assert len(active(college)) == 2

    # Off means that nothing is watched, so nothing can be a current problem.
    college.switch(False)
    assert active(college) == []
    world.evaluate(college)
    assert active(college) == []


@pytest.mark.db
def test_who_may_acknowledge_and_manage_rules(world: Any) -> None:
    college = world.college()
    mine, other = college.add_lab("Mine"), college.add_lab("Other")
    viewer = college.add(world.person(), "viewer")
    technician = college.add(world.person("Tara"), "technician", mine)
    manager = college.add(world.person(), "lab_admin", mine)
    pc, hidden = world.device(college, mine), world.device(college, other, "HIDDEN")
    for device in (pc, hidden):
        device.send(*range(12), cpu_percent=99)
    world.evaluate(college)
    alerts = {a["computer_name"]: a["id"] for a in active(college)}
    path = f"{college.path}/alerts"

    assert [a["computer_name"] for a in technician.get(path).json()["items"]] == ["LAB-PC01"]
    assert technician.get(f"{path}/{alerts['HIDDEN']}").status_code == 404
    assert technician.post(f"{path}/{alerts['HIDDEN']}/acknowledge").status_code == 404
    assert viewer.post(f"{path}/{alerts['LAB-PC01']}/acknowledge").status_code == 403
    taken = technician.post(f"{path}/{alerts['LAB-PC01']}/acknowledge").json()
    assert (taken["status"], taken["acknowledged_by_name"]) == ("acknowledged", "Tara")
    again = technician.post(f"{path}/{alerts['LAB-PC01']}/acknowledge")
    assert code(again) == (409, "invalid_state")
    # An acknowledged alert stays the only one.
    world.evaluate(college)
    assert len(active(college, computer_id=pc.id)) == 1

    rules = f"{college.path}/alert-rules"
    rule = {
        "name": "Very busy",
        "metric": "cpu_percent",
        "threshold": 98,
        "recovery_threshold": 90,
        "severity": "critical",
    }
    assert viewer.post(rules, rule).status_code == 403
    assert technician.post(rules, rule | {"lab_id": mine}).status_code == 403
    assert manager.post(rules, rule).status_code == 403
    assert manager.post(rules, rule | {"lab_id": other}).status_code == 404
    created = manager.post(rules, rule | {"lab_id": mine})
    assert created.status_code == 201, created.text
    shared = next(r for r in manager.get(rules).json() if r["lab_id"] is None)
    assert shared["can_manage"] is False
    assert manager.call("PATCH", f"{rules}/{shared['id']}", {"enabled": False}).status_code == 403
    assert manager.call("DELETE", f"{rules}/{shared['id']}").status_code == 403
    # Also with the role for every lab: rules of the whole organization need its administrator.
    chief = college.add(world.person(), "lab_admin")
    assert chief.post(rules, rule).status_code == 403
    assert chief.call("PATCH", f"{rules}/{shared['id']}", {"enabled": False}).status_code == 403

    world.evaluate(college)
    found = {(a["computer_name"], a["rule"]["name"]) for a in active(college)}
    assert ("LAB-PC01", "Very busy") in found and ("HIDDEN", "Very busy") not in found
    # Changing a rule ends its alerts, and their history keeps the old limit.
    target = f"{rules}/{created.json()['id']}"
    changed = manager.call("PATCH", target, {"threshold": 100, "recovery_threshold": 99})
    assert changed.status_code == 200
    world.evaluate(college)
    assert ("LAB-PC01", "Very busy") not in {
        (a["computer_name"], a["rule"]["name"]) for a in active(college)
    }
    old = next(
        a for a in college.admin.get(path).json()["items"] if a["rule"]["name"] == "Very busy"
    )
    assert (old["rule"]["threshold"], old["resolution"]) == (98, "rule_changed")
    assert manager.call("DELETE", target).status_code == 204
    assert manager.call("DELETE", target).status_code == 404
    kinds = [kind for kind, _ in world.audit(college)]
    for kind in ("alert.acknowledged", "alert_rule.created", "alert_rule.updated"):
        assert kind in kinds


@pytest.mark.db
@pytest.mark.parametrize(
    "changes",
    [
        {"threshold": 101},
        {"recovery_threshold": 95},
        {"threshold": None},
        {"metric": "offline"},
        {"metric": "service_down", "threshold": None, "recovery_threshold": None},
        {"service_key": "print_spooler"},
        {"duration_minutes": 1},
        {"metric": "browser_history"},
        {"name": "a\u0000b"},
        {"command": "x"},
    ],
)
def test_impossible_rules_are_refused(world: Any, changes: dict[str, Any]) -> None:
    college = world.college()
    rule = {
        "name": "Busy",
        "metric": "cpu_percent",
        "threshold": 90,
        "recovery_threshold": 80,
        "severity": "warning",
    }
    assert college.admin.post(f"{college.path}/alert-rules", rule | changes).status_code == 422


@pytest.mark.db
def test_moving_and_retiring_a_computer_ends_its_alerts(world: Any) -> None:
    college = world.college()
    first, second = college.add_lab("First"), college.add_lab("Second")
    rule = {
        "name": "First only",
        "lab_id": first,
        "metric": "cpu_percent",
        "threshold": 95,
        "recovery_threshold": 80,
        "severity": "info",
    }
    assert college.admin.post(f"{college.path}/alert-rules", rule).status_code == 201
    pc = world.device(college, first)
    pc.send(*range(12), cpu_percent=99)
    world.evaluate(college)
    assert len(active(college)) == 2
    path = f"{college.path}/computers/{pc.id}"
    assert college.admin.call("PATCH", path, {"lab_id": second}).status_code == 200
    world.evaluate(college)
    assert [a["rule"]["name"] for a in active(college)] == ["Processor busy"]
    assert college.admin.post(f"{path}/retire").status_code == 204
    assert active(college) == []


@pytest.mark.db
def test_the_dashboard_counts_only_the_callers_labs(world: Any) -> None:
    college = world.college()
    mine, other = college.add_lab("Mine"), college.add_lab("Other")
    technician = college.add(world.person(), "technician", mine)
    pc, hidden = world.device(college, mine), world.device(college, other, "HIDDEN")
    pc.send(*range(12), cpu_percent=20)
    hidden.send(*range(12), cpu_percent=99)
    college.maintain("sync_time", "clear_temp_files")
    for device, key in ((pc, "clear_temp_files"), (pc, "sync_time"), (hidden, "sync_time")):
        device.heartbeat(executor=True)
        params = {"min_age_days": 30} if key == "clear_temp_files" else {}
        assert college.ask(device.id, key, **params).status_code == 201
    world.evaluate(college)

    whole = college.admin.get(f"{college.path}/dashboard").json()
    assert (whole["computers"], whole["pending_requests"], whole["pending_for_you"]) == (2, 3, 3)
    assert whole["cpu_percent"] == 59.5
    assert [c["name"] for c in whole["attention"]] == ["HIDDEN"]

    part = technician.get(f"{college.path}/dashboard")
    assert "HIDDEN" not in part.text and "Other" not in part.text
    seen = part.json()
    assert (seen["computers"], seen["cpu_percent"], seen["attention"]) == (1, 20, [])
    # The technician may decide on the low-risk request only.
    assert (seen["pending_requests"], seen["pending_for_you"]) == (2, 1)
    assert seen["alerts"] == {"critical": 0, "warning": 0, "info": 0}

    trend = technician.get(f"{college.path}/dashboard/metrics").json()["points"]
    assert trend and all(point["cpu"] == 20 for point in trend)
    lab = technician.get(f"{college.path}/dashboard/metrics?lab_id={other}")
    assert lab.status_code == 404
    everything = college.admin.get(f"{college.path}/dashboard/metrics?lab_id={other}").json()
    assert all(point["cpu"] == 99 for point in everything["points"])
