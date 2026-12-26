"""Database tests use real PostgreSQL and the real application roles.

They run in their own database, recreated for each run, so they never touch
development data.
"""

import asyncio
import os
import subprocess
import sys
import time
from collections.abc import AsyncIterator, Callable, Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import asyncpg
import pyotp
import pytest
from autopilot_server.api.main import create_app
from autopilot_server.config import ApiSettings, Settings
from autopilot_server.db.engine import create_engine
from fastapi.testclient import TestClient
from httpx import Response
from pydantic import PostgresDsn, SecretStr
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

SERVER_DIR = Path(__file__).parents[1]
ENV_FILE = SERVER_DIR.parents[1] / ".env"
TEST_DATABASE = "autopilot_test"
ORIGIN = "https://testserver"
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
        response = self.post("/me/mfa/enable", {"code": self.code()})
        assert response.status_code == 200, response.text
        self.recovery_codes = response.json()["recovery_codes"]
        return self


class College:
    """An organization with an administrator."""

    def __init__(self, admin: Person, name: str) -> None:
        self.admin = admin
        response = admin.post("/orgs", {"name": name})
        assert response.status_code == 201, response.text
        self.id: str = response.json()["id"]
        self.slug: str = response.json()["slug"]
        self.path = f"/orgs/{self.id}"

    def add_lab(self, name: str) -> str:
        response = self.admin.post(f"{self.path}/labs", {"name": name, "timezone": "Asia/Kolkata"})
        assert response.status_code == 201, response.text
        lab_id: str = response.json()["id"]
        return lab_id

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
        "web_origins": [ORIGIN],
        "open_registration": True,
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

    def support(self) -> Person:
        person = self.person("Sky Support").register().enable_mfa()
        run_sql("UPDATE users SET platform_role = 'support' WHERE email = $1", person.email)
        return person

    sql = staticmethod(run_sql)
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
    app = create_app(api_settings())
    with TestClient(app, base_url=ORIGIN) as main:
        yield World(app, main.portal)
