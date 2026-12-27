"""Alert rules: exactly the expected alerts, once each."""

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from autopilot_server.alerts import Window, is_offline, is_outage, opened_at, over_limit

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
        "shut_down_at": None,
        "operating_hours": hours,
        "timezone": "Asia/Kolkata",
    }
    resumed = now - timedelta(minutes=resumed_minutes) if resumed_minutes else None
    assert is_offline(computer, 10, active, now, resumed) is expected
    # A computer that said goodbye is never missed.
    computer["shut_down_at"] = computer["last_seen_at"]
    assert is_offline(computer, 10, active, now, resumed) is False


@pytest.mark.parametrize(
    ("offline", "expected", "active", "outage"),
    [
        (2, 2, False, False),
        (3, 5, False, True),
        (3, 6, False, False),
        # It ends only when nearly all are back, so the rest do not flood the list.
        (6, 30, True, True),
        (5, 30, True, False),
        (2, 3, True, False),
    ],
)
def test_a_lab_that_goes_silent_together_is_one_outage(
    offline: int, expected: int, active: bool, outage: bool
) -> None:
    assert is_outage(offline, expected, active) is outage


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


def go_silent(world: Any, *devices: Any, minutes: int = 20) -> None:
    for device in devices:
        world.sql(
            "UPDATE computers SET last_seen_at = now() - make_interval(mins => $2) "
            "WHERE id = $1::uuid",
            device.id,
            minutes,
        )


def closed_today() -> dict[str, Any]:
    """Opening hours on one day that is neither today nor tomorrow anywhere."""
    day = (datetime.now(UTC) + timedelta(days=3)).strftime("%a").lower()
    return {day: {"opens": "09:00", "closes": "10:00"}}


@pytest.mark.db
def test_offline_alerts_wait_for_opening_hours(world: Any) -> None:
    college = world.college()
    labs = {
        "Open": college.add_lab("Open"),
        "Closed": college.add_lab("Closed", closed_today()),
        "Unknown": college.add_lab("Unknown", None),
    }
    go_silent(world, *(world.device(college, lab, name) for name, lab in labs.items()))
    world.evaluate(college)
    assert [(a["lab_name"], a["severity"]) for a in active(college)] == [("Open", "warning")]
    summaries = college.admin.get(f"{college.path}/dashboard").json()["labs"]
    assert {lab["name"]: lab["hours_known"] for lab in summaries} == {
        "Open": True,
        "Closed": True,
        "Unknown": False,
    }
    # The alert starts to work as soon as someone answers.
    path = f"{college.path}/labs/{labs['Unknown']}"
    assert college.admin.get(path).json()["operating_hours"] is None
    renamed = college.admin.call("PATCH", path, {"location": "Second floor"})
    assert renamed.json()["operating_hours"] is None
    assert college.admin.call("PATCH", path, {"operating_hours": {}}).status_code == 200
    world.evaluate(college)
    assert {a["lab_name"] for a in active(college)} == {"Open", "Unknown"}


@pytest.mark.db
def test_an_evening_shutdown_opens_no_alerts(world: Any) -> None:
    college = world.college()
    lab = college.add_lab("Lab A")
    devices = [world.device(college, lab, f"PC-{n}") for n in range(4)]
    for device in devices:
        device.heartbeat(executor=True)
        assert device.shut_down().status_code == 200
    go_silent(world, *devices, minutes=600)
    world.evaluate(college)
    assert active(college) == []
    dashboard = college.admin.get(f"{college.path}/dashboard").json()
    assert dashboard["health"] == [{"health": "switched_off", "count": 4}]
    assert (dashboard["outages"], dashboard["attention"]) == ([], [])
    path = f"{college.path}/computers/{devices[0].id}"
    # The goodbye says nothing about the maintenance program, so it is still known.
    assert college.admin.get(path).json()["executor_version"] == "0.1.0"
    report = college.admin.get(f"{path}/diagnostic-report").json()
    assert "switched off" in report["summary"]

    # The next contact counts again, and so does the silence after it.
    devices[0].heartbeat()
    assert college.admin.get(path).json()["health"] == "waiting"
    go_silent(world, devices[0])
    world.evaluate(college)
    assert [a["computer_name"] for a in active(college)] == ["PC-0"]


@pytest.mark.db
def test_a_lab_outage_is_one_alert(world: Any) -> None:
    college = world.college()
    lab, other = college.add_lab("Physics"), college.add_lab("Chemistry")
    technician = college.add(world.person(), "technician", lab)
    outsider = college.add(world.person(), "technician", other)
    devices = [world.device(college, lab, f"PC-{n}") for n in range(5)]
    world.device(college, other, "CHEM-1")

    # One computer alone is a warning.
    go_silent(world, devices[0])
    world.evaluate(college)
    [single] = active(college)
    assert (single["computer_name"], single["severity"]) == ("PC-0", "warning")

    # The power fails. The others are not yet silent for the full ten minutes.
    go_silent(world, *devices[1:4], minutes=9)
    world.sql(
        "UPDATE computers SET last_seen_at = last_seen_at - interval '10 seconds' "
        "WHERE org_id = $1::uuid",
        college.id,
    )
    for _ in range(3):
        world.evaluate(college)
    [outage] = active(college)
    assert (outage["computer_id"], outage["computer_name"]) == (None, None)
    assert (outage["lab_id"], outage["lab_name"]) == (lab, "Physics")
    assert (outage["severity"], outage["trigger_value"]) == ("critical", 4)
    old = college.admin.get(f"{college.path}/alerts/{single['id']}").json()
    assert (old["status"], old["resolution"]) == ("resolved", "lab_outage")
    for person in (college.admin, technician):
        dashboard = person.get(f"{college.path}/dashboard").json()
        assert dashboard["outages"] == [
            {"lab_id": lab, "lab_name": "Physics", "offline": 4, "computers": 5}
        ]
        assert dashboard["alerts"] == {"critical": 1, "warning": 0, "info": 0}
    rules = college.admin.get(f"{college.path}/alert-rules").json()
    assert sum(rule["active_alerts"] for rule in rules) == 1

    # Only people of this lab see it and can take it.
    path = f"{college.path}/alerts/{outage['id']}"
    assert outsider.get(path).status_code == 404
    assert outsider.post(f"{path}/acknowledge").status_code == 404
    assert "Physics" not in outsider.get(f"{college.path}/dashboard").text
    listed = technician.get(f"{college.path}/alerts?lab_id={lab}").json()["items"]
    assert outage["id"] in [a["id"] for a in listed]
    assert technician.post(f"{path}/acknowledge").json()["status"] == "acknowledged"
    # There is no computer to diagnose.
    college.enable_ai()
    asked = college.diagnose(devices[0].id, alert_id=outage["id"])
    assert asked.status_code == 404

    # When the power returns, the outage ends and what is still missing is a single fault.
    for device in devices[1:]:
        device.heartbeat()
    world.evaluate(college)
    assert [(a["computer_name"], a["severity"]) for a in active(college)] == [("PC-0", "warning")]
    assert technician.get(path).json()["resolution"] == "recovered"

    # Off means that nothing is watched, so nothing can be a current problem.
    college.switch(False)
    assert active(college) == []
    world.evaluate(college)
    assert active(college) == []


@pytest.mark.db
def test_an_outage_ends_when_its_lab_is_emptied(world: Any) -> None:
    college = world.college()
    lab, other = college.add_lab("Old"), college.add_lab("New", None)
    devices = [world.device(college, lab, f"PC-{n}") for n in range(3)]
    go_silent(world, *devices)
    world.evaluate(college)
    assert len(active(college, lab_id=lab)) == 1
    for device in devices:
        path = f"{college.path}/computers/{device.id}"
        assert college.admin.call("PATCH", path, {"lab_id": other}).status_code == 200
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
