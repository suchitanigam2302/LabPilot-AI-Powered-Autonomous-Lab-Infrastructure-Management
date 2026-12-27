"""Messages exchanged by lab agents and the server (docs/API_CONTRACTS.md, section 5).

There is deliberately no field for a user, file, path, IP address, window title,
command line or unlisted process. Receivers ignore unknown fields, so a newer
agent cannot make an older server store something extra.
"""

from datetime import datetime
from typing import Annotated, Any, Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints, model_validator

PROTOCOL_VERSION = 1
# The server also accepts the version before the current one, because lab computers
# are never all upgraded at the same moment. When raising PROTOCOL_VERSION to n, set
# this to n - 1.
OLDEST_PROTOCOL_VERSION = 1
FINGERPRINT_HEADER = "X-Agent-Fingerprint"
MAX_SAMPLES = 60
MAX_BODY_BYTES = 256 * 1024
MAX_SAMPLE_AGE_HOURS = 24
# Command envelopes: a JWT signed with Ed25519 and valid for a few minutes.
ENVELOPE_TYPE = "ala-cmd+jwt"
ENVELOPE_SECONDS = 300
MAX_ENVELOPE_CHARS = 8192

OsFamily = Literal["windows", "linux"]
Fingerprint = Annotated[str, Field(pattern=r"^sha256:[0-9a-f]{64}$")]
# Rejects control characters, which could disguise text in logs and tables.
ShortText = Annotated[
    str, StringConstraints(min_length=1, max_length=255, pattern=r"^[^\x00-\x1f\x7f]+$")
]
Percent = Annotated[float, Field(ge=0, le=100, allow_inf_nan=False)]
Bytes = Annotated[int, Field(ge=0, lt=2**60)]


class Message(BaseModel):
    model_config = ConfigDict(extra="ignore")


class AgentRequest(Message):
    protocol_version: int = PROTOCOL_VERSION


class AgentConfig(Message):
    heartbeat_seconds: Annotated[int, Field(ge=10, le=600)] = 30
    snapshot_seconds: Annotated[int, Field(ge=60, le=86400)] = 300
    # Empty when process monitoring is off.
    process_keys: list[str] = []


class EnrollRequest(AgentRequest):
    enrollment_token: Annotated[str, Field(min_length=20, max_length=100)]
    fingerprint_hash: Fingerprint
    hostname: ShortText
    os_family: OsFamily
    os_version: ShortText
    agent_version: ShortText


class EnrollResponse(Message):
    computer_id: str
    org_id: str
    credential: str
    server_time: datetime


ActionKey = Annotated[str, Field(pattern=r"^[a-z_]{1,50}$")]


class ExecutorStatus(Message):
    """What the separate maintenance program on this computer can do."""

    version: ShortText
    # Action keys with their versions.
    actions: Annotated[dict[ActionKey, int], Field(max_length=50)]


class Command(Message):
    """A signed command. The agent passes it on without being able to change it."""

    command_id: UUID
    envelope: Annotated[str, Field(max_length=MAX_ENVELOPE_CHARS)]


class HeartbeatRequest(AgentRequest):
    agent_version: ShortText
    boot_time: AwareDatetime | None = None
    # Null when the maintenance program is not installed.
    executor: ExecutorStatus | None = None
    # The last message before the computer or the agent stops normally.
    shutting_down: bool = False


class HeartbeatResponse(Message):
    server_time: AwareDatetime
    monitoring_enabled: bool
    config: AgentConfig
    command: Command | None = None


class Volume(Message):
    """A fixed drive, named by its role. Mount points can contain a user's name."""

    name: Annotated[str, Field(pattern=r"^(system|data_[1-9][0-9]?)$")]
    total_bytes: Annotated[int, Field(gt=0, lt=2**60)]
    free_bytes: Bytes

    @model_validator(mode="after")
    def free_fits(self) -> Self:
        if self.free_bytes > self.total_bytes:
            raise ValueError("free space is larger than the volume")
        return self

    @property
    def used_percent(self) -> float:
        return round(100 * (1 - self.free_bytes / self.total_bytes), 2)


class Sample(Message):
    """Readings for one minute. A missing reading is null, never zero."""

    ts: AwareDatetime
    cpu_percent: Percent | None = None
    memory_percent: Percent | None = None
    volumes: Annotated[list[Volume], Field(max_length=32)] = []

    @model_validator(mode="after")
    def whole_minute(self) -> Self:
        # Limits each computer to one stored row per minute, whatever it sends.
        if self.ts.second or self.ts.microsecond:
            raise ValueError("ts must be a whole minute")
        if len({v.name for v in self.volumes}) != len(self.volumes):
            raise ValueError("a volume is listed twice")
        return self


class MetricsRequest(AgentRequest):
    # Checked one by one, so a bad sample cannot block the others.
    samples: Annotated[list[dict[str, Any]], Field(min_length=1, max_length=MAX_SAMPLES)]


class MetricsResponse(Message):
    accepted: int
    duplicates: int
    rejected: int


class Inventory(Message):
    hostname: ShortText
    os_version: ShortText
    cpu_cores: Annotated[int, Field(ge=1, le=4096)] | None = None
    memory_bytes: Bytes | None = None


ProcessState = Literal["running", "stopped", "disabled", "not_installed"]


class ProcessReading(Message):
    process_key: Annotated[str, Field(pattern=r"^[a-z_]{1,50}$")]
    state: ProcessState
    # Share of the whole computer, averaged since the previous snapshot.
    cpu_percent: Percent | None = None
    memory_bytes: Bytes | None = None


class SnapshotRequest(AgentRequest):
    inventory: Inventory | None = None
    system_processes: Annotated[list[ProcessReading], Field(max_length=50)] | None = None


class CommandClaims(BaseModel):
    """The signed content of a command envelope. It names an action and never contains code."""

    model_config = ConfigDict(extra="forbid")

    iss: Literal["autopilot-dispatcher"]
    aud: Literal["autopilot-executor"]
    command_id: UUID
    action_request_id: UUID
    org_id: UUID
    computer_id: UUID
    action_key: ActionKey
    action_version: int
    params: dict[str, Any]
    iat: int
    exp: int


CommandState = Literal["accepted", "rejected", "succeeded", "failed", "unknown"]


class CommandResult(Message):
    """Codes and counts only. Program output could contain personal data."""

    code: Annotated[str, Field(pattern=r"^[a-z_]{1,50}$")]
    metrics: Annotated[
        dict[ActionKey, Annotated[int, Field(ge=0, lt=2**60)]], Field(max_length=10)
    ] = {}


class CommandEvent(AgentRequest):
    status: CommandState
    occurred_at: AwareDatetime
    result: CommandResult


__all__ = [
    "ENVELOPE_SECONDS",
    "ENVELOPE_TYPE",
    "FINGERPRINT_HEADER",
    "MAX_BODY_BYTES",
    "MAX_SAMPLES",
    "MAX_SAMPLE_AGE_HOURS",
    "OLDEST_PROTOCOL_VERSION",
    "PROTOCOL_VERSION",
    "AgentConfig",
    "Command",
    "CommandClaims",
    "CommandEvent",
    "CommandResult",
    "CommandState",
    "EnrollRequest",
    "EnrollResponse",
    "ExecutorStatus",
    "HeartbeatRequest",
    "HeartbeatResponse",
    "Inventory",
    "MetricsRequest",
    "MetricsResponse",
    "OsFamily",
    "ProcessReading",
    "ProcessState",
    "Sample",
    "SnapshotRequest",
    "Volume",
]
