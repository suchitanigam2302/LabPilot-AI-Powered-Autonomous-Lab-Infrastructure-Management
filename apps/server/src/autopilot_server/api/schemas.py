from datetime import datetime
from typing import Annotated, Any, Literal, Self
from uuid import UUID
from zoneinfo import available_timezones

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

from autopilot_server.authz import Role
from autopilot_server.security import MIN_PASSWORD_LENGTH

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
OperatingHours = dict[Day, OpenPeriod]


class CreateLabRequest(Request):
    name: LabName
    location: Location = ""
    timezone: Timezone
    operating_hours: OperatingHours = {}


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
    operating_hours: OperatingHours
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
