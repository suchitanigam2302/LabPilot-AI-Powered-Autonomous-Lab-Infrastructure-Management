import time
from typing import Any
from uuid import uuid4

import pyotp
import pytest
from autopilot_server import security
from autopilot_server.authz import PERMISSIONS, SUPPORT_ROLE, Permission, Role, may_approve
from cryptography.exceptions import InvalidTag


async def test_passwords_are_argon2id_and_unknown_accounts_never_match() -> None:
    stored = await security.hash_password("correct horse battery")
    assert stored.startswith("$argon2id$")
    assert await security.verify_password(stored, "correct horse battery")
    assert not await security.verify_password(stored, "wrong")
    assert not await security.verify_password(None, "anything")


@pytest.mark.parametrize("password", ["aaaaaaaaaaaa", "MyPassword123!", "sam.rivera-2026"])
def test_weak_passwords_are_refused(password: str) -> None:
    assert security.password_problem(password, "sam.rivera", "Sam", "Rivera")


def test_mfa_secrets_are_encrypted_and_bound_to_their_user() -> None:
    box = security.SecretBox("k" * 32)
    owner = uuid4()
    sealed = box.seal("SECRET", owner)
    assert b"SECRET" not in sealed
    assert box.open(sealed, owner) == "SECRET"
    with pytest.raises(RuntimeError) as error:
        box.open(sealed, uuid4())
    assert isinstance(error.value.__cause__, InvalidTag)


def test_totp_allows_one_step_of_drift_only() -> None:
    secret = pyotp.random_base32()
    now = int(time.time())
    accepted = [
        security.matching_totp_step(secret, pyotp.TOTP(secret).at(now + offset * 30)) is not None
        for offset in (-3, 0, 3)
    ]
    assert accepted == [False, True, False]


def test_role_permissions_match_the_approved_table() -> None:
    read = {
        Permission.ORG_READ,
        Permission.LABS_READ,
        Permission.COMPUTERS_READ,
        Permission.ACTIONS_READ,
        Permission.ALERTS_READ,
        Permission.DIAGNOSES_READ,
    }
    request = read | {
        Permission.ACTIONS_REQUEST,
        Permission.MCP_USE,
        Permission.ALERTS_ACKNOWLEDGE,
        Permission.DIAGNOSES_CREATE,
    }
    assert PERMISSIONS[Role.VIEWER] == read
    assert PERMISSIONS[Role.TECHNICIAN] == request
    assert PERMISSIONS[Role.LAB_ADMIN] == request | {
        Permission.LABS_UPDATE,
        Permission.COMPUTERS_MANAGE,
        Permission.ALERT_RULES_MANAGE,
    }
    assert PERMISSIONS[Role.ORG_ADMIN] == set(Permission)
    assert SUPPORT_ROLE is Role.VIEWER


@pytest.mark.parametrize(
    ("risk", "approvers"),
    [
        ("low", {"technician", "lab_admin", "org_admin"}),
        ("medium", {"lab_admin", "org_admin"}),
        ("high", {"org_admin"}),
    ],
)
def test_who_may_approve_each_risk(risk: Any, approvers: set[str]) -> None:
    assert {role for role in Role if may_approve(role, risk)} == approvers
    assert not may_approve(None, risk)
