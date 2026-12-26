from typing import Any

import pytest
from autopilot_contracts import PROTOCOL_VERSION, ProcessReading, Sample, SnapshotRequest, Volume
from pydantic import ValidationError

GIB = 1024**3


def sample(**changes: Any) -> dict[str, Any]:
    return {
        "ts": "2026-12-26T09:00:00Z",
        "cpu_percent": 5,
        "memory_percent": 50.5,
        "volumes": [{"name": "system", "total_bytes": 100 * GIB, "free_bytes": 25 * GIB}],
    } | changes


def test_protocol_version() -> None:
    assert PROTOCOL_VERSION == 1


def test_a_normal_sample_is_accepted() -> None:
    assert Sample.model_validate(sample()).volumes[0].used_percent == 75


@pytest.mark.parametrize(
    "changes",
    [
        {"ts": "2026-12-26T09:00:01Z"},
        {"ts": "2026-12-26T09:00:00"},  # No time zone.
        {"cpu_percent": 101},
        {"cpu_percent": -1},
        {"memory_percent": float("nan")},
        {"volumes": [{"name": "system", "total_bytes": 1, "free_bytes": 2}]},
        {"volumes": [{"name": "system", "total_bytes": 0, "free_bytes": 0}]},
        {"volumes": [{"name": "/home/asha", "total_bytes": 2, "free_bytes": 1}]},
        {"volumes": [{"name": "system", "total_bytes": 2, "free_bytes": 1}] * 2},
    ],
)
def test_wrong_samples_are_refused(changes: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        Sample.model_validate(sample(**changes))


def test_messages_have_no_place_for_personal_data() -> None:
    """A new field here needs a privacy review."""
    assert set(Sample.model_fields) == {"ts", "cpu_percent", "memory_percent", "volumes"}
    assert set(Volume.model_fields) == {"name", "total_bytes", "free_bytes"}
    assert set(ProcessReading.model_fields) == {
        "process_key",
        "state",
        "cpu_percent",
        "memory_bytes",
    }
    snapshot = SnapshotRequest.model_validate({"inventory": None, "browser_history": ["x"]})
    assert "browser_history" not in snapshot.model_dump()
