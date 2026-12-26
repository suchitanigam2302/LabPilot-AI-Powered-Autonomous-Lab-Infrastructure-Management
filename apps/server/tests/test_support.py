from typing import Any

import pytest

pytestmark = pytest.mark.db
REASON = "Investigating a reported sign-in problem"


def code_of(response: Any) -> tuple[int, str]:
    return response.status_code, response.json()["code"]


def ask(support: Any, college: Any, minutes: int = 60) -> Any:
    body = {"organization_slug": college.slug, "reason": REASON, "minutes": minutes}
    return support.post("/support/requests", body)


def approve(college: Any, minutes: int = 30) -> str:
    grant: str = college.admin.get(f"{college.path}/support-access").json()["items"][0]["id"]
    response = college.admin.post(
        f"{college.path}/support-access/{grant}/approve", {"minutes": minutes}
    )
    assert response.status_code == 204, response.text
    return grant


def test_support_has_no_access_by_default_or_while_waiting(world: Any) -> None:
    college, support = world.college(), world.support()
    assert support.get(college.path).status_code == 404
    assert ask(support, college).status_code == 202
    assert support.get(college.path).status_code == 404
    assert support.get("/me").json()["organizations"] == []


def test_approved_support_can_read_but_never_change(world: Any) -> None:
    college, support = world.college(), world.support()
    lab = college.add_lab("Physics")
    ask(support, college)
    approve(college)
    assert support.get(f"{college.path}/labs").json()["items"][0]["name"] == "Physics"
    entry = support.get("/me").json()["organizations"][0]
    assert entry["roles"] == [] and entry["support_expires_at"]
    attempts = [
        support.call("PATCH", f"{college.path}/labs/{lab}", {"name": "X"}),
        support.call("DELETE", f"{college.path}/labs/{lab}"),
        support.post(f"{college.path}/labs", {"name": "X", "timezone": "UTC"}),
        support.call("PATCH", college.path, {"name": "Taken"}),
        support.get(f"{college.path}/members"),
        support.get(f"{college.path}/audit-events"),
        support.get(f"{college.path}/support-access"),
    ]
    assert [r.status_code for r in attempts] == [403] * len(attempts)


def test_access_covers_one_college_only(world: Any) -> None:
    approved, other, support = world.college("One"), world.college("Two"), world.support()
    ask(support, approved)
    approve(approved)
    assert support.get(approved.path).status_code == 200
    assert support.get(other.path).status_code == 404


def test_access_ends_by_itself_and_when_revoked(world: Any) -> None:
    college, support = world.college(), world.support()
    ask(support, college)
    approve(college)
    world.sql(
        "UPDATE support_access_grants SET expires_at = now() - interval '1 second' "
        "WHERE org_id = $1::uuid",
        college.id,
    )
    assert support.get(college.path).status_code == 404
    assert support.get("/support/requests").json()[0]["status"] == "expired"

    ask(support, college)
    grant = approve(college)
    assert support.get(college.path).status_code == 200
    revoke = f"{college.path}/support-access/{grant}/revoke"
    assert college.admin.post(revoke).status_code == 204
    assert support.get(college.path).status_code == 404


def test_removing_support_status_ends_access(world: Any) -> None:
    college, support = world.college(), world.support()
    ask(support, college)
    approve(college)
    world.sql("UPDATE users SET platform_role = NULL WHERE email = $1", support.email)
    assert support.get(college.path).status_code == 404
    assert support.get("/me").json()["organizations"] == []


def test_every_support_request_is_audited(world: Any) -> None:
    college, support = world.college(), world.support()
    ask(support, college)
    approve(college)
    support.get(f"{college.path}/labs")
    support.get(f"{college.path}/members")
    assert world.audit(college)[1:] == [
        ("support.requested", "support"),
        ("support.approved", "user"),
        ("support.request", "support"),
        # Refused requests are recorded too.
        ("support.request", "support"),
    ]


def test_only_support_staff_with_mfa_can_ask(world: Any) -> None:
    college = world.college()
    assert code_of(ask(world.person().register(), college)) == (403, "permission_denied")
    person = world.person().register()
    world.sql("UPDATE users SET platform_role = 'support' WHERE email = $1", person.email)
    assert code_of(ask(person, college)) == (403, "mfa_setup_required")


def test_approval_limits(world: Any) -> None:
    college, support = world.college(), world.support()
    assert ask(support, college, minutes=481).status_code == 422
    assert ask(support, college, minutes=60).status_code == 202
    assert code_of(ask(support, college)) == (409, "duplicate_request")
    grant = college.admin.get(f"{college.path}/support-access").json()["items"][0]["id"]
    path = f"{college.path}/support-access/{grant}"
    # Never longer than requested, and only an organization administrator decides.
    assert college.admin.post(f"{path}/approve", {"minutes": 120}).status_code == 409
    technician = college.add(world.person(), "technician")
    assert technician.post(f"{path}/approve", {"minutes": 30}).status_code == 403
    assert college.admin.post(f"{path}/deny").status_code == 204
    assert code_of(college.admin.post(f"{path}/approve", {"minutes": 30})) == (409, "invalid_state")


def test_support_staff_cannot_approve_themselves(world: Any) -> None:
    college = world.college()
    world.sql("UPDATE users SET platform_role = 'support' WHERE email = $1", college.admin.email)
    ask(college.admin, college)
    grant = college.admin.get(f"{college.path}/support-access").json()["items"][0]["id"]
    path = f"{college.path}/support-access/{grant}/approve"
    assert college.admin.post(path, {"minutes": 30}).status_code == 409
