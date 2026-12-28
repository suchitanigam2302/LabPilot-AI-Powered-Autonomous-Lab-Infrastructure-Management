"""The right people hear about the right alerts, once, and no computer is named."""

import asyncio
from collections.abc import Iterator
from datetime import UTC, date, datetime, time, timedelta
from email.message import EmailMessage
from typing import Any
from uuid import UUID, uuid4

import pytest
from autopilot_server.db.context import set_organization
from autopilot_server.db.engine import create_engine
from autopilot_server.notifications import Person, describe_person, is_quiet, send_due
from autopilot_server.worker import tasks
from autopilot_server.worker.alert_mail import one_line

from .test_mail import Post, post  # noqa: F401 - a fixture

LAB_A, LAB_B = UUID(int=1), UUID(int=2)
ZONES = {LAB_A: "Asia/Kolkata", LAB_B: "Europe/Berlin"}
# 10:00 in India, outside the hours of any summary that was not asked for.
MORNING = datetime(2027, 1, 4, 4, 30, tzinfo=UTC)


@pytest.mark.parametrize(
    ("moment", "start", "end", "quiet"),
    [
        ("12:00", None, None, False),
        ("12:00", "11:00", "13:00", True),
        ("13:00", "11:00", "13:00", False),
        ("23:00", "20:00", "07:00", True),
        ("06:59", "20:00", "07:00", True),
        ("07:00", "20:00", "07:00", False),
        ("19:59", "20:00", "07:00", False),
    ],
)
def test_quiet_hours(moment: str, start: str | None, end: str | None, quiet: bool) -> None:
    def clock(value: str | None) -> time | None:
        return time.fromisoformat(value) if value else None

    assert is_quiet(time.fromisoformat(moment), clock(start), clock(end)) is quiet


def person(*roles: tuple[str, UUID | None], **settings: Any) -> Person:
    return describe_person(uuid4(), roles, settings, ZONES)


def test_roles_decide_until_people_choose() -> None:
    viewer = person(("viewer", None))
    assert (viewer.critical, viewer.summary) == (False, False)
    assert person(("viewer", None), critical=True).critical
    technician = person(("viewer", LAB_A), ("technician", LAB_B))
    assert technician.critical and technician.summary
    assert not person(("technician", None), summary=False).summary
    assert person(("technician", LAB_B)).timezone == "Europe/Berlin"
    assert describe_person(uuid4(), [("technician", None)], {}, {}).timezone == "UTC"


def test_a_choice_never_widens_access() -> None:
    assert person(("technician", None)).labs is None
    assert person(("technician", None), lab_ids=[LAB_A]).labs == {LAB_A}
    # Chosen earlier, but the role in lab A is gone.
    assert person(("technician", LAB_B), lab_ids=[LAB_A, LAB_B]).labs == {LAB_B}


def test_the_summary_comes_once_in_the_local_morning() -> None:
    def due(clock: str, **settings: Any) -> date | None:
        now = datetime.fromisoformat(f"2027-01-04T{clock}+05:30").astimezone(UTC)
        return person(("technician", None), **settings).summary_day(now)

    today = date(2027, 1, 4)
    assert due("06:59") is None
    assert due("07:00") == today
    assert due("12:00") is None  # Not a morning summary any more.
    assert due("07:30", summary_sent_on=today) is None
    assert due("07:30", summary_sent_on=today - timedelta(days=1)) == today
    quiet = {"quiet_from": time(20), "quiet_to": time(9)}
    assert due("08:59", **quiet) is None
    assert due("09:00", **quiet) == today


def test_names_cannot_imitate_other_lines() -> None:
    assert one_line("Lab\r\nBcc: x@example.com\n") == "Lab Bcc: x@example.com"


# --- With a database ---


class Scene:
    """A college with two labs, a technician for one of them, and an outbox."""

    def __init__(self, outbox: Post) -> None:
        self.post = outbox
        self.world = outbox.world
        self.college = self.world.college("Rose College")
        self.org = UUID(self.college.id)
        self.physics = self.college.add_lab("Physics")
        self.chemistry = self.college.add_lab("Chemistry")
        self.world.sql("UPDATE labs SET timezone = 'Asia/Kolkata' WHERE org_id = $1", self.org)
        self.admin = self.college.admin
        self.technician = self.college.add(self.world.person("Tom"), "technician", self.physics)
        self.confirm(self.admin, self.technician)
        self.computers = {
            lab: [self.world.device(self.college, lab, f"DAHLIA-{lab[-4:]}-{n}") for n in range(2)]
            for lab in (self.physics, self.chemistry)
        }
        self.post.deliver()

    def confirm(self, *persons: Any) -> None:
        for p in persons:
            self.world.sql("UPDATE users SET email_verified_at = now() WHERE email = $1", p.email)

    def alert(self, lab: str, n: int = 0, severity: str = "critical", metric: str = "disk") -> str:
        """Open an alert by hand, with a rule of its own."""
        [rule] = self.world.sql(
            "INSERT INTO alert_rules (org_id, name, metric, threshold, recovery_threshold, "
            "duration_minutes, severity) VALUES ($1, $2, 'disk_max_percent', 90, 80, 10, $3) "
            "RETURNING id",
            self.org,
            f"{metric} trouble",
            severity,
        )
        [row] = self.world.sql(
            "INSERT INTO alerts (org_id, computer_id, rule_id, severity, rule_snapshot, opened_at) "
            "SELECT $1, $2::uuid, r.id, $4, to_jsonb(r), $5::timestamptz "
            "FROM alert_rules r WHERE r.id = $3 RETURNING id",
            self.org,
            self.computers[lab][n].id,
            rule["id"],
            severity,
            MORNING - timedelta(minutes=5),
        )
        return str(row["id"])

    def round(self, now: datetime = MORNING) -> dict[str, EmailMessage]:
        """The worker's minute, then its mail queue. Returns the emails by address."""

        async def work() -> None:
            engine = create_engine(self.post.settings())
            async with engine.begin() as conn:
                await set_organization(conn, self.org)
                await send_due(conn, self.org, now)
            await engine.dispose()

        asyncio.run(work())
        sent = self.post.deliver()
        found = {message["To"]: message for message in sent}
        assert len(found) == len(sent)
        return found

    def choose(self, who: Any, **changes: Any) -> Any:
        body = {
            "critical": True,
            "summary": False,
            "lab_ids": None,
            "quiet_from": None,
            "quiet_to": None,
            "timezone": "Asia/Kolkata",
        }
        return who.call("PUT", f"{self.college.path}/alert-email", body | changes)

    def no_summaries(self) -> None:
        for who in (self.admin, self.technician):
            assert self.choose(who).status_code == 200


@pytest.fixture
def scene(post: Post) -> Iterator[Scene]:  # noqa: F811 - the fixture
    yield Scene(post)


@pytest.mark.db
def test_critical_alerts_go_to_the_people_of_the_lab_once(scene: Scene) -> None:
    scene.no_summaries()
    scene.alert(scene.physics, 0)
    scene.alert(scene.physics, 1)
    scene.alert(scene.chemistry, 0, metric="memory")
    scene.alert(scene.physics, 0, severity="warning", metric="processor")
    sent = scene.round()
    assert set(sent) == {scene.admin.email, scene.technician.email}
    assert sent[scene.admin.email]["Subject"] == "3 critical alerts: 2 labs"
    mine = sent[scene.technician.email]
    assert mine["Subject"] == "2 critical alerts: Physics"
    body = mine.get_content()
    assert "Rose College" in body and "disk trouble: 2 computers" in body
    assert f"https://web.example/orgs/{scene.org}/alerts/email" in body
    for hidden in ("Chemistry", "memory", "processor", "DAHLIA"):
        assert hidden not in body
    assert "DAHLIA" not in sent[scene.admin.email].get_content()
    assert scene.round(MORNING + timedelta(hours=1)) == {}


@pytest.mark.db
def test_a_burst_becomes_two_emails(scene: Scene) -> None:
    scene.no_summaries()
    scene.alert(scene.physics, 0)
    assert len(scene.round()) == 2
    scene.alert(scene.physics, 1)
    scene.alert(scene.physics, 0, metric="memory")
    assert scene.round(MORNING + timedelta(minutes=14)) == {}
    later = scene.round(MORNING + timedelta(minutes=15))
    assert later[scene.technician.email]["Subject"] == "2 critical alerts: Physics"


@pytest.mark.db
def test_quiet_hours_hold_back_only_what_lasts(scene: Scene) -> None:
    scene.no_summaries()
    assert scene.choose(scene.technician, quiet_from="09:30", quiet_to="10:30").status_code == 200
    short, lasting = scene.alert(scene.physics, 0), scene.alert(scene.physics, 1)
    assert set(scene.round()) == {scene.admin.email}
    scene.world.sql(
        "UPDATE alerts SET status = 'resolved', resolved_at = now(), resolution = 'recovered' "
        "WHERE id = $1::uuid",
        short,
    )
    sent = scene.round(MORNING + timedelta(minutes=30))
    assert sent[scene.technician.email]["Subject"] == "1 critical alert: Physics"
    assert lasting


@pytest.mark.db
def test_taken_alerts_and_lost_access_are_respected(scene: Scene) -> None:
    scene.no_summaries()
    alert = scene.alert(scene.physics)
    path = f"{scene.college.path}/alerts/{alert}/acknowledge"
    assert scene.technician.post(path).status_code == 200
    assert scene.round() == {}

    scene.alert(scene.physics, 1)
    scene.world.sql(
        "DELETE FROM role_assignments WHERE user_id = $1::uuid AND org_id = $2",
        scene.technician.id,
        scene.org,
    )
    assert set(scene.round()) == {scene.admin.email}


@pytest.mark.db
def test_only_confirmed_addresses_get_email(scene: Scene) -> None:
    scene.no_summaries()
    scene.world.sql(
        "UPDATE users SET email_verified_at = NULL WHERE email = $1", scene.technician.email
    )
    settings = scene.technician.get(f"{scene.college.path}/alert-email").json()
    assert settings["can_receive"] is False
    scene.alert(scene.physics)
    assert set(scene.round()) == {scene.admin.email}


@pytest.mark.db
def test_the_morning_summary(scene: Scene) -> None:
    seven = datetime(2027, 1, 5, 1, 30, tzinfo=UTC)
    for who in (scene.admin, scene.technician):
        assert scene.choose(who, critical=False, summary=True).status_code == 200
    # Nothing to tell, so no email.
    assert scene.round(seven) == {}
    scene.alert(scene.physics, 0, severity="warning")
    scene.alert(scene.chemistry, 0)
    assert scene.round(seven + timedelta(minutes=5)) == {}  # This day is done.
    sent = scene.round(seven + timedelta(days=1))
    assert sent[scene.admin.email]["Subject"] == "Morning summary: 2 active alerts"
    body = sent[scene.technician.email].get_content()
    assert "Warning: disk trouble: 1 computer" in body and "Chemistry" not in body
    assert "DAHLIA" not in body


@pytest.mark.db
def test_an_outage_is_one_line(scene: Scene) -> None:
    scene.no_summaries()
    [rule] = scene.world.sql(
        "SELECT id FROM alert_rules WHERE org_id = $1 AND metric = 'offline' LIMIT 1", scene.org
    )
    scene.world.sql(
        "INSERT INTO alerts (org_id, lab_id, rule_id, severity, rule_snapshot, last_value, "
        "opened_at) VALUES ($1, $2::uuid, $3, 'critical', '{\"name\": \"Offline\"}', 12, $4)",
        scene.org,
        scene.physics,
        rule["id"],
        MORNING - timedelta(minutes=2),
    )
    body = scene.round()[scene.technician.email].get_content()
    assert "Most of the lab is silent (12 computers)" in body


@pytest.mark.db
def test_people_change_only_their_own_settings(scene: Scene) -> None:
    path = f"{scene.college.path}/alert-email"
    assert scene.technician.get(path).json() == {
        "can_receive": True,
        "critical": True,
        "summary": True,
        "lab_ids": None,
        "quiet_from": None,
        "quiet_to": None,
        "timezone": "Asia/Kolkata",
    }
    saved = scene.choose(
        scene.technician, lab_ids=[scene.physics], quiet_from="20:00", quiet_to="07:00"
    )
    assert saved.json()["lab_ids"] == [scene.physics] and saved.json()["quiet_from"] == "20:00"
    assert scene.admin.get(path).json()["lab_ids"] is None
    # A lab that the technician may not see.
    assert scene.choose(scene.technician, lab_ids=[scene.chemistry]).status_code == 404
    for wrong in (
        {"lab_ids": []},
        {"quiet_from": "20:00"},
        {"quiet_from": "20:00", "quiet_to": "20:00"},
        {"timezone": "Mars/Base"},
    ):
        assert scene.choose(scene.technician, **wrong).status_code == 422, wrong


@pytest.mark.db
def test_nothing_is_queued_without_a_mail_server(scene: Scene) -> None:
    async def tick(alert_emails: bool) -> None:
        engine = create_engine(scene.post.settings())
        await tasks.Scheduler(alert_emails=alert_emails).tick(engine)
        await engine.dispose()

    def queued() -> int:
        return len(scene.world.sql("SELECT 1 FROM jobs WHERE kind = 'alerts.email'"))

    scene.world.sql("DELETE FROM jobs")
    asyncio.run(tick(False))
    assert queued() == 0
    asyncio.run(tick(True))
    assert queued() > 0
    scene.world.sql("DELETE FROM jobs")
