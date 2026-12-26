from typing import Any

import pytest
from autopilot_action_catalog import CATALOG, request_hash, validate_params
from pydantic import ValidationError


def test_the_catalog_is_exactly_what_was_reviewed() -> None:
    # Changing this list needs a security review (docs/ACTION_CATALOG.md).
    assert {
        key: (a.version, a.risk, sorted(a.params.model_fields)) for key, a in CATALOG.items()
    } == {
        "refresh_inventory": (1, "low", []),
        "flush_dns_cache": (1, "low", []),
        "sync_time": (1, "low", []),
        "clear_temp_files": (1, "medium", ["min_age_days"]),
        "restart_service": (1, "medium", ["service_key"]),
        "restart_computer": (1, "high", ["delay_seconds"]),
    }


def test_no_parameter_accepts_free_text() -> None:
    for action in CATALOG.values():
        for name, schema in action.params.model_json_schema().get("properties", {}).items():
            limited = {"minimum", "maximum"} <= set(schema)
            assert limited or "enum" in schema, (action.key, name)


@pytest.mark.parametrize(
    ("key", "params"),
    [
        ("clear_temp_files", {}),
        ("clear_temp_files", {"min_age_days": 6}),
        ("clear_temp_files", {"min_age_days": 91}),
        ("clear_temp_files", {"min_age_days": "14"}),
        ("clear_temp_files", {"min_age_days": True}),
        ("clear_temp_files", {"min_age_days": 14, "path": "C:\\"}),
        ("restart_service", {"service_key": "sshd"}),
        ("restart_service", {"service_key": "print_spooler; reboot"}),
        ("restart_computer", {"delay_seconds": 0}),
        ("sync_time", {"command": "whoami"}),
        ("sync_time", None),
    ],
)
def test_bad_parameters_are_refused(key: str, params: Any) -> None:
    with pytest.raises(ValidationError):
        validate_params(CATALOG[key], params)


def test_the_hash_covers_everything_that_was_approved() -> None:
    base = request_hash("a", 1, "pc", {"x": 1, "y": 2})
    assert base == request_hash("a", 1, "pc", {"y": 2, "x": 1})
    others = {
        request_hash("b", 1, "pc", {"x": 1, "y": 2}),
        request_hash("a", 2, "pc", {"x": 1, "y": 2}),
        request_hash("a", 1, "other", {"x": 1, "y": 2}),
        request_hash("a", 1, "pc", {"x": 1, "y": 3}),
    }
    assert len(others) == 4 and base not in others
