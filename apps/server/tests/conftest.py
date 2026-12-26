"""Database tests use the real PostgreSQL container and its real roles."""

import os
from collections.abc import AsyncIterator, Callable
from pathlib import Path

import pytest
from autopilot_server.config import Settings
from autopilot_server.db.engine import create_engine
from pydantic import PostgresDsn
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

ENV_FILE = Path(__file__).parents[3] / ".env"


def read_env() -> dict[str, str]:
    lines = ENV_FILE.read_text(encoding="utf-8").splitlines() if ENV_FILE.exists() else []
    pairs = (line.split("=", 1) for line in lines if "=" in line and not line.startswith("#"))
    return {key.strip(): value.strip() for key, value in pairs} | dict(os.environ)


def settings_for(role: str) -> Settings:
    env = read_env()
    password = env.get(f"{role.upper()}_PASSWORD")
    if not password:
        pytest.fail("No .env file. Run: python scripts/setup_env.py")
    port = env.get("POSTGRES_PORT", "5432")
    url = f"postgresql://{role}:{password}@127.0.0.1:{port}/autopilot"
    return Settings(app_env="test", database_url=PostgresDsn(url))


@pytest.fixture
async def engine_for() -> AsyncIterator[Callable[[str], AsyncEngine]]:
    engines: list[AsyncEngine] = []

    def make(role: str) -> AsyncEngine:
        engines.append(create_engine(settings_for(role)))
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
