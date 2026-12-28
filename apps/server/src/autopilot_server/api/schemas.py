from datetime import datetime
from typing import Annotated, Any, Literal, Self
from uuid import UUID
from zoneinfo import available_timezones

from autopilot_action_catalog import CATALOG as ACTIONS
from autopilot_action_catalog import Risk
from autopilot_contracts.ai import (
    AlertMetric,
    AlertSeverity,
    AlertStatus,
    BlockedBy,
    Health,
    RequestStatus,
    Symptom,
)
from autopilot_process_catalog import CATALOG
from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    EmailStr,
    Field,
    SecretStr,
    StringConstraints,
    model_validator,
)

from autopilot_server.alerts import SERVICES, Resolution
from autopilot_server.authz import Role
from autopilot_server.diagnoses import ModelReport
from autopilot_server.security import MIN_PASSWORD_LENGTH
from autopilot_server.tokens import Scope

Email = Annotated[EmailStr, AfterValidator(str.lower), Field(max_length=254)]
NewPassword = Annotated[SecretStr, Field(min_length=MIN_PASSWORD_LENGTH, max_length=128)]
# Used where any wrong value should get the same answer as a wrong password.
Password = Annotated[SecretStr, Field(min_length=1, max_length=128)]


def text_field(low: int, high: int) -> StringConstraints:
    # Rejects control characters, which could disguise text in logs and tables.
    return StringConstraints(
        strip_whitespace=True, min_length=low, max_length=high, pattern=r"^[^\x00-\x1f\x7f]*$"
    )


DisplayName = Annotated[str, text_field(1, 100)]
OrgName = Annotated[str, text_field(2, 100)]
LabName = Annotated[str, text_field(1, 100)]
Location = Annotated[str, text_field(0, 200)]
Reason = Annotated[str, text_field(10, 500)]
TotpCode = Annotated[str, Field(pattern=r"^[0-9]{6}$")]
Token = Annotated[str, Field(min_length=20, max_length=100)]
Minutes = Annotated[int, Field(ge=15, le=480)]


def _known_timezone(value: str) -> str:
    if value not in available_timezones():
        raise ValueError("unknown time zone")
    return value


Timezone = Annotated[str, AfterValidator(_known_timezone)]


class Request(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Page[Item](BaseModel):
    items: list[Item]
    next_cursor: str | None


# --- Authentication ---


class RegisterRequest(Request):
    email: Email
    password: NewPassword
    display_name: DisplayName


class LoginRequest(Request):
    email: Email
    password: Password


class LoginResponse(BaseModel):
    status: Literal["signed_in", "mfa_required"]


class PasswordRequest(Request):
    password: Password


class ChangePasswordRequest(Request):
    current_password: Password
    new_password: NewPassword


class EmailRequest(Request):
    email: Email


class ResetPasswordRequest(Request):
    token: Token
    new_password: NewPassword


class EmailTokenRequest(Request):
    token: Token


class MfaVerifyRequest(Request):
    code: TotpCode | None = None
    recovery_code: Annotated[str, Field(max_length=40)] | None = None

    @model_validator(mode="after")
    def exactly_one(self) -> Self:
        if (self.code is None) == (self.recovery_code is None):
            raise ValueError("provide either code or recovery_code")
        return self


class TotpRequest(Request):
    code: TotpCode


class MfaSetupResponse(BaseModel):
    secret: str
    otpauth_uri: str


class RecoveryCodesResponse(BaseModel):
    recovery_codes: list[str]


class SessionInfo(BaseModel):
    id: UUID
    current: bool
    created_at: datetime
    last_seen_at: datetime
    ip: str | None
    user_agent: str | None


class RoleScope(BaseModel):
    role: Role
    lab_id: UUID | None = None


class MyOrganization(BaseModel):
    id: UUID
    name: str
    slug: str
    roles: list[RoleScope]
    # Set when access comes from an approved support request instead of a role.
    support_expires_at: datetime | None
    mfa_setup_required: bool


class Me(BaseModel):
    id: UUID
    email: str
    display_name: str
    is_support: bool
    mfa_enabled: bool
    email_verified: bool
    # Whether this server can send email at all.
    email_available: bool
    csrf_token: str
    organizations: list[MyOrganization]


# --- Organizations ---


class CreateOrganizationRequest(Request):
    name: OrgName


class UpdateOrganizationRequest(Request):
    name: OrgName


class Organization(BaseModel):
    id: UUID
    name: str
    slug: str
    monitoring_enabled: bool
    process_monitoring_enabled: bool
    ai_diagnosis_enabled: bool
    maintenance_enabled: bool
    require_distinct_approver: bool
    mcp_access_enabled: bool
    created_at: datetime


class RoleRequest(Request):
    role: Role
    lab_id: UUID | None = None

    @model_validator(mode="after")
    def org_admin_is_organization_wide(self) -> Self:
        if self.role is Role.ORG_ADMIN and self.lab_id is not None:
            raise ValueError("org_admin always covers the whole organization")
        return self


class SetRolesRequest(Request):
    roles: Annotated[list[RoleRequest], Field(min_length=1, max_length=200)]

    @model_validator(mode="after")
    def one_role_per_scope(self) -> Self:
        if len({r.lab_id for r in self.roles}) != len(self.roles):
            raise ValueError("give at most one role per lab")
        return self


class Member(BaseModel):
    user_id: UUID
    email: str
    display_name: str
    mfa_enabled: bool
    roles: list[RoleScope]


class InviteRequest(RoleRequest):
    email: Email


class Invitation(BaseModel):
    id: UUID
    email: str
    role: Role
    lab_id: UUID | None
    expires_at: datetime


class CreatedInvitation(Invitation):
    # Returned once. Only a hash is stored.
    token: str
    # Whether an email with a link of its own is on the way.
    emailed: bool


class InvitationTokenRequest(Request):
    token: Token


class InvitationPreview(BaseModel):
    organization_name: str
    email: str
    role: Role
    account_exists: bool


class AcceptInvitationRequest(InvitationTokenRequest):
    # Needed only when the invited person has no account yet.
    display_name: DisplayName | None = None
    password: NewPassword | None = None


class AuditEvent(BaseModel):
    seq: int
    occurred_at: datetime
    actor_type: str
    actor_id: UUID | None
    actor_name: str | None
    actor_role: str | None
    event_type: str
    target_type: str | None
    target_id: UUID | None
    data: dict[str, Any]
    ip: str | None


# --- Labs ---

ClockTime = Annotated[str, Field(pattern=r"^([01][0-9]|2[0-3]):[0-5][0-9]$")]


class OpenPeriod(Request):
    opens: ClockTime
    closes: ClockTime

    @model_validator(mode="after")
    def closes_after_opening(self) -> Self:
        if self.closes <= self.opens:
            raise ValueError("closing time must be after opening time")
        return self


Day = Literal["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
# A missing day means closed. An empty schedule means always open.
# Null means that nobody has said yet, and offline alerts stay off until then.
OperatingHours = dict[Day, OpenPeriod]


class CreateLabRequest(Request):
    name: LabName
    location: Location = ""
    timezone: Timezone
    operating_hours: OperatingHours | None = None


class UpdateLabRequest(Request):
    name: LabName | None = None
    location: Location | None = None
    timezone: Timezone | None = None
    operating_hours: OperatingHours | None = None


class Lab(BaseModel):
    id: UUID
    name: str
    location: str
    timezone: str
    operating_hours: OperatingHours | None
    # The caller's own role here, so the web app can hide what the API would refuse.
    can_update: bool


# --- Support access ---


class SupportRequest(Request):
    organization_slug: Annotated[str, Field(max_length=120)]
    reason: Reason
    minutes: Minutes


class ApproveSupportRequest(Request):
    minutes: Minutes


class SupportGrant(BaseModel):
    id: UUID
    status: Literal["pending", "approved", "denied", "revoked", "expired"]
    reason: str
    requested_minutes: int
    created_at: datetime
    decided_at: datetime | None
    expires_at: datetime | None


class OrgSupportGrant(SupportGrant):
    support_name: str
    support_email: str


class MySupportGrant(SupportGrant):
    organization_slug: str


# --- Monitoring settings ---

ChangeReason = Annotated[str, text_field(3, 500)]


class MonitoringRequest(Request):
    enabled: bool
    reason: ChangeReason


class MonitoringState(BaseModel):
    enabled: bool


def _catalog_key(value: str) -> str:
    if value not in CATALOG:
        raise ValueError("not in the process catalog")
    return value


class ProcessMonitoringRequest(Request):
    enabled: bool
    process_keys: Annotated[
        list[Annotated[str, AfterValidator(_catalog_key)]], Field(max_length=50)
    ]
    reason: ChangeReason

    @model_validator(mode="after")
    def something_selected(self) -> Self:
        if self.enabled and not self.process_keys:
            raise ValueError("select at least one process")
        return self


class CatalogEntry(BaseModel):
    key: str
    title: str
    purpose: str
    reports_usage: bool


class ProcessMonitoring(BaseModel):
    enabled: bool
    process_keys: list[str]
    catalog: list[CatalogEntry]


# --- Computers ---

Period = Literal["24h", "7d", "30d", "90d"]


class CreateEnrollmentTokenRequest(Request):
    max_uses: Annotated[int, Field(ge=1, le=500)] = 1
    valid_hours: Annotated[int, Field(ge=1, le=168)] = 24
    # May replace the credential of computers that are already in this lab.
    reinstall: bool = False


class EnrollmentToken(BaseModel):
    id: UUID
    lab_id: UUID
    reinstall: bool
    max_uses: int
    used_count: int
    expires_at: datetime
    created_at: datetime


class CreatedEnrollmentToken(EnrollmentToken):
    # Returned once. Only a hash is stored.
    token: str


class HealthCount(BaseModel):
    health: Health
    count: int


class LatestMetrics(BaseModel):
    ts: datetime
    cpu_percent: float | None
    memory_percent: float | None
    disk_max_percent: float | None


class Computer(BaseModel):
    id: UUID
    lab_id: UUID
    lab_name: str
    name: str
    hostname: str
    display_name: str | None
    os_family: Literal["windows", "linux"]
    os_version: str
    agent_version: str
    health: Health
    last_seen_at: datetime
    boot_time: datetime | None
    created_at: datetime
    # Null when the separate maintenance program has never reported.
    executor_version: str | None
    executor_seen_at: datetime | None
    latest: LatestMetrics | None
    can_manage: bool
    can_request_actions: bool


class Finding(BaseModel):
    kind: str
    title: str
    severity: Literal["warning", "critical"]
    value: float | None
    explanation: str
    steps: list[str]
    opened_at: datetime
    resolved_at: datetime | None


class VolumeUsage(BaseModel):
    name: str
    total_bytes: int
    free_bytes: int


class ProcessStatus(BaseModel):
    process_key: str
    title: str
    state: Literal["running", "stopped", "disabled", "not_installed"]
    cpu_percent: float | None = None
    memory_bytes: int | None = None


class ComputerDetail(Computer):
    cpu_cores: int | None
    memory_bytes: int | None
    drives: list[VolumeUsage]
    processes: list[ProcessStatus]
    # Null when process monitoring is off or nothing has arrived yet.
    processes_at: datetime | None
    findings: list[Finding]


class UpdateComputerRequest(Request):
    # An empty name goes back to the computer's own name. Null leaves it unchanged.
    display_name: Annotated[str, text_field(0, 100)] | None = None
    lab_id: UUID | None = None


class MetricPoint(BaseModel):
    at: datetime
    cpu: float | None
    memory: float | None
    disk: float | None


class MetricSeries(BaseModel):
    start: datetime
    end: datetime
    step_seconds: int
    points: list[MetricPoint]


class MetricSummary(BaseModel):
    title: str
    average: float
    p95: float
    highest: float


class DiagnosticReport(BaseModel):
    generated_at: datetime
    period_hours: int
    computer: ComputerDetail
    summary: str
    findings: list[Finding]
    recent_findings: list[Finding]
    metrics: list[MetricSummary]
    coverage_percent: int
    limitations: list[str]


# --- Maintenance ---


def _action_key(value: str) -> str:
    if value not in ACTIONS:
        raise ValueError("not in the action catalog")
    return value


ActionKey = Annotated[str, AfterValidator(_action_key)]


class MaintenanceRequest(Request):
    enabled: bool
    # Null leaves it unchanged.
    require_distinct_approver: bool | None = None
    reason: ChangeReason


class ActionPolicyRequest(Request):
    enabled: bool
    reason: ChangeReason


class ActionPolicy(BaseModel):
    action_key: str
    title: str
    effect: str
    risk: Risk
    approver: Role
    enabled: bool


class MaintenanceSettings(BaseModel):
    enabled: bool
    require_distinct_approver: bool
    policies: list[ActionPolicy]


class AvailableAction(BaseModel):
    action_key: str
    version: int
    title: str
    effect: str
    risk: Risk
    approver: Role
    # JSON Schema of the allowed parameters.
    params_schema: dict[str, Any]


class ComputerActions(BaseModel):
    # Why nothing can be requested now, or null.
    blocked_by: BlockedBy | None
    actions: list[AvailableAction]


class CreateActionRequest(Request):
    action_key: ActionKey
    params: dict[str, Any] = {}
    reason: ChangeReason


class ApproveActionRequest(Request):
    # What the approver saw. Refused if it is not what would run.
    request_hash: Annotated[str, Field(pattern=r"^sha256:[0-9a-f]{64}$")]
    comment: Annotated[str, text_field(0, 500)] = ""


class RejectActionRequest(Request):
    comment: ChangeReason


class ActionDecision(BaseModel):
    decision: Literal["approved", "rejected"]
    by_name: str
    role: Role
    self_approved: bool
    comment: str | None
    at: datetime


class ActionRequest(BaseModel):
    id: UUID
    computer_id: UUID
    computer_name: str
    lab_id: UUID
    lab_name: str
    action_key: str
    title: str
    effect: str
    risk: Risk
    params: dict[str, Any]
    reason: str
    status: RequestStatus
    request_hash: str
    requester_type: Literal["user", "ai"]
    requested_by_name: str
    created_at: datetime
    updated_at: datetime
    expires_at: datetime
    result: dict[str, Any] | None
    # What the caller may do. The API checks again.
    can_approve: bool
    can_reject: bool
    can_cancel: bool
    # Why the caller cannot approve a request that is still waiting.
    approval_blocked_by: Literal["role", "own_request"] | None
    needs_password: bool


class ActionEvent(BaseModel):
    seq: int
    occurred_at: datetime
    event_type: str
    actor_type: str
    actor_name: str | None
    data: dict[str, Any]


class ActionRequestDetail(ActionRequest):
    decision: ActionDecision | None
    # From the tamper-evident audit log.
    events: list[ActionEvent]


# --- AI clients ---


class McpAccessRequest(Request):
    enabled: bool
    reason: ChangeReason


class McpAccessState(BaseModel):
    enabled: bool


class CreateMcpSessionRequest(Request):
    label: Annotated[str, text_field(1, 100)]
    scopes: Annotated[list[Scope], Field(min_length=1, max_length=4)]
    hours: Annotated[int, Field(ge=1, le=8)] = 8


class McpSession(BaseModel):
    id: UUID
    label: str
    scopes: list[Scope]
    user_name: str
    created_at: datetime
    expires_at: datetime
    last_used_at: datetime | None


class CreatedMcpSession(McpSession):
    # Returned once and never stored.
    token: str
    server_url: str


# --- Alerts ---


class AlertRuleFields(BaseModel):
    name: str
    metric: AlertMetric
    threshold: float | None
    recovery_threshold: float | None
    service_key: str | None
    duration_minutes: int
    severity: AlertSeverity


class AlertRule(AlertRuleFields):
    id: UUID
    # Null applies to every lab.
    lab_id: UUID | None
    lab_name: str | None
    service_title: str | None
    enabled: bool
    active_alerts: int
    can_manage: bool


Threshold = Annotated[float, Field(ge=1, le=100)]
Recovery = Annotated[float, Field(ge=0, le=99)]
AlertDuration = Annotated[int, Field(ge=5, le=60)]


class CreateAlertRuleRequest(Request):
    name: Annotated[str, text_field(1, 100)]
    lab_id: UUID | None = None
    metric: AlertMetric
    threshold: Threshold | None = None
    recovery_threshold: Recovery | None = None
    service_key: str | None = None
    duration_minutes: AlertDuration = 10
    severity: AlertSeverity

    @model_validator(mode="after")
    def fields_fit_the_metric(self) -> Self:
        if self.metric in ("offline", "service_down"):
            if self.threshold is not None or self.recovery_threshold is not None:
                raise ValueError("this metric has no threshold")
        elif self.threshold is None or self.recovery_threshold is None:
            raise ValueError("this metric needs a threshold and a recovery threshold")
        elif self.recovery_threshold >= self.threshold:
            raise ValueError("the recovery threshold must be lower than the threshold")
        if (self.metric == "service_down") != (self.service_key in SERVICES):
            raise ValueError("choose a service for this metric only")
        return self


class UpdateAlertRuleRequest(Request):
    """Null leaves a field unchanged. The metric, service and lab of a rule never change."""

    name: Annotated[str, text_field(1, 100)] | None = None
    threshold: Threshold | None = None
    recovery_threshold: Recovery | None = None
    duration_minutes: AlertDuration | None = None
    severity: AlertSeverity | None = None
    enabled: bool | None = None


class Alert(BaseModel):
    id: UUID
    # Null for an outage of the whole lab. The values then count silent computers.
    computer_id: UUID | None
    computer_name: str | None
    lab_id: UUID
    lab_name: str
    rule_id: UUID
    status: AlertStatus
    severity: AlertSeverity
    # The rule as it was when the alert opened.
    rule: AlertRuleFields
    service_title: str | None
    trigger_value: float | None
    last_value: float | None
    opened_at: datetime
    acknowledged_at: datetime | None
    acknowledged_by_name: str | None
    resolved_at: datetime | None
    resolution: Resolution | None
    can_acknowledge: bool


# --- Dashboard ---


class LabOutage(BaseModel):
    """An active alert for a lab that went silent, so the likely cause is power or the network."""

    lab_id: UUID
    lab_name: str
    offline: int
    computers: int


class LabSummary(BaseModel):
    id: UUID
    name: str
    location: str
    computers: int
    health: list[HealthCount]
    reporting: int
    cpu_percent: float | None
    memory_percent: float | None
    disk_max_percent: float | None
    active_alerts: int
    # False: offline alerts are off for this lab.
    hours_known: bool


class AlertEmailSettings(BaseModel):
    """What one person gets by email from one organization."""

    # False: this server sends no email, or the address is not confirmed yet.
    can_receive: bool
    critical: bool
    summary: bool
    # Null: every lab that the person may see.
    lab_ids: list[UUID] | None
    quiet_from: str | None
    quiet_to: str | None
    timezone: str


class UpdateAlertEmailRequest(Request):
    critical: bool
    summary: bool
    lab_ids: Annotated[list[UUID], Field(min_length=1, max_length=500)] | None
    quiet_from: ClockTime | None
    quiet_to: ClockTime | None
    timezone: Timezone

    @model_validator(mode="after")
    def quiet_hours_are_complete(self) -> Self:
        if (self.quiet_from is None) != (self.quiet_to is None):
            raise ValueError("quiet hours need a start and an end")
        if self.quiet_from is not None and self.quiet_from == self.quiet_to:
            raise ValueError("quiet hours must not start and end at the same time")
        return self


class AlertCounts(BaseModel):
    """Alerts that have not ended."""

    critical: int
    warning: int
    info: int


class Dashboard(BaseModel):
    generated_at: datetime
    monitoring_enabled: bool
    # Our own checks have not run lately, so new problems and alerts may be missing.
    checks_delayed: bool
    computers: int
    # Averages use only computers with a reading from the last 10 minutes.
    reporting: int
    cpu_percent: float | None
    memory_percent: float | None
    disk_max_percent: float | None
    health: list[HealthCount]
    labs: list[LabSummary]
    # The computers in the worst condition, at most eight.
    attention: list[Computer]
    alerts: AlertCounts
    outages: list[LabOutage]
    pending_requests: int
    # Those that the caller may decide on.
    pending_for_you: int
    running_actions: int


# --- AI diagnosis ---


class AiSettingsRequest(Request):
    enabled: bool
    daily_limit: Annotated[int, Field(ge=1, le=1000)] | None = None
    reason: ChangeReason


class AiSettingsState(BaseModel):
    enabled: bool
    daily_limit: int
    used_today: int
    # "none" means the platform has no AI provider set up. "fake" is for development.
    provider: Literal["none", "gemini", "fake"]
    model: str | None


class DescriptionRequest(Request):
    # Never stored or logged as typed.
    description: Annotated[str, Field(max_length=300)]


class DescriptionPreview(BaseModel):
    description: str


class CreateDiagnosisRequest(Request):
    computer_id: UUID
    symptom: Symptom
    alert_id: UUID | None = None
    # Exactly what the preview returned, or null.
    description: Annotated[str, Field(min_length=1, max_length=300)] | None = None


class Diagnosis(BaseModel):
    id: UUID
    computer_id: UUID
    computer_name: str
    lab_id: UUID
    lab_name: str
    alert_id: UUID | None
    requested_by_name: str
    status: Literal["queued", "running", "completed", "failed"]
    symptom: Symptom
    description: str | None
    summary: str | None
    failure_code: str | None
    provider: str | None
    model: str | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


class DiagnosisStep(BaseModel):
    seq: int
    evidence_id: str
    tool_name: str
    arguments: dict[str, Any] | None
    result: dict[str, Any] | None
    outcome: Literal["ok", "error", "blocked"]
    duration_ms: int


class DiagnosisDetail(Diagnosis):
    # The model's opinion. Null until the diagnosis is complete.
    report: ModelReport | None
    steps: list[DiagnosisStep]
    # Filled in from real requests, never from what the model wrote.
    proposals: list[ActionRequest]
    input_tokens: int
    output_tokens: int
    prompt_version: str | None


class SentRecord(BaseModel):
    seq: int
    created_at: datetime
    provider: str
    configured_model: str
    reported_model: str | None
    outcome: Literal["sent", "blocked"]
    blocked_rule: str | None
    # Null for a blocked request, and after 90 days.
    payload: dict[str, Any] | None
