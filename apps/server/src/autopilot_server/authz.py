"""Roles and permissions (docs/ARCHITECTURE.md, section 8.2)."""

from enum import StrEnum

from autopilot_action_catalog import Risk


class Role(StrEnum):
    VIEWER = "viewer"
    TECHNICIAN = "technician"
    LAB_ADMIN = "lab_admin"
    ORG_ADMIN = "org_admin"


class Permission(StrEnum):
    ORG_READ = "org:read"
    ORG_MANAGE = "org:manage"
    MEMBERS_MANAGE = "members:manage"
    SUPPORT_MANAGE = "support:manage"
    AUDIT_READ = "audit:read"
    LABS_READ = "labs:read"
    LABS_UPDATE = "labs:update"
    LABS_CREATE = "labs:create"
    LABS_ARCHIVE = "labs:archive"
    COMPUTERS_READ = "computers:read"
    COMPUTERS_MANAGE = "computers:manage"
    ACTIONS_READ = "actions:read"
    ACTIONS_REQUEST = "actions:request"
    MCP_USE = "mcp:use"
    ALERTS_READ = "alerts:read"
    ALERTS_ACKNOWLEDGE = "alerts:acknowledge"
    ALERT_RULES_MANAGE = "alert_rules:manage"
    DIAGNOSES_READ = "diagnoses:read"
    DIAGNOSES_CREATE = "diagnoses:create"


# From least to most powerful.
ROLE_ORDER = (Role.VIEWER, Role.TECHNICIAN, Role.LAB_ADMIN, Role.ORG_ADMIN)

_VIEWER = frozenset(
    {
        Permission.ORG_READ,
        Permission.LABS_READ,
        Permission.COMPUTERS_READ,
        Permission.ACTIONS_READ,
        Permission.ALERTS_READ,
        Permission.DIAGNOSES_READ,
    }
)
_TECHNICIAN = _VIEWER | {
    Permission.ACTIONS_REQUEST,
    Permission.MCP_USE,
    Permission.ALERTS_ACKNOWLEDGE,
    Permission.DIAGNOSES_CREATE,
}
PERMISSIONS: dict[Role, frozenset[Permission]] = {
    Role.VIEWER: _VIEWER,
    Role.TECHNICIAN: _TECHNICIAN,
    Role.LAB_ADMIN: _TECHNICIAN
    | {Permission.LABS_UPDATE, Permission.COMPUTERS_MANAGE, Permission.ALERT_RULES_MANAGE},
    Role.ORG_ADMIN: frozenset(Permission),
}
# Approved support staff can look, but never change anything.
SUPPORT_ROLE = Role.VIEWER

# The least powerful role that may approve an action of each risk.
APPROVER: dict[Risk, Role] = {
    "low": Role.TECHNICIAN,
    "medium": Role.LAB_ADMIN,
    "high": Role.ORG_ADMIN,
}


def highest(*roles: Role | None) -> Role | None:
    held = [role for role in roles if role is not None]
    return max(held, key=ROLE_ORDER.index) if held else None


def allows(role: Role | None, permission: Permission) -> bool:
    return role is not None and permission in PERMISSIONS[role]


def may_approve(role: Role | None, risk: Risk) -> bool:
    return role is not None and ROLE_ORDER.index(role) >= ROLE_ORDER.index(APPROVER[risk])
