"""The complete list of maintenance actions (docs/ACTION_CATALOG.md).

This package only describes actions. The code that performs them exists only in
the executor. No parameter may ever be a command, path, program, service name
or free text. A new action needs a security review and an executor release.
"""

import hashlib
import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

OsFamily = Literal["windows", "linux"]
Risk = Literal["low", "medium", "high"]
ServiceKey = Literal["print_spooler", "time_service"]


class Params(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class NoParams(Params):
    pass


class ClearTempFilesParams(Params):
    min_age_days: Annotated[
        int, Field(ge=7, le=90, description="Delete only files older than this")
    ]


class RestartServiceParams(Params):
    service_key: Annotated[ServiceKey, Field(description="Which system service to restart")]


class RestartComputerParams(Params):
    delay_seconds: Annotated[
        int, Field(ge=60, le=3600, description="Warning time for whoever is signed in")
    ]


@dataclass(frozen=True)
class Action:
    key: str
    version: int
    title: str
    # Shown to the person who approves, so it must state every effect.
    effect: str
    risk: Risk
    params: type[Params] = NoParams
    platforms: frozenset[OsFamily] = frozenset({"windows", "linux"})
    # The only numbers a computer may report back.
    result_metrics: frozenset[str] = frozenset()
    # After this long without a result, the outcome is unknown.
    timeout_seconds: Callable[[Mapping[str, Any]], int] = field(default=lambda _: 300)


_ACTIONS = (
    Action(
        "refresh_inventory",
        1,
        "Refresh system information",
        "Reads the operating system version and hardware size again. Changes nothing.",
        "low",
        result_metrics=frozenset({"cpu_cores", "memory_bytes"}),
    ),
    Action(
        "flush_dns_cache",
        1,
        "Clear the DNS cache",
        "Clears remembered website addresses. They are looked up again when needed.",
        "low",
    ),
    Action(
        "sync_time",
        1,
        "Synchronize the clock",
        "Sets the clock from the time source this computer already uses.",
        "low",
    ),
    Action(
        "clear_temp_files",
        1,
        "Delete old temporary files",
        "Permanently deletes files in the system's shared temporary folders that nobody has "
        "changed for the chosen number of days. Personal folders are never touched.",
        "medium",
        ClearTempFilesParams,
        result_metrics=frozenset({"files_deleted", "bytes_freed", "files_skipped"}),
        timeout_seconds=lambda _: 900,
    ),
    Action(
        "restart_service",
        1,
        "Restart a system service",
        "Stops the chosen service and starts it again. Print jobs in progress may be lost.",
        "medium",
        RestartServiceParams,
    ),
    Action(
        "restart_computer",
        1,
        "Restart the computer",
        "Warns whoever is signed in, then restarts the computer after the delay. "
        "Unsaved work is lost.",
        "high",
        RestartComputerParams,
        timeout_seconds=lambda params: int(params["delay_seconds"]) + 1200,
    ),
)

CATALOG: Mapping[str, Action] = MappingProxyType({action.key: action for action in _ACTIONS})

# Everything a computer may say about an outcome. Anything else becomes "other".
REFUSAL_CODES = frozenset(
    {
        "bad_signature",
        "wrong_computer",
        "expired",
        "clock_wrong",
        "unknown_action",
        "blocked_by_policy",
        "invalid_params",
    }
)
RESULT_CODES = REFUSAL_CODES | {
    "ok",
    "failed",
    "timed_out",
    "not_supported",
    "service_not_installed",
    "restart_not_confirmed",
    "executor_restarted",
}


def validate_params(action: Action, raw: object) -> dict[str, Any]:
    """Return checked parameters. Raises pydantic.ValidationError."""
    return action.params.model_validate(raw).model_dump()


def request_hash(key: str, version: int, computer_id: str, params: Mapping[str, Any]) -> str:
    """Identifies exactly what a person approved."""
    canonical = json.dumps(
        [key, version, computer_id, params], sort_keys=True, separators=(",", ":")
    )
    return "sha256:" + hashlib.sha256(canonical.encode()).hexdigest()


__all__ = [
    "CATALOG",
    "REFUSAL_CODES",
    "RESULT_CODES",
    "Action",
    "OsFamily",
    "Params",
    "Risk",
    "ServiceKey",
    "request_hash",
    "validate_params",
]
