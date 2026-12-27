"""Everything an AI client can receive, shared by the AI API and the MCP server.

These models are separate from the web API's on purpose. There is no field for
a name, hostname, address, person or raw reading, so adding one to the web API
can never leak it here. A test compares the fields with a reviewed list.
"""

from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

OsFamily = Literal["windows", "linux"]
Metric = Literal["cpu", "memory", "disk"]
Window = Literal["1h", "6h", "24h", "7d"]
Risk = Literal["low", "medium", "high"]
# "switched_off" means that the computer said it was shutting down.
# "waiting" means there is not enough recent data to judge.
# "unchecked" means that data arrives but our own checks have not run lately.
Health = Literal[
    "healthy",
    "warning",
    "critical",
    "offline",
    "switched_off",
    "waiting",
    "unchecked",
    "monitoring_off",
]
RequestStatus = Literal[
    "pending_approval",
    "approved",
    "rejected",
    "cancelled",
    "expired",
    "dispatched",
    "running",
    "succeeded",
    "failed",
    "unknown",
]
AlertMetric = Literal[
    "cpu_percent", "memory_percent", "disk_max_percent", "offline", "service_down"
]
AlertStatus = Literal["open", "acknowledged", "resolved"]
AlertSeverity = Literal["info", "warning", "critical"]
# What a person can report. A fixed list, so nobody types instructions for an AI.
Symptom = Literal[
    "slow",
    "freezing",
    "unexpected_restarts",
    "overheating",
    "disk_space",
    "network",
    "printing",
    "clock",
    "other",
]
BlockedBy = Literal["monitoring_disabled", "maintenance_disabled", "executor_not_installed"]


class Out(BaseModel):
    # An unexpected field is an error here instead of being sent.
    model_config = ConfigDict(extra="forbid")


class AiLab(Out):
    lab_id: UUID
    computer_count: int
    computers_by_health: dict[Health, int]


class AiProblemCount(Out):
    kind: str
    title: str
    severity: Literal["warning", "critical"]
    computer_count: int


class AiLabDetail(AiLab):
    open_problems: list[AiProblemCount]


class AiComputer(Out):
    computer_id: UUID
    lab_id: UUID
    os_family: OsFamily
    health: Health
    observed_seconds_ago: int


class AiComputers(Out):
    computers: list[AiComputer]
    next_cursor: str | None


class AiReading(Out):
    cpu_percent: float | None
    memory_percent: float | None
    disk_max_percent: float | None
    observed_seconds_ago: int


class AiFinding(Out):
    kind: str
    title: str
    severity: Literal["warning", "critical"]
    value: float | None
    explanation: str
    steps: list[str]
    opened_seconds_ago: int
    resolved_seconds_ago: int | None


class AiDrive(Out):
    # The drive's role, such as "system". Never a path.
    drive: str
    total_bytes: int
    free_bytes: int


class AiComputerSummary(AiComputer):
    os: str | None
    cpu_cores: int | None
    memory_bytes: int | None
    uptime_seconds: int | None
    maintenance_ready: bool
    latest: AiReading | None
    drives: list[AiDrive]
    open_findings: list[AiFinding]


class AiProcess(Out):
    process_key: str
    title: str
    state: Literal["running", "stopped", "disabled", "not_installed"]
    cpu_percent: float | None
    memory_bytes: int | None


class AiProcesses(Out):
    # False when the organization does not share this. Not a fault.
    available: bool
    observed_seconds_ago: int | None
    processes: list[AiProcess]


class AiMetric(Out):
    metric: Metric
    average_percent: float
    p95_percent: float
    highest_percent: float
    sample_count: int


class AiMetrics(Out):
    window: Window
    metrics: list[AiMetric]


class AiComparedMetric(Out):
    metric: Metric
    this_computer: float
    lab_median: float


class AiComparison(Out):
    # Null when too few computers reported to compare fairly.
    compared_computers: int | None
    metrics: list[AiComparedMetric]


class AiReport(Out):
    computer_id: UUID
    health: Health
    summary: str
    open_findings: list[AiFinding]
    recent_findings: list[AiFinding]
    metrics: list[AiMetric]
    coverage_percent: int
    limitations: list[str]


class AiAlert(Out):
    alert_id: UUID
    status: AlertStatus
    severity: AlertSeverity
    metric: AlertMetric
    threshold: float | None
    service_key: str | None
    duration_minutes: int
    trigger_value: float | None
    last_value: float | None
    opened_seconds_ago: int
    resolved_seconds_ago: int | None


class AiAlerts(Out):
    alerts: list[AiAlert]


class AiAction(Out):
    action_key: str
    title: str
    effect: str
    risk: Risk
    approved_by: str
    params_schema: dict[str, Any]


class AiActions(Out):
    blocked_by: BlockedBy | None
    actions: list[AiAction]


class AiActionRequest(Out):
    request_id: UUID
    computer_id: UUID
    action_key: str
    risk: Risk
    status: RequestStatus
    proposed_by: Literal["person", "ai"]
    created_seconds_ago: int
    # A fixed code, never program output.
    result_code: str | None
    result_metrics: dict[str, int]


class AiActionHistory(Out):
    requests: list[AiActionRequest]


class ProposalRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    computer_id: UUID
    # Checked against the catalog later, to give a clear error.
    action_key: Annotated[str, Field(max_length=50)]
    params: Annotated[dict[str, Any], Field(default_factory=dict)]
    # Written by a program. People see it marked that way.
    reason: Annotated[
        str,
        StringConstraints(
            strip_whitespace=True, min_length=3, max_length=500, pattern=r"^[^\x00-\x1f\x7f]*$"
        ),
    ]


class AiProposal(AiActionRequest):
    already_open: bool
    note: str = "Nothing has run. A person must approve this in the web app."
