"""The platform team hears about our own problems, and never about people."""

import asyncio
import dataclasses
import smtplib
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from typing import Any

import httpx2
import pytest
from autopilot_server import cli
from autopilot_server.api.main import create_app
from autopilot_server.config import MailSettings, WatchSettings
from autopilot_server.db.engine import create_engine
from autopilot_server.error_reports import ErrorReporter
from autopilot_server.watch import main as watch_main
from autopilot_server.watch.checks import (
    GB,
    TITLES,
    Status,
    Tracker,
    database_problems,
    disk_problems,
)
from autopilot_server.watch.main import Watch
from autopilot_server.worker import tasks
from fastapi.testclient import TestClient
from pydantic import PostgresDsn, ValidationError
from sqlalchemy import text
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.ext.asyncio import AsyncEngine

NOW = datetime(2027, 1, 4, 9, tzinfo=UTC)
WELL = Status(30, 3600, 0, 0, None, 0, 40, 40, 0, 0, GB)
HEARTBEAT = "https://heartbeat.example/secret-id"


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({}, set()),
        ({"worker_seconds": None}, {"worker"}),
        ({"worker_seconds": 301}, {"worker"}),
        ({"backup_seconds": None}, {"backup"}),
        ({"backup_seconds": 27 * 3600}, {"backup"}),
        ({"api_errors": 4}, set()),
        ({"api_errors": 4, "worker_errors": 1}, {"errors"}),
        ({"job_seconds": 599}, set()),
        ({"job_seconds": 601}, {"jobs"}),
        ({"failed_jobs": 3}, {"failed_jobs"}),
        ({"evaluation_seconds": 301}, {"evaluation"}),
        ({"evaluation_seconds": None}, set()),
        ({"silent": 19, "silent_organizations": 1}, set()),
        ({"silent": 20, "silent_organizations": 1}, {"agents"}),
        # A few computers are a matter for their college, not for us.
        ({"computers": 9, "silent": 9, "silent_organizations": 1}, set()),
        ({"database_bytes": 8 * GB}, {"space"}),
    ],
)
def test_what_counts_as_a_problem(changes: dict[str, Any], expected: set[str]) -> None:
    status = dataclasses.replace(WELL, **changes)
    found = database_problems(status, expect_backups=True, size_limit_gb=10)
    assert set(found) == expected
    assert set(found) <= set(TITLES)


def test_optional_checks_can_be_off() -> None:
    status = dataclasses.replace(WELL, backup_seconds=None, database_bytes=900 * GB)
    assert database_problems(status) == {}


def test_a_full_disk_is_a_problem() -> None:
    assert disk_problems(free=11, total=100) == {}
    assert set(disk_problems(free=9, total=100)) == {"disk"}


def test_a_short_moment_is_not_reported() -> None:
    tracker = Tracker()
    for _ in range(3):
        tracker.update({"api": "x"})
        assert not tracker.news(NOW)
        tracker.update({})
        assert not tracker.news(NOW)


def test_a_lasting_problem_is_told_once_then_daily_then_ended() -> None:
    tracker = Tracker()

    def step(found: dict[str, str], now: datetime = NOW, **more: Any) -> Any:
        tracker.update(found, **more)
        news = tracker.news(now)
        tracker.told(news, now)
        return news

    assert not step({"api": "a"})
    assert step({"api": "b"}).started == {"api": "b"}
    assert not step({"api": "c"})
    later = NOW + timedelta(hours=25)
    assert step({"api": "d"}, later).continuing == {"api": "d"}
    # What cannot be checked has not ended.
    for _ in range(10):
        assert not step({}, later, unknown=frozenset({"api"}))
    # A short recovery has not ended it either.
    for _ in range(4):
        assert not step({}, later)
    assert not step({"api": "e"}, later)
    endings = [step({}, later).ended for _ in range(6)]
    assert endings == [[], [], [], [], ["api"], []]


@pytest.mark.parametrize(
    "changes",
    [
        {"alert_emails": "nobody"},
        {"alert_emails": "a@example.com, b"},
        {"smtp_host": ""},
        {"app_env": "production", "smtp_security": "none", "web_url": "https://x.example"},
    ],
)
def test_wrong_settings_stop_the_watch(changes: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        settings(**changes)


def settings(**changes: Any) -> WatchSettings:
    values: dict[str, Any] = {
        "app_env": "test",
        # Port 1 refuses connections.
        "database_url": PostgresDsn("postgresql://u:secret@127.0.0.1:1/x"),
        "alert_emails": "ops@example.com, second@example.com",
        "mail_from": "lab@mail.example",
        "smtp_host": "mail.example",
        "api_url": "http://api.example",
        "heartbeat_url": HEARTBEAT,
    }
    return WatchSettings(**(values | changes))


class Outside:
    """The API, the mail server and the heartbeat service, as the watch sees them."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.api_status = 200
        self.mail_works = True
        self.sent: list[EmailMessage] = []
        self.heartbeats = 0
        usage = type("Usage", (), {"free": 90, "total": 100})
        monkeypatch.setattr(watch_main.shutil, "disk_usage", lambda _: usage)

    def answer(self, request: httpx2.Request) -> httpx2.Response:
        if str(request.url) == HEARTBEAT:
            self.heartbeats += 1
            return httpx2.Response(200)
        assert str(request.url) == "http://api.example/readyz"
        return httpx2.Response(self.api_status)

    def send(self, _: MailSettings, message: EmailMessage) -> None:
        if not self.mail_works:
            raise smtplib.SMTPServerDisconnected("secret detail")
        self.sent.append(message)

    def run(self, config: WatchSettings, *steps: Callable[[], None] | None) -> None:
        """One round after each step."""

        async def work() -> None:
            engine = create_engine(config)
            watch = Watch(config, engine, self.send, httpx2.MockTransport(self.answer))
            for step in steps:
                if step:
                    await asyncio.to_thread(step)
                await watch.round(NOW)
            await engine.dispose()

        asyncio.run(work())


@pytest.fixture
def outside(monkeypatch: pytest.MonkeyPatch) -> Outside:
    return Outside(monkeypatch)


def test_a_lost_database_is_reported_without_using_it(outside: Outside) -> None:
    outside.api_status = 503
    outside.run(settings(), None, None, None)
    assert [m["To"] for m in outside.sent] == ["ops@example.com", "second@example.com"]
    body = outside.sent[0].get_content()
    assert TITLES["database"] in body and TITLES["api"] in body
    assert "secret" not in body and "127.0.0.1" not in body
    assert TITLES["worker"] not in body  # Unknown, so nothing is claimed.


def test_without_email_the_heartbeat_stops_until_someone_was_told(outside: Outside) -> None:
    outside.mail_works = False

    def repair() -> None:
        assert outside.heartbeats == 1  # Only before the problem was certain.
        outside.mail_works = True

    outside.run(settings(), None, None, None, repair)
    assert outside.heartbeats == 2
    assert len(outside.sent) == 2


def test_without_recipients_the_heartbeat_is_the_alarm(outside: Outside) -> None:
    outside.run(settings(alert_emails=""), None, None, None)
    assert outside.sent == [] and outside.heartbeats == 0


# --- With a database ---


@pytest.fixture
def clean(world: Any) -> Iterator[Any]:
    """No trace of other tests, which leave jobs, computers and colleges behind."""
    world.sql("DELETE FROM jobs")
    world.sql("DELETE FROM error_reports")
    world.sql("DELETE FROM platform_marks")
    world.sql("UPDATE computers SET last_seen_at = now() - interval '2 hours'")
    world.sql("UPDATE organizations SET health_checked_at = now(), alerts_checked_at = now()")
    yield world


def worker_settings(world: Any, **changes: Any) -> WatchSettings:
    return settings(database_url=PostgresDsn(world.database_url("app_worker")), **changes)


@pytest.mark.db
def test_a_stopped_worker_is_noticed_and_its_return_too(clean: Any, outside: Outside) -> None:
    config = worker_settings(clean)

    def scheduler() -> None:
        async def work() -> None:
            engine = create_engine(config)
            await tasks.Scheduler().tick(engine)
            await engine.dispose()

        asyncio.run(work())
        clean.sql("DELETE FROM jobs")

    def stop() -> None:
        assert outside.sent == []
        clean.sql("UPDATE platform_marks SET marked_at = now() - interval '6 minutes'")

    outside.run(config, scheduler, None, stop, None, None, scheduler, None, None, None, None)
    assert [m["Subject"] for m in outside.sent[::2]] == [
        "[LabPilot] Problem: The worker has stopped",
        "[LabPilot] Over: The worker has stopped",
    ]


@pytest.mark.db
def test_totals_cover_every_college_and_name_none(clean: Any, outside: Outside) -> None:
    for name in ("Rose College", "Tulip College"):
        college = clean.college(name)
        lab = college.add_lab("Orchid lab")
        token = college.token(lab, max_uses=6)
        for n in range(6):
            device = clean.new_device(token, f"DAHLIA-{n}")
            assert device.enroll().status_code == 201
        # One said goodbye, which is not silence.
        assert device.heartbeat().status_code == 200
        assert device.shut_down().status_code < 300
        clean.sql(
            "UPDATE computers SET last_seen_at = now() - interval '20 minutes' "
            "WHERE org_id = $1::uuid",
            college.id,
        )
        clean.sql(
            "UPDATE organizations SET alerts_checked_at = now() - interval '9 minutes' "
            "WHERE id = $1::uuid",
            college.id,
        )
        clean.sql(
            "INSERT INTO jobs (queue, kind, org_id, run_after) "
            "VALUES ('mail', 'mail.invitation', $1::uuid, now() - interval '1 hour')",
            college.id,
        )
    outside.run(worker_settings(clean, expect_backups=True), None, None)
    body = outside.sent[0].get_content()
    assert "10 of 10, in 2 organization(s)" in body
    for key in ("worker", "backup", "jobs", "evaluation", "agents"):
        assert TITLES[key] in body
    assert not any(word in body for word in ("Rose", "Tulip", "Orchid", "DAHLIA"))


@pytest.mark.db
def test_errors_are_counted_without_their_message(clean: Any, monkeypatch: Any) -> None:
    app = create_app(clean.settings())

    @app.get("/fail")
    async def fail() -> None:
        async with app.state.engine.begin() as conn:
            await conn.execute(text("SELECT 'ada@example.com'::int"))

    with TestClient(app, raise_server_exceptions=False) as http:
        for _ in range(3):
            answer = http.get("/fail", headers={"X-Request-ID": "reference-1"})
            assert answer.status_code == 500 and "ada" not in answer.text
    [row] = clean.sql("SELECT * FROM error_reports")
    assert (row["component"], row["count"], row["last_reference"]) == ("api", 3, "reference-1")
    assert row["place"].startswith("autopilot_server.")
    assert "ada" not in str(dict(row))

    monkeypatch.setenv("DATABASE_URL", clean.database_url("app_migrator"))
    monkeypatch.setenv("APP_ENV", "test")
    printed = asyncio.run(cli.run(cli.argparse.Namespace(command="status")))
    assert "3x api" in printed and "reference-1" in printed
    assert "PROBLEM: The worker has stopped" in printed


@pytest.mark.db
async def test_reports_survive_a_database_outage(
    clean: Any, engine_for: Callable[[str], AsyncEngine]
) -> None:
    reporter = ErrorReporter("worker")
    lost = create_engine(settings())
    reporter.add(ValueError("x"), "job-1")
    await reporter.flush(lost)
    await lost.dispose()
    reporter.add(ValueError("x"), "not a reference!")
    engine = engine_for("app_worker")
    await reporter.flush(engine)
    async with engine.connect() as conn:
        rows = (await conn.execute(text("SELECT * FROM error_reports"))).mappings().all()
    assert [(r["count"], r["last_reference"], r["place"]) for r in rows] == [
        (2, "job-1", "unknown")
    ]


@pytest.mark.db
@pytest.mark.parametrize(
    ("role", "statement"),
    [
        ("app_api", "SELECT * FROM platform_status()"),
        ("app_api", "UPDATE platform_marks SET marked_at = now()"),
        ("app_dispatcher", "SELECT * FROM platform_status()"),
        ("app_worker", "DELETE FROM error_reports"),
    ],
)
async def test_only_the_watch_may_read_totals(
    database: None, engine_for: Callable[[str], AsyncEngine], role: str, statement: str
) -> None:
    with pytest.raises(ProgrammingError, match="permission denied"):
        async with engine_for(role).begin() as conn:
            await conn.execute(text(statement))
