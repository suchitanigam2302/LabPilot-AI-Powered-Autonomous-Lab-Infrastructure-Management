from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest

pytestmark = pytest.mark.db
PASSWORD = "correct horse battery"  # noqa: S105 - test value


def code_of(response: Any) -> tuple[int, str]:
    return response.status_code, response.json()["code"]


def test_creating_an_organization_requires_mfa(world: Any) -> None:
    person = world.person().register()
    assert code_of(person.post("/orgs", {"name": "North College"})) == (403, "mfa_setup_required")
    person.enable_mfa()
    created = person.post("/orgs", {"name": "North College"})
    assert created.status_code == 201
    organization = created.json()
    # The approved safe defaults.
    assert organization["monitoring_enabled"] is True
    for setting in ("ai_diagnosis_enabled", "process_monitoring_enabled", "maintenance_enabled"):
        assert organization[setting] is False


def test_new_admin_is_blocked_until_mfa_is_on(world: Any) -> None:
    college = world.college()
    admin = college.add(world.person(), "org_admin")
    assert admin.get("/me").json()["organizations"][0]["mfa_setup_required"] is True
    for path in ("", "/labs", "/members", "/audit-events"):
        assert code_of(admin.get(f"{college.path}{path}")) == (403, "mfa_setup_required")
    admin.enable_mfa()
    assert admin.get(f"{college.path}/members").status_code == 200


def test_promoted_member_needs_mfa_at_once(world: Any) -> None:
    college = world.college()
    member = college.add(world.person(), "technician")
    assert member.get(f"{college.path}/labs").status_code == 200
    path = f"{college.path}/members/{member.id}/roles"
    assert college.admin.call("PUT", path, {"roles": [{"role": "org_admin"}]}).status_code == 204
    assert code_of(member.get(f"{college.path}/labs")) == (403, "mfa_setup_required")


def test_admins_cannot_turn_mfa_off(world: Any) -> None:
    college = world.college()
    assert code_of(college.admin.post("/me/mfa/disable")) == (409, "mfa_required_for_role")
    person = world.person().register().enable_mfa()
    assert person.post("/me/mfa/disable").status_code == 204
    assert person.get("/me").json()["mfa_enabled"] is False


# Expected status for each role, following the table in docs/ARCHITECTURE.md 8.2.
# The columns are viewer, technician, lab_admin, org_admin.
MATRIX: list[tuple[str, str, Any, tuple[int, int, int, int]]] = [
    ("GET", "", None, (200, 200, 200, 200)),
    ("PATCH", "", {"name": "Renamed"}, (403, 403, 403, 200)),
    ("GET", "/audit-events", None, (403, 403, 403, 200)),
    ("GET", "/members", None, (403, 403, 403, 200)),
    ("GET", "/invitations", None, (403, 403, 403, 200)),
    ("POST", "/invitations", {"email": "x@example.com", "role": "viewer"}, (403, 403, 403, 201)),
    ("GET", "/support-access", None, (403, 403, 403, 200)),
    ("GET", "/labs", None, (200, 200, 200, 200)),
    ("POST", "/labs", {"name": "New", "timezone": "UTC"}, (403, 403, 403, 201)),
    ("GET", "/labs/{lab}", None, (200, 200, 200, 200)),
    ("PATCH", "/labs/{lab}", {"location": "Floor 2"}, (403, 403, 200, 200)),
    ("GET", "/overview", None, (200, 200, 200, 200)),
    ("GET", "/computers", None, (200, 200, 200, 200)),
    ("GET", "/computers/{pc}", None, (200, 200, 200, 200)),
    ("GET", "/computers/{pc}/metrics", None, (200, 200, 200, 200)),
    ("GET", "/computers/{pc}/diagnostic-report", None, (200, 200, 200, 200)),
    ("PATCH", "/computers/{pc}", {"display_name": "Front desk"}, (403, 403, 200, 200)),
    ("GET", "/labs/{lab}/enrollment-tokens", None, (403, 403, 200, 200)),
    ("POST", "/labs/{lab}/enrollment-tokens", {}, (403, 403, 201, 201)),
    ("PUT", "/monitoring", {"enabled": True, "reason": "Test"}, (403, 403, 403, 200)),
    ("GET", "/process-monitoring", None, (403, 403, 403, 200)),
    (
        "PUT",
        "/process-monitoring",
        {"enabled": True, "process_keys": ["os_update"], "reason": "Test"},
        (403, 403, 403, 200),
    ),
    ("GET", "/maintenance", None, (403, 403, 403, 200)),
    ("PUT", "/maintenance", {"enabled": True, "reason": "Test"}, (403, 403, 403, 200)),
    (
        "PUT",
        "/action-policies/refresh_inventory",
        {"enabled": True, "reason": "Test"},
        (403, 403, 403, 200),
    ),
    ("GET", "/computers/{pc}/available-actions", None, (200, 200, 200, 200)),
    ("GET", "/action-requests", None, (200, 200, 200, 200)),
    # The first person allowed creates it; the others find it already open.
    (
        "POST",
        "/computers/{pc}/action-requests",
        {"action_key": "refresh_inventory", "reason": "Test"},
        (403, 201, 409, 409),
    ),
    ("PUT", "/mcp-access", {"enabled": True, "reason": "Test"}, (403, 403, 403, 200)),
    ("GET", "/mcp-sessions", None, (403, 200, 200, 200)),
    (
        "POST",
        "/mcp-sessions",
        {"label": "Laptop", "scopes": ["computers:read"]},
        (403, 201, 201, 201),
    ),
    ("POST", "/computers/{pc}/retire", None, (403, 403, 204, 404)),
    ("DELETE", "/labs/{lab}", None, (403, 403, 403, 204)),
]


def test_role_matrix(world: Any) -> None:
    college = world.college()
    people = [
        college.add(world.person(), "viewer"),
        college.add(world.person(), "technician"),
        college.add(world.person(), "lab_admin"),
        college.admin,
    ]
    lab = college.add_lab("Lab A")
    device = world.device(college, lab)
    device.heartbeat(executor=True)
    computer = device.id
    for method, path, body, expected in MATRIX:
        target = college.path + path.replace("{lab}", lab).replace("{pc}", computer)
        actual = tuple(person.call(method, target, body).status_code for person in people)
        assert actual == expected, (method, path)


def test_lab_roles_cover_only_their_lab(world: Any) -> None:
    college = world.college()
    mine, other = college.add_lab("Mine"), college.add_lab("Other")
    person = college.add(world.person(), "lab_admin", mine)
    labs = person.get(f"{college.path}/labs").json()["items"]
    assert [(lab["name"], lab["can_update"]) for lab in labs] == [("Mine", True)]
    change = {"location": "Floor 1"}
    assert person.call("PATCH", f"{college.path}/labs/{mine}", change).status_code == 200
    # A lab outside their scope looks like it does not exist.
    assert person.get(f"{college.path}/labs/{other}").status_code == 404
    assert person.call("PATCH", f"{college.path}/labs/{other}", change).status_code == 404


def test_removed_members_lose_access_on_their_next_request(world: Any) -> None:
    college = world.college()
    person = college.add(world.person(), "technician")
    path = f"{college.path}/members/{person.id}/roles"
    assert college.admin.call("DELETE", path).status_code == 204
    assert person.get(college.path).status_code == 404


def test_the_last_admin_cannot_leave(world: Any) -> None:
    college = world.college()
    path = f"{college.path}/members/{college.admin.id}/roles"
    assert code_of(college.admin.call("DELETE", path)) == (409, "last_admin")
    demote = {"roles": [{"role": "viewer"}]}
    assert code_of(college.admin.call("PUT", path, demote)) == (409, "last_admin")
    assert college.admin.get(f"{college.path}/members").status_code == 200


def test_two_admins_cannot_remove_each_other_at_the_same_time(world: Any) -> None:
    college = world.college()
    second = college.add(world.person(), "org_admin").enable_mfa()
    paths = [f"{college.path}/members/{p.id}/roles" for p in (second, college.admin)]
    with ThreadPoolExecutor(2) as pool:
        calls = [pool.submit(college.admin.call, "DELETE", paths[0])]
        calls.append(pool.submit(second.call, "DELETE", paths[1]))
        for call in calls:
            call.result()
    admins = world.sql(
        "SELECT count(*) FROM role_assignments WHERE org_id = $1::uuid AND role = 'org_admin'",
        college.id,
    )
    assert admins[0]["count"] >= 1


def test_changing_roles_needs_a_recent_password(world: Any) -> None:
    college = world.college()
    member = college.add(world.person(), "viewer")
    world.sql(
        "UPDATE sessions SET reauthenticated_at = now() - interval '1 hour' "
        "WHERE user_id = $1::uuid",
        college.admin.id,
    )
    path = f"{college.path}/members/{member.id}/roles"
    response = college.admin.call("PUT", path, {"roles": [{"role": "org_admin"}]})
    assert code_of(response) == (403, "reauthentication_required")


def test_invitations_work_once_and_only_for_the_invited_email(world: Any) -> None:
    college = world.college()
    invited, stranger = world.person().register(), world.person().register()
    created = college.admin.post(
        f"{college.path}/invitations", {"email": invited.email, "role": "viewer"}
    ).json()
    token = {"token": created["token"]}
    preview = stranger.post("/invitations/preview", token).json()
    assert preview["account_exists"] is True
    assert code_of(stranger.post("/invitations/accept", token)) == (403, "wrong_account")
    assert code_of(world.person().post("/invitations/accept", token)) == (401, "sign_in_required")
    assert invited.post("/invitations/accept", token).status_code == 200
    assert code_of(invited.post("/invitations/accept", token)) == (404, "invitation_invalid")


@pytest.mark.parametrize("change", ["expires_at = now()", "revoked_at = now()"])
def test_ended_invitations_are_refused(world: Any, change: str) -> None:
    college = world.college()
    created = college.admin.post(
        f"{college.path}/invitations", {"email": "new@example.com", "role": "viewer"}
    ).json()
    world.sql(f"UPDATE invitations SET {change} WHERE id = $1::uuid", created["id"])
    response = world.person().post("/invitations/preview", {"token": created["token"]})
    assert code_of(response) == (404, "invitation_invalid")


def test_lab_validation_and_archiving(world: Any) -> None:
    college = world.college()
    path = f"{college.path}/labs"
    bad = [
        {"name": "A", "timezone": "Mars/Base"},
        {"name": " ", "timezone": "UTC"},
        {"name": "A", "timezone": "UTC", "org_id": college.id},
        {
            "name": "A",
            "timezone": "UTC",
            "operating_hours": {"mon": {"opens": "18:00", "closes": "09:00"}},
        },
    ]
    assert [college.admin.post(path, body).status_code for body in bad] == [422] * 4
    lab = college.add_lab("Physics")
    duplicate = college.admin.post(path, {"name": "PHYSICS", "timezone": "UTC"})
    assert code_of(duplicate) == (409, "name_taken")
    hours = {"operating_hours": {"mon": {"opens": "09:00", "closes": "18:00"}}}
    assert (
        college.admin.call("PATCH", f"{path}/{lab}", hours).json()["operating_hours"]
        == (hours["operating_hours"])
    )
    assert college.admin.call("DELETE", f"{path}/{lab}").status_code == 204
    assert college.admin.get(f"{path}/{lab}").status_code == 404
    # The name is free again.
    college.add_lab("Physics")


def test_lists_are_paged(world: Any) -> None:
    college = world.college()
    names = [f"Lab {n}" for n in range(5)]
    for name in names:
        college.add_lab(name)
    seen: list[str] = []
    cursor = ""
    while True:
        page = college.admin.get(f"{college.path}/labs?limit=2{cursor}").json()
        seen += [lab["name"] for lab in page["items"]]
        if page["next_cursor"] is None:
            break
        cursor = f"&cursor={page['next_cursor']}"
    assert seen == names


def test_every_change_is_audited(world: Any) -> None:
    college = world.college()
    admin = college.admin
    lab = college.add_lab("Physics")
    admin.call("PATCH", f"{college.path}/labs/{lab}", {"name": "Chemistry"})
    member = college.add(world.person(), "viewer")
    roles = f"{college.path}/members/{member.id}/roles"
    admin.call("PUT", roles, {"roles": [{"role": "technician"}]})
    admin.call("DELETE", roles)
    admin.call("DELETE", f"{college.path}/labs/{lab}")
    admin.call("PATCH", college.path, {"name": "South College"})
    assert [event for event, _ in world.audit(college)] == [
        "organization.created",
        "lab.created",
        "lab.updated",
        "invitation.created",
        "member.joined",
        "member.roles_changed",
        "member.removed",
        "lab.archived",
        "organization.updated",
    ]
    events = admin.get(f"{college.path}/audit-events?event_type=member.roles_changed").json()
    assert events["items"][0]["data"] == {
        "before": [{"role": "viewer", "lab_id": None}],
        "after": [{"role": "technician", "lab_id": None}],
    }
    assert events["items"][0]["actor_name"] == "Ada Admin"


def test_failed_changes_leave_no_audit_event(world: Any) -> None:
    college = world.college()
    before = world.audit(college)
    path = f"{college.path}/members/{college.admin.id}/roles"
    assert college.admin.call("DELETE", path).status_code == 409
    assert world.audit(college) == before


def test_suspended_organizations_are_closed(world: Any) -> None:
    college = world.college()
    world.sql("UPDATE organizations SET status = 'suspended' WHERE id = $1::uuid", college.id)
    assert code_of(college.admin.get(college.path)) == (403, "organization_suspended")
