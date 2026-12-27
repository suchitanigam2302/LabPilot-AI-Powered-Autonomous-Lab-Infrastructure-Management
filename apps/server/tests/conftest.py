"""Database tests use real PostgreSQL and the real application roles.

They run in their own database, recreated for each run, so they never touch
development data.
"""

import asyncio
import hashlib
import os
import subprocess
import sys
import time
from collections.abc import AsyncIterator, Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import asyncpg
import pyotp
import pytest
from autopilot_action_catalog import CATALOG as ACTIONS
from autopilot_server.api.main import create_app
from autopilot_server.config import ApiSettings, Settings
from autopilot_server.db.engine import create_engine
from autopilot_server.db.jobs import Job
from autopilot_server.dispatcher import service as dispatcher
from autopilot_server.dispatcher.envelope import CommandSigner
from autopilot_server.worker import tasks
from fastapi.testclient import TestClient
from httpx import Response
from pydantic import PostgresDsn, SecretStr
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

SERVER_DIR = Path(__file__).parents[1]
ENV_FILE = SERVER_DIR.parents[1] / ".env"
# Set a different name to run parts of the suite at the same time.
TEST_DATABASE = os.environ.get("AUTOPILOT_TEST_DATABASE", "autopilot_test")
ORIGIN = "https://testserver"
SERVICE_SECRET = "test-service-secret-that-is-long-enough"  # noqa: S105 - test value
WORKER_SECRET = "test-worker-secret-that-is-long-enough"  # noqa: S105 - test value
PASSWORD = "correct horse battery"  # noqa: S105 - test value


def read_env() -> dict[str, str]:
    lines = ENV_FILE.read_text(encoding="utf-8").splitlines() if ENV_FILE.exists() else []
    pairs = (line.split("=", 1) for line in lines if "=" in line and not line.startswith("#"))
    return {key.strip(): value.strip() for key, value in pairs} | dict(os.environ)


def database_url(role: str, database: str = TEST_DATABASE) -> str:
    env = read_env()
    password = env.get(f"{role.upper()}_PASSWORD")
    if not password:
        pytest.fail("No .env file. Run: python scripts/setup_env.py")
    port = env.get("POSTGRES_PORT", "5432")
    return f"postgresql://{role}:{password}@127.0.0.1:{port}/{database}"


def migrate(*command: str) -> None:
    subprocess.run(  # noqa: S603 - fixed arguments
        [sys.executable, "-m", "alembic", "-c", str(SERVER_DIR / "alembic.ini"), *command],
        check=True,
        env={**os.environ, "DATABASE_URL": database_url("app_migrator")},
    )


@pytest.fixture(scope="session")
def database() -> None:
    async def recreate() -> None:
        conn = await asyncpg.connect(database_url("postgres", "postgres"), timeout=5)
        await conn.execute(f"DROP DATABASE IF EXISTS {TEST_DATABASE} WITH (FORCE)")
        await conn.execute(f"CREATE DATABASE {TEST_DATABASE} OWNER app_migrator")
        await conn.close()

    asyncio.run(recreate())
    # Up, down and up again, which also proves that migrations are reversible.
    migrate("upgrade", "head")
    migrate("downgrade", "base")
    migrate("upgrade", "head")


@pytest.fixture
async def engine_for(database: None) -> AsyncIterator[Callable[[str], AsyncEngine]]:
    engines: list[AsyncEngine] = []

    def make(role: str) -> AsyncEngine:
        settings = Settings(app_env="test", database_url=PostgresDsn(database_url(role)))
        engines.append(create_engine(settings))
        return engines[-1]

    yield make
    for engine in engines:
        await engine.dispose()


@pytest.fixture
async def test_kind(engine_for: Callable[[str], AsyncEngine]) -> AsyncIterator[str]:
    """A job kind unique to one test, removed afterwards."""
    kind = f"test.{os.urandom(8).hex()}"
    yield kind
    async with engine_for("app_migrator").begin() as conn:
        await conn.execute(text("DELETE FROM jobs WHERE kind = :kind"), {"kind": kind})


def run_sql(sql: str, *args: Any, role: str = "postgres") -> list[Any]:
    """Look at or prepare data behind the API's back."""

    async def execute() -> list[Any]:
        conn = await asyncpg.connect(database_url(role))
        try:
            return list(await conn.fetch(sql, *args))
        finally:
            await conn.close()

    return asyncio.run(execute())


class Person:
    """A browser: it keeps cookies and sends the CSRF token and Origin."""

    def __init__(self, app: Any, portal: Any, name: str) -> None:
        self.http = TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN})
        # All clients share one event loop, which the database pool belongs to.
        self.http.portal = portal
        self.email = f"{uuid4().hex[:12]}@example.com"
        self.name = name
        self.secret = ""
        self.recovery_codes: list[str] = []

    def call(self, method: str, path: str, body: Any = None, **options: Any) -> Response:
        return self.http.request(method, f"/api/v1{path}", json=body, **options)

    def get(self, path: str) -> Response:
        return self.call("GET", path)

    def post(self, path: str, body: Any = None) -> Response:
        return self.call("POST", path, body)

    def refresh_csrf(self) -> dict[str, Any]:
        me: dict[str, Any] = self.get("/me").json()
        self.http.headers["X-CSRF-Token"] = me["csrf_token"]
        return me

    @property
    def id(self) -> str:
        user_id: str = self.get("/me").json()["id"]
        return user_id

    def register(self) -> "Person":
        response = self.post(
            "/auth/register",
            {"email": self.email, "password": PASSWORD, "display_name": self.name},
        )
        assert response.status_code == 201, response.text
        self.refresh_csrf()
        return self

    def login(self, password: str = PASSWORD) -> Response:
        return self.post("/auth/login", {"email": self.email, "password": password})

    def code(self, offset: int = 0) -> str:
        return pyotp.TOTP(self.secret).at(int(time.time()) + offset * 30)

    def forget_used_codes(self) -> None:
        """Stand in for waiting 30 seconds until the next code."""
        run_sql("UPDATE user_mfa SET last_used_step = 0 WHERE user_id = $1::uuid", self.id)

    def enable_mfa(self) -> "Person":
        self.secret = self.post("/me/mfa/setup").json()["secret"]
        self.setup_code = self.code()
        response = self.post("/me/mfa/enable", {"code": self.setup_code})
        assert response.status_code == 200, response.text
        self.recovery_codes = response.json()["recovery_codes"]
        return self


class Device:
    """A lab computer's agent, seen from the server."""

    def __init__(self, world: "World", token: str = "", name: str = "LAB-PC01") -> None:
        self.http = TestClient(world.app, base_url=ORIGIN)
        self.http.portal = world.portal
        self.token = token
        self.name = name
        self.id = ""
        self.fingerprint = "sha256:" + hashlib.sha256(uuid4().bytes).hexdigest()
        self.http.headers["X-Agent-Fingerprint"] = self.fingerprint

    def post(self, path: str, body: dict[str, Any]) -> Response:
        return self.http.post(f"/agent/v1{path}", json={"protocol_version": 1, **body})

    def enroll(self) -> Response:
        response = self.post(
            "/enroll",
            {
                "enrollment_token": self.token,
                "fingerprint_hash": self.fingerprint,
                "hostname": self.name,
                "os_family": "windows",
                "os_version": "Windows 11",
                "agent_version": "0.1.0",
            },
        )
        if response.status_code == 201:
            self.id = response.json()["computer_id"]
            self.http.headers["Authorization"] = f"Bearer {response.json()['credential']}"
        return response

    def heartbeat(self, executor: bool | dict[str, int] = False) -> Response:
        """`executor` stands for the maintenance program, with its actions."""
        actions = {key: a.version for key, a in ACTIONS.items()} if executor is True else executor
        status = {"version": "0.1.0", "actions": actions} if executor is not False else None
        return self.post("/heartbeat", {"agent_version": "0.1.0", "executor": status})

    def shut_down(self) -> Response:
        return self.post("/heartbeat", {"agent_version": "0.1.0", "shutting_down": True})

    def report(self, command_id: str, status: str, code: str = "ok", **metrics: int) -> Response:
        body = {
            "status": status,
            "occurred_at": datetime.now(UTC).isoformat(),
            "result": {"code": code, "metrics": metrics},
        }
        return self.post(f"/commands/{command_id}/events", body)

    def send(self, *ages: int, **readings: Any) -> Response:
        """Send one sample for each age in minutes."""
        now = datetime.now(UTC).replace(second=0, microsecond=0)
        values = {"cpu_percent": 10, "memory_percent": 40, "volumes": [volume(50)]} | readings
        samples = [{"ts": (now - timedelta(minutes=a)).isoformat(), **values} for a in ages]
        return self.post("/metrics", {"samples": samples})

    def processes(self, **states: str) -> Response:
        readings = [
            {"process_key": k, "state": v, "cpu_percent": 5, "memory_bytes": 1000}
            for k, v in states.items()
        ]
        return self.post("/snapshot", {"system_processes": readings})


def volume(used_percent: int, name: str = "system") -> dict[str, Any]:
    return {"name": name, "total_bytes": 100_000, "free_bytes": 1000 * (100 - used_percent)}


class College:
    """An organization with an administrator."""

    def __init__(self, admin: Person, name: str) -> None:
        self.admin = admin
        response = admin.post("/orgs", {"name": name})
        assert response.status_code == 201, response.text
        self.id: str = response.json()["id"]
        self.slug: str = response.json()["slug"]
        self.path = f"/orgs/{self.id}"

    def add_lab(self, name: str, hours: dict[str, Any] | None = {}) -> str:  # noqa: B006
        """Always open, unless a test says otherwise. None: nobody has set the opening hours."""
        body = {"name": name, "timezone": "Asia/Kolkata", "operating_hours": hours}
        response = self.admin.post(f"{self.path}/labs", body)
        assert response.status_code == 201, response.text
        lab_id: str = response.json()["id"]
        return lab_id

    def token(self, lab_id: str, max_uses: int = 1, reinstall: bool = False) -> str:
        path = f"{self.path}/labs/{lab_id}/enrollment-tokens"
        response = self.admin.post(path, {"max_uses": max_uses, "reinstall": reinstall})
        assert response.status_code == 201, response.text
        token: str = response.json()["token"]
        return token

    def switch(self, enabled: bool) -> None:
        body = {"enabled": enabled, "reason": "Examination week"}
        assert self.admin.call("PUT", f"{self.path}/monitoring", body).status_code == 200

    def watch(self, *keys: str) -> Response:
        body = {"enabled": bool(keys), "process_keys": list(keys), "reason": "Slow mornings"}
        return self.admin.call("PUT", f"{self.path}/process-monitoring", body)

    def maintain(self, *keys: str, distinct: bool | None = None) -> None:
        """Turn maintenance on and allow some actions."""
        body = {"enabled": True, "require_distinct_approver": distinct, "reason": "Slow computers"}
        response = self.admin.call("PUT", f"{self.path}/maintenance", body)
        assert response.status_code == 200, response.text
        for key in keys:
            body = {"enabled": True, "reason": "Slow computers"}
            response = self.admin.call("PUT", f"{self.path}/action-policies/{key}", body)
            assert response.status_code == 200, response.text

    def ask(self, computer_id: str, key: str, by: Person | None = None, **params: Any) -> Response:
        body = {"action_key": key, "params": params, "reason": "Printing is stuck"}
        path = f"{self.path}/computers/{computer_id}/action-requests"
        return (by or self.admin).post(path, body)

    def approve(self, request: dict[str, Any], by: Person | None = None) -> Response:
        path = f"{self.path}/action-requests/{request['id']}/approve"
        return (by or self.admin).post(path, {"request_hash": request["request_hash"]})

    def request(self, request_id: str) -> dict[str, Any]:
        found: dict[str, Any] = self.admin.get(f"{self.path}/action-requests/{request_id}").json()
        return found

    def ai_session(self, by: Person | None = None, *scopes: str) -> dict[str, Any]:
        """Let AI clients in, and create the token of one."""
        body = {"enabled": True, "reason": "Help the technicians"}
        assert self.admin.call("PUT", f"{self.path}/mcp-access", body).status_code == 200
        names = scopes or ("computers:read", "metrics:read", "actions:read", "actions:propose")
        body = {"label": "Laptop", "scopes": list(names)}
        response = (by or self.admin).post(f"{self.path}/mcp-sessions", body)
        assert response.status_code == 201, response.text
        created: dict[str, Any] = response.json()
        return created

    def enable_ai(self, enabled: bool = True, limit: int | None = None) -> Response:
        body = {"enabled": enabled, "daily_limit": limit, "reason": "Help the technicians"}
        response = self.admin.call("PUT", f"{self.path}/ai-settings", body)
        assert response.status_code == 200, response.text
        return response

    def diagnose(self, computer_id: str, by: Person | None = None, **changes: Any) -> Response:
        body = {"computer_id": computer_id, "symptom": "slow"} | changes
        return (by or self.admin).post(f"{self.path}/diagnoses", body)

    def add(self, person: Person, role: str, lab_id: str | None = None) -> Person:
        invitation = self.admin.post(
            f"{self.path}/invitations", {"email": person.email, "role": role, "lab_id": lab_id}
        )
        assert invitation.status_code == 201, invitation.text
        response = person.post(
            "/invitations/accept",
            {
                "token": invitation.json()["token"],
                "display_name": person.name,
                "password": PASSWORD,
            },
        )
        assert response.status_code == 200, response.text
        person.refresh_csrf()
        return person


def api_settings(**changes: Any) -> ApiSettings:
    values: dict[str, Any] = {
        "app_env": "test",
        "database_url": PostgresDsn(database_url("app_api")),
        "app_secret_key": SecretStr("test-secret-key-that-is-long-enough"),
        "token_signing_secret": SecretStr("test-token-secret-that-is-long-enough"),
        "mcp_service_secret": SecretStr(SERVICE_SECRET),
        "worker_service_secret": SecretStr(WORKER_SECRET),
        "ai_provider": "fake",
        "web_origins": [ORIGIN],
        "open_registration": True,
        "require_verified_email": False,
        "registrations_per_hour_per_ip": 100_000,
    }
    return ApiSettings(**(values | changes))


class World:
    """Everything a test needs to set a scene."""

    def __init__(self, app: Any, portal: Any) -> None:
        self.app = app
        self.portal = portal

    def person(self, name: str = "Sam Rivera") -> Person:
        return Person(self.app, self.portal, name)

    def college(self, name: str = "North College") -> College:
        return College(self.person("Ada Admin").register().enable_mfa(), name)

    def device(self, college: College, lab_id: str, name: str = "LAB-PC01") -> Device:
        device = Device(self, college.token(lab_id), name)
        assert device.enroll().status_code == 201
        return device

    def evaluate(self, college: College) -> None:
        """Run the worker's health check with the worker's own database role."""

        async def work() -> None:
            settings = Settings(
                app_env="test", database_url=PostgresDsn(database_url("app_worker"))
            )
            engine = create_engine(settings)
            job = Job(uuid4(), "default", "health.evaluate", UUID(college.id), {}, 1, 1)
            await tasks.evaluate_health(engine, job)
            await tasks.check_alert_rules(engine, job)
            await engine.dispose()

        asyncio.run(work())

    def clean_up(self) -> None:
        async def work() -> None:
            settings = Settings(
                app_env="test", database_url=PostgresDsn(database_url("app_worker"))
            )
            engine = create_engine(settings)
            await tasks.clean_up(
                engine, Job(uuid4(), "default", "metrics.clean_up", None, {}, 1, 1)
            )
            await engine.dispose()

        asyncio.run(work())

    def dispatch(self) -> int:
        """Run the dispatcher once with its own database role. Returns how many it signed."""

        async def work() -> int:
            settings = Settings(
                app_env="test", database_url=PostgresDsn(database_url("app_dispatcher"))
            )
            engine = create_engine(settings)
            try:
                return await dispatcher.run_once(engine, self.signer)
            finally:
                await engine.dispose()

        return asyncio.run(work())

    signer = CommandSigner("test-command-secret-that-is-long-enough")

    def new_device(self, token: str, name: str = "LAB-PC01") -> Device:
        return Device(self, token, name)

    def support(self) -> Person:
        person = self.person("Sky Support").register().enable_mfa()
        run_sql("UPDATE users SET platform_role = 'support' WHERE email = $1", person.email)
        return person

    sql = staticmethod(run_sql)
    database_url = staticmethod(database_url)
    settings = staticmethod(api_settings)

    def audit(self, college: College) -> list[tuple[str, str]]:
        rows = run_sql(
            "SELECT event_type, actor_type FROM audit_events WHERE org_id = $1::uuid ORDER BY seq",
            college.id,
        )
        return [(row["event_type"], row["actor_type"]) for row in rows]


@pytest.fixture
def world(database: None) -> Iterator[World]:
    run_sql("DELETE FROM login_attempts")
    # Computers of earlier tests are offline, so the dispatcher leaves them alone.
    run_sql("UPDATE computers SET last_seen_at = now() - interval '1 hour'")
    app = create_app(api_settings())
    with TestClient(app, base_url=ORIGIN) as main:
        yield World(app, main.portal)
