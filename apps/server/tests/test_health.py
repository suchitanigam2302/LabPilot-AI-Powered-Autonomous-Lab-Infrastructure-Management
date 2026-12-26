from typing import Any

import pytest
from autopilot_server.health import CONDITIONS, Rule, Window, assess, judge

RULE = Rule("disk", warning=90, critical=95, recovery=85)


@pytest.mark.parametrize(
    ("window", "current", "expected"),
    [
        (Window(10, 50, 50), None, None),
        (Window(10, 90, 91), None, "warning"),
        (Window(10, 96, 97), None, "critical"),
        # One low reading in the window means it was not sustained.
        (Window(10, 40, 99), None, None),
        # Too few readings to be sure.
        (Window(8, 99, 99), None, None),
        # Between recovery and warning, an open finding stays open.
        (Window(10, 86, 86), "warning", "warning"),
        (Window(10, 80, 84.9), "warning", None),
        # A computer that restarts does not appear fixed until it reports a good value.
        (Window(0, None, None), "critical", "critical"),
        (Window(1, 96, 96), "critical", "critical"),
        (Window(10, 91, 92), "critical", "warning"),
    ],
)
def test_judgement(window: Window, current: Any, expected: Any) -> None:
    assert judge(RULE, window, current) == expected


def state(**changes: Any) -> dict[str, Any]:
    quiet = {f"{m}_{p}": None for m in ("cpu", "memory", "disk") for p in ("lowest", "latest")}
    counts = {f"{m}_count": 0 for m in ("cpu", "memory", "disk")}
    base = {"os_family": "windows", "conflict": False, "processes": None, "processes_fresh": None}
    return {**quiet, **counts, **base, **changes}


def reading(key: str, status: str) -> dict[str, str]:
    return {"process_key": key, "state": status}


def test_stopped_processes_matter_only_where_they_should_run() -> None:
    everything = [
        reading(key, "stopped")
        for key in ("antimalware_engine", "os_update", "print_spooler", "time_service")
    ]
    windows = assess(state(processes=everything, processes_fresh=True), {})
    assert set(windows) == {"antimalware_engine_stopped", "print_spooler_stopped"}
    linux = assess(state(os_family="linux", processes=everything, processes_fresh=True), {})
    assert set(linux) == {"antimalware_engine_stopped"}
    for calm in ("running", "disabled", "not_installed"):
        processes = [reading("print_spooler", calm)]
        assert assess(state(processes=processes, processes_fresh=True), {}) == {}


def test_process_findings_end_with_process_monitoring() -> None:
    current: Any = {"print_spooler_stopped": "warning"}
    old = [reading("print_spooler", "stopped")]
    assert set(assess(state(processes=old, processes_fresh=False), current)) == set(current)
    assert assess(state(processes=None), current) == {}


def test_every_possible_finding_can_be_explained() -> None:
    from autopilot_process_catalog import CATALOG

    stopped = {f"{e.key}_stopped" for e in CATALOG.values() if e.should_run_on}
    assert {k for k in CONDITIONS if k.endswith("_stopped")} == stopped
    assert all(c.steps and c.explanation for c in CONDITIONS.values())
