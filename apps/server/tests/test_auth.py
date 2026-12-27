import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest
from autopilot_server.api.main import create_app
from fastapi.testclient import TestClient

pytestmark = pytest.mark.db
PASSWORD = "correct horse battery"  # noqa: S105 - test value


def code_of(response: Any) -> tuple[int, str]:
    return response.status_code, response.json()["code"]


def test_register_sign_out_and_sign_in(world: Any) -> None:
    person = world.person().register()
    assert person.get("/me").json()["organizations"] == []
    assert person.post("/auth/logout").status_code == 204
    assert code_of(person.get("/me")) == (401, "not_authenticated")
    assert person.login().json() == {"status": "signed_in"}
    assert person.get("/me").json()["email"] == person.email


def test_registration_can_be_closed(world: Any) -> None:
    app = create_app(world.settings(open_registration=False))
    with TestClient(app, base_url="https://testserver") as client:
        response = client.post(
            "/api/v1/auth/register",
            json={"email": "a@example.com", "password": PASSWORD, "display_name": "Sam"},
            headers={"Origin": "https://testserver"},
        )
    assert code_of(response) == (403, "registration_closed")


def test_duplicate_email_ignores_case(world: Any) -> None:
    first = world.person().register()
    second = world.person()
    second.email = first.email.upper()
    response = second.post(
        "/auth/register",
        {"email": second.email, "password": PASSWORD, "display_name": "Sam"},
    )
    assert code_of(response) == (409, "email_taken")


def test_cookie_is_protected_and_only_a_hash_is_stored(world: Any) -> None:
    person = world.person().register()
    person.post("/auth/logout")
    header = person.login().headers["set-cookie"]
    for attribute in ("__Host-session=", "HttpOnly", "Secure", "SameSite=lax", "Path=/"):
        assert attribute in header
    token = person.http.cookies["__Host-session"]
    stored = world.sql("SELECT token_hash FROM sessions")
    assert all(token.encode() != row["token_hash"] for row in stored)


def test_sign_in_always_issues_a_new_token(world: Any) -> None:
    person = world.person().register()
    before = person.http.cookies["__Host-session"]
    person.login()
    assert person.http.cookies["__Host-session"] != before


def test_wrong_password_and_unknown_email_look_the_same(world: Any) -> None:
    known, unknown = world.person().register(), world.person()
    first, second = known.login("wrong password"), unknown.login("wrong password")
    assert code_of(first) == code_of(second) == (401, "invalid_credentials")
    assert first.json()["detail"] == second.json()["detail"]


@pytest.mark.parametrize("origin", [None, "https://evil.example"])
def test_writes_need_our_origin(world: Any, origin: str | None) -> None:
    person = world.person()
    del person.http.headers["Origin"]
    if origin:
        person.http.headers["Origin"] = origin
    assert code_of(person.login()) == (403, "origin_not_allowed")


@pytest.mark.parametrize("token", [None, "wrong"])
def test_writes_need_a_csrf_token(world: Any, token: str | None) -> None:
    person = world.person().register()
    del person.http.headers["X-CSRF-Token"]
    if token:
        person.http.headers["X-CSRF-Token"] = token
    assert code_of(person.post("/auth/logout")) == (403, "csrf_failed")


def test_guessing_passwords_is_limited_even_in_parallel(world: Any) -> None:
    person = world.person().register()
    with ThreadPoolExecutor(8) as pool:
        codes = [r.status_code for r in pool.map(person.login, [f"guess {n}" for n in range(16)])]
    assert sorted(codes) == [401] * 10 + [429] * 6
    refused = person.login()
    assert code_of(refused) == (429, "rate_limited")
    assert refused.headers["Retry-After"] == "900"
    # Another person at the same college address is unaffected.
    assert world.person().register().login().status_code == 200


@pytest.mark.parametrize(
    "change",
    ["expires_at = now()", "last_seen_at = now() - interval '3 hours'", "revoked_at = now()"],
)
def test_ended_sessions_stop_working(world: Any, change: str) -> None:
    person = world.person().register()
    world.sql(f"UPDATE sessions SET {change} WHERE user_id = $1::uuid", person.id)
    assert code_of(person.get("/me")) == (401, "not_authenticated")


def test_disabled_users_lose_access_at_once(world: Any) -> None:
    person = world.person().register()
    world.sql("UPDATE users SET status = 'disabled' WHERE email = $1", person.email)
    assert code_of(person.get("/me")) == (401, "not_authenticated")
    assert code_of(person.login()) == (401, "invalid_credentials")


def test_changing_the_password_signs_out_other_devices(world: Any) -> None:
    laptop = world.person().register()
    phone = world.person()
    phone.email = laptop.email
    phone.login()
    body = {"current_password": "wrong", "new_password": "a different phrase"}
    assert code_of(laptop.call("PUT", "/me/password", body)) == (403, "wrong_password")
    body["current_password"] = PASSWORD
    assert laptop.call("PUT", "/me/password", body).status_code == 204
    assert laptop.get("/me").status_code == 200
    assert phone.get("/me").status_code == 401
    assert phone.login().status_code == 401
    assert phone.login("a different phrase").status_code == 200


def test_people_manage_only_their_own_sessions(world: Any) -> None:
    person, other = world.person().register(), world.person().register()
    session = other.get("/me/sessions").json()[0]["id"]
    assert person.call("DELETE", f"/me/sessions/{session}").status_code == 404
    assert other.call("DELETE", f"/me/sessions/{session}").status_code == 204
    assert other.get("/me").status_code == 401


def test_mfa_sign_in(world: Any) -> None:
    person = world.person().register().enable_mfa()
    person.forget_used_codes()
    assert person.login().json() == {"status": "mfa_required"}
    # The password alone opens nothing.
    assert code_of(person.get("/me")) == (401, "mfa_required")
    assert code_of(person.post("/auth/mfa/verify", {"code": "000000"})) == (403, "wrong_code")
    assert person.post("/auth/mfa/verify", {"code": person.code()}).status_code == 200
    assert person.get("/me").json()["mfa_enabled"] is True


def test_mfa_codes_work_once(world: Any) -> None:
    person = world.person().register().enable_mfa()
    person.login()
    # Not a fresh code(): that one is valid if 30 seconds have just passed.
    body = {"code": person.setup_code}
    assert code_of(person.post("/auth/mfa/verify", body)) == (403, "wrong_code")


def test_recovery_codes_work_once(world: Any) -> None:
    person = world.person().register().enable_mfa()
    body = {"recovery_code": person.recovery_codes[0].upper()}
    person.login()
    assert person.post("/auth/mfa/verify", body).status_code == 200
    person.login()
    assert code_of(person.post("/auth/mfa/verify", body)) == (403, "wrong_code")


def test_guessing_mfa_codes_is_limited(world: Any) -> None:
    person = world.person().register().enable_mfa()
    person.login()
    codes = [person.post("/auth/mfa/verify", {"code": "000000"}).status_code for _ in range(12)]
    assert codes[:10] == [403] * 10
    assert codes[10:] == [429] * 2


def test_enabling_mfa_ends_sessions_that_skipped_it(world: Any) -> None:
    person = world.person().register()
    old = world.person()
    old.email = person.email
    old.login()
    person.enable_mfa()
    assert old.get("/me").status_code == 401


def test_mfa_setup_needs_a_recent_password(world: Any) -> None:
    person = world.person().register()
    world.sql(
        "UPDATE sessions SET reauthenticated_at = now() - interval '11 minutes' "
        "WHERE user_id = $1::uuid",
        person.id,
    )
    assert code_of(person.post("/me/mfa/setup")) == (403, "reauthentication_required")
    assert code_of(person.post("/auth/reauthenticate", {"password": "no"})) == (
        403,
        "wrong_password",
    )
    assert person.post("/auth/reauthenticate", {"password": PASSWORD}).status_code == 204
    assert person.post("/me/mfa/setup").status_code == 200


def test_mfa_secret_is_not_stored_in_clear(world: Any) -> None:
    person = world.person().register().enable_mfa()
    rows = world.sql("SELECT secret_encrypted FROM user_mfa WHERE user_id = $1::uuid", person.id)
    assert person.secret.encode() not in rows[0]["secret_encrypted"]


def fail_elsewhere(world: Any, count: int, subject: str = "n::text") -> None:
    """Failed sign-ins from this address a minute ago, by default for other accounts."""
    world.sql(
        "INSERT INTO login_attempts (kind, subject_hash, ip, occurred_at) "
        f"SELECT 'password', sha256(({subject})::bytea), 'testclient', "
        f"now() - interval '1 minute' FROM generate_series(1, {count}) n"
    )


def test_one_person_cannot_lock_out_a_shared_address(world: Any) -> None:
    people = [world.person().register() for _ in range(2)]
    fail_elsewhere(world, 500)
    # New browsers are slowed down together, but not refused for long.
    assert people[0].login().status_code == 200
    refused = people[1].login()
    assert code_of(refused) == (429, "rate_limited")
    assert refused.headers["Retry-After"] == "2"
    # Refused attempts do not extend the wait.
    time.sleep(2.1)
    assert people[1].login().status_code == 200
    # A browser that signed in before does not even notice.
    assert [people[1].login().status_code for _ in range(5)] == [200] * 5


def test_a_known_browser_keeps_its_own_limit(world: Any) -> None:
    person, stranger = world.person().register(), world.person()
    assert person.login().status_code == 200
    stranger.email = person.email
    fail_elsewhere(world, 60, f"'{person.email}'")
    assert code_of(stranger.login()) == (429, "rate_limited")
    assert person.login().status_code == 200
    assert [person.login("guess").status_code for _ in range(11)] == [401] * 10 + [429]


def test_a_browser_mark_works_for_one_account_only(world: Any) -> None:
    person, other = world.person().register(), world.person().register()
    person.login()
    header = person.login().headers["set-cookie"]
    assert "__Host-browser=" in header and "HttpOnly" in header
    fail_elsewhere(world, 60, f"'{other.email}'")
    person.email = other.email
    assert code_of(person.login()) == (429, "rate_limited")
    person.http.cookies.set("__Host-browser", "made.up", domain="testserver.local", path="/")
    assert code_of(person.login()) == (429, "rate_limited")


def test_only_our_proxy_may_name_the_address(world: Any) -> None:
    person = world.person().register()

    def seen_from(client: tuple[str, int], proxies: list[str]) -> str:
        app = create_app(world.settings(trusted_proxies=proxies))
        with TestClient(app, base_url="https://testserver", client=client) as http:
            response = http.post(
                "/api/v1/auth/login",
                json={"email": person.email, "password": PASSWORD},
                # The first address is what a visitor might invent.
                headers={
                    "Origin": "https://testserver",
                    "X-Forwarded-For": "192.0.2.66, 203.0.113.9",
                },
            )
            assert response.status_code == 200
            sessions = http.get("/api/v1/me/sessions").json()
            address: str = next(s["ip"] for s in sessions if s["current"])
            return address

    assert seen_from(("10.0.0.5", 1), ["10.0.0.0/24"]) == "203.0.113.9"
    assert seen_from(("198.51.100.7", 1), ["10.0.0.0/24"]) == "198.51.100.7"
    assert seen_from(("10.0.0.5", 1), []) == "10.0.0.5"


@pytest.mark.parametrize(
    ("env", "proxies"), [("production", None), ("staging", None), ("test", ["0.0.0.0/0"])]
)
def test_unsafe_proxy_settings_stop_the_api(world: Any, env: str, proxies: Any) -> None:
    with pytest.raises(ValueError, match="TRUSTED_PROXIES"):
        world.settings(app_env=env, ai_provider="none", trusted_proxies=proxies)
