"""Roles and permissions (docs/ARCHITECTURE.md, section 8.2)."""

from enum import StrEnum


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


# From least to most powerful.
ROLE_ORDER = (Role.VIEWER, Role.TECHNICIAN, Role.LAB_ADMIN, Role.ORG_ADMIN)

_VIEWER = frozenset({Permission.ORG_READ, Permission.LABS_READ, Permission.COMPUTERS_READ})
PERMISSIONS: dict[Role, frozenset[Permission]] = {
    Role.VIEWER: _VIEWER,
    # Technicians gain alert and diagnosis permissions with those features.
    Role.TECHNICIAN: _VIEWER,
    Role.LAB_ADMIN: _VIEWER | {Permission.LABS_UPDATE, Permission.COMPUTERS_MANAGE},
    Role.ORG_ADMIN: frozenset(Permission),
}
# Approved support staff can look, but never change anything.
SUPPORT_ROLE = Role.VIEWER


def highest(*roles: Role | None) -> Role | None:
    held = [role for role in roles if role is not None]
    return max(held, key=ROLE_ORDER.index) if held else None


def allows(role: Role | None, permission: Permission) -> bool:
    return role is not None and permission in PERMISSIONS[role]
