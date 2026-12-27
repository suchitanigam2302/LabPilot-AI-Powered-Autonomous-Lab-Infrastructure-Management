"""Password reset, confirmed addresses and invitations by email."""

import asyncio
import re
import smtplib
from collections.abc import Iterator
from email.message import EmailMessage
from typing import Any
from uuid import uuid4

import pytest
from autopilot_server import cli
from autopilot_server.api.main import create_app
from autopilot_server.config import MailSettings, WorkerSettings
from autopilot_server.db.engine import create_engine
from autopilot_server.mail import QUEUE
from autopilot_server.worker.mail import SUBJECTS, Mailer
from autopilot_server.worker.main import run_once
from fastapi.testclient import TestClient
from pydantic import PostgresDsn, ValidationError

pytestmark = pytest.mark.db
NEW = "a different long phrase"
FROM = "lab@mail.example"


class Post:
    """The worker and the mailboxes it delivers to."""

    def __init__(self, world: Any) -> None:
        self.world = world
        self.sent: list[EmailMessage] = []
        self.failure: Exception | None = None

    def settings(self, **changes: Any) -> WorkerSettings:
        values = {
            "app_env": "test",
            # CI sets another one, which production refuses.
            "ai_provider": "none",
            "database_url": PostgresDsn(self.world.database_url("app_worker")),
            "mail_from": FROM,
            "smtp_host": "mail.example",
            "web_url": "https://web.example/",
        }
        return WorkerSettings(**(values | changes))

    def send(self, _: MailSettings, message: EmailMessage) -> None:
        if self.failure:
            raise self.failure
        self.sent.append(message)

    def deliver(self) -> list[EmailMessage]:
        async def work() -> None:
            engine = create_engine(self.settings())
            mailer = Mailer(self.settings(), self.send)
            handlers = {f"mail.{kind}": mailer.handle for kind in SUBJECTS}
            while await run_once(engine, "w", handlers, queues=(QUEUE,)):
                pass
            await engine.dispose()

        self.sent = []
        asyncio.run(work())
        return self.sent

    def token(self, page: str) -> str:
        """Follow the link in the only email."""
        [message] = self.deliver()
        found = re.search(rf"https://web\.example/{page}#(\S+)", message.get_content())
        assert found, message.get_content()
        return found[1]


@pytest.fixture
def post(world: Any) -> Iterator[Post]:
    """The scene of `world`, on a server that can send email."""
    world.sql(f"DELETE FROM jobs WHERE queue = '{QUEUE}'")
    app = create_app(world.settings(mail_from=FROM))
    with TestClient(app, base_url="https://testserver") as main:
        yield Post(type(world)(app, main.portal))


def forget(person: Any, email: str | None = None) -> int:
    status: int = person.post("/auth/password/forgot", {"email": email or person.email}).status_code
    return status


def reset(person: Any, token: str, password: str = NEW) -> Any:
    return person.post("/auth/password/reset", {"token": token, "new_password": password})


def test_a_forgotten_password_can_be_replaced(post: Post) -> None:
    college = post.world.college()
    admin = college.admin
    post.deliver()  # The email that confirms the address.
    assert forget(admin, admin.email.upper()) == 202
    [message] = post.deliver()
    assert message["To"] == admin.email
    assert message["From"] == f"AI Lab Autopilot <{FROM}>"
    token = re.search(r"#(\S+)", message.get_content())[1]  # type: ignore[index]
    assert reset(admin, token).status_code == 204

    # Everyone is signed out, and the second step is still needed.
    assert admin.get("/me").status_code == 401
    assert admin.login().status_code == 401
    assert admin.login(NEW).json() == {"status": "mfa_required"}
    # The link works once.
    assert reset(admin, token, "yet another long phrase").json()["code"] == "link_invalid"
    assert ("user.password_reset", "user") in post.world.audit(college)
    [notice] = post.deliver()
    assert "was changed" in notice["Subject"]
    assert "#" not in notice.get_content()


def test_nobody_learns_which_addresses_have_accounts(post: Post) -> None:
    person = post.world.person().register()
    disabled = post.world.person().register()
    post.world.sql("UPDATE users SET status = 'disabled' WHERE email = $1", disabled.email)
    post.deliver()
    unknown = f"{uuid4().hex}@example.com"
    answers = [
        person.post("/auth/password/forgot", {"email": email})
        for email in (person.email, disabled.email, unknown)
    ]
    assert {(a.status_code, a.text) for a in answers} == {(202, "null")}
    assert [m["To"] for m in post.deliver()] == [person.email]


def test_links_expire_and_only_the_newest_works(post: Post) -> None:
    person = post.world.person().register()
    post.deliver()
    forget(person)
    first = post.token("reset-password")
    forget(person)
    second = post.token("reset-password")
    assert reset(person, first).status_code == 404
    # A weak password does not use up the link.
    assert reset(person, second, "aaaaaaaaaaaaaa").json()["code"] == "weak_password"
    post.world.sql("UPDATE account_tokens SET expires_at = now()")
    assert reset(person, second).status_code == 404


def test_one_mailbox_cannot_be_flooded(post: Post) -> None:
    person = post.world.person()
    assert [forget(person) for _ in range(4)] == [202, 202, 202, 429]
    # Others at the same address can still ask.
    assert forget(post.world.person()) == 202


def test_a_reset_ends_the_wait_after_wrong_passwords(post: Post) -> None:
    person = post.world.person().register()
    post.deliver()
    for _ in range(10):
        person.login("a wrong password")
    assert person.login().status_code == 429
    forget(person)
    assert reset(person, post.token("reset-password")).status_code == 204
    assert person.login(NEW).status_code == 200


def test_links_are_never_stored(post: Post) -> None:
    person = post.world.person().register()
    token = post.token("verify-email")
    [row] = post.world.sql(
        "SELECT t.*::text AS row FROM account_tokens t JOIN users u ON u.id = t.user_id "
        "WHERE u.email = $1",
        person.email,
    )
    assert token not in row["row"]
    jobs = post.world.sql("SELECT payload::text AS p FROM jobs WHERE queue = 'mail'")
    assert jobs and all(token not in j["p"] and person.email not in j["p"] for j in jobs)


def test_an_address_is_confirmed_before_someone_opens_an_organization(world: Any) -> None:
    app = create_app(world.settings(mail_from=FROM, require_verified_email=True))
    with TestClient(app, base_url="https://testserver") as main:
        post = Post(type(world)(app, main.portal))
        world.sql(f"DELETE FROM jobs WHERE queue = '{QUEUE}'")
        person = post.world.person().register().enable_mfa()
        assert person.post("/orgs", {"name": "Fake"}).json()["code"] == "email_not_verified"
        post.deliver()
        assert person.post("/me/email/verification").status_code == 202
        token = post.token("verify-email")
        # A link for one purpose does not work for another.
        assert reset(person, token).status_code == 404
        assert person.post("/auth/email/verify", {"token": token}).status_code == 204
        assert person.get("/me").json()["email_verified"] is True
        assert person.post("/orgs", {"name": "Real"}).status_code == 201
        # Confirmed already, so there is nothing to send.
        person.post("/me/email/verification")
        assert post.deliver() == []


def test_only_the_emailed_invitation_confirms_the_address(post: Post) -> None:
    college = post.world.college()
    post.deliver()
    for by_email in (True, False):
        person = post.world.person()
        created = college.admin.post(
            f"{college.path}/invitations", {"email": person.email, "role": "viewer"}
        ).json()
        assert created["emailed"] is True
        emailed = post.token("invite")
        assert emailed != created["token"]
        body = {
            "token": emailed if by_email else created["token"],
            "display_name": "Vi Viewer",
            "password": NEW,
        }
        assert person.post("/invitations/accept", body).status_code == 200
        assert person.get("/me").json()["email_verified"] is by_email
        # Either link uses up the invitation.
        other = created["token"] if by_email else emailed
        assert person.post("/invitations/preview", {"token": other}).status_code == 404


def test_a_withdrawn_invitation_is_not_sent(post: Post) -> None:
    college = post.world.college()
    post.deliver()
    path = f"{college.path}/invitations"
    created = college.admin.post(path, {"email": "late@example.com", "role": "viewer"}).json()
    college.admin.call("DELETE", f"{path}/{created['id']}")
    assert post.deliver() == []


def outcome(post: Post) -> tuple[str, str | None]:
    [job] = post.world.sql("SELECT status, last_error FROM jobs WHERE queue = 'mail'")
    return job["status"], job["last_error"]


def test_a_mail_server_failure_is_retried_without_leaking_the_address(
    post: Post, capfd: pytest.CaptureFixture[str]
) -> None:
    person = post.world.person()
    post.world.sql("DELETE FROM jobs WHERE queue = 'mail'")
    person.register()
    post.failure = smtplib.SMTPRecipientsRefused({person.email: (450, b"Try later")})
    post.deliver()
    assert outcome(post) == ("queued", "mail_recipient_deferred")
    post.world.sql("UPDATE jobs SET run_after = now() WHERE queue = 'mail'")
    post.failure = ConnectionRefusedError(f"no route for {person.email}")
    post.deliver()
    assert outcome(post) == ("queued", "mail_ConnectionRefusedError")
    post.world.sql("UPDATE jobs SET run_after = now() WHERE queue = 'mail'")
    # The mailbox does not exist, so it is not tried again.
    post.failure = smtplib.SMTPRecipientsRefused({person.email: (550, b"Unknown")})
    post.deliver()
    assert outcome(post)[0] == "succeeded"
    output = capfd.readouterr()
    assert person.email not in output.out + output.err


def test_without_email_people_are_told_so(world: Any) -> None:
    person = world.person().register()
    assert person.post("/auth/password/forgot", {"email": person.email}).status_code == 503
    assert person.get("/me").json()["email_available"] is False


async def test_an_operator_can_hand_over_a_link(world: Any, engine_for: Any) -> None:
    person = world.person().register()
    async with engine_for("app_migrator").begin() as conn:
        output = await cli.reset_password(conn, person.email, "https://web")
        with pytest.raises(SystemExit, match="No active account"):
            await cli.reset_password(conn, "nobody@example.com", "https://web")
    assert reset(person, output.rsplit("#", 1)[1]).status_code == 204
    assert person.login(NEW).status_code == 200


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"mail_from": ""}, "MAIL_FROM"),
        ({"smtp_security": "none"}, "SMTP_SECURITY"),
        ({"web_url": "http://web.example"}, "WEB_URL"),
    ],
)
def test_unsafe_mail_settings_stop_the_worker(
    world: Any, changes: dict[str, Any], message: str
) -> None:
    with pytest.raises(ValidationError, match=message):
        Post(world).settings(app_env="production", **changes)


@pytest.mark.parametrize("surface", ["public", "internal"])
def test_token_routes_are_never_on_the_public_address(world: Any, surface: Any) -> None:
    app = create_app(world.settings(api_surface=surface))
    with TestClient(app, base_url="https://testserver") as http:
        internal = [
            http.get("/internal/v1/jwks.json").status_code,
            http.get("/ai/v1/x").status_code,
        ]
        public = [http.get("/api/v1/me").status_code, http.post("/agent/v1/heartbeat").status_code]
        assert http.get("/readyz").status_code == 200
    if surface == "public":
        assert internal == [404, 404]
        assert 404 not in public
    else:
        assert internal[0] == 401
        assert public[0] == 404
    with pytest.raises(ValidationError, match="API_SURFACE"):
        world.settings(app_env="production", ai_provider="none", trusted_proxies=[])
