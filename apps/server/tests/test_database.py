"""Tests against the real database, using the real application roles."""

import asyncio
from collections.abc import Callable
from uuid import UUID

import pytest
from autopilot_server.db import jobs
from autopilot_server.worker import main as worker
from sqlalchemy import text
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.ext.asyncio import AsyncEngine

pytestmark = pytest.mark.db
EngineFor = Callable[[str], AsyncEngine]
APP_ROLES = ["app_api", "app_worker", "app_dispatcher"]


# Tests use the dispatch queue, because the running worker container never polls it.
async def add_job(engine: AsyncEngine, kind: str, **options: object) -> UUID | None:
    async with engine.begin() as conn:
        return await jobs.enqueue(conn, kind=kind, queue="dispatch", **options)  # type: ignore[arg-type]


async def read_job(engine: AsyncEngine, job_id: UUID | None) -> tuple[str, int, str | None]:
    async with engine.connect() as conn:
        row = await conn.execute(
            text("SELECT status, attempts, last_error FROM jobs WHERE id = :id"), {"id": job_id}
        )
        return tuple(row.one())


@pytest.mark.parametrize("role", APP_ROLES)
async def test_application_roles_are_restricted(engine_for: EngineFor, role: str) -> None:
    async with engine_for(role).connect() as conn:
        flags = (
            await conn.execute(
                text(
                    "SELECT rolsuper, rolbypassrls, rolcreaterole, rolcreatedb "
                    "FROM pg_roles WHERE rolname = current_user"
                )
            )
        ).one()
        owned = await conn.scalar(
            text("SELECT count(*) FROM pg_class WHERE relowner = current_user::regrole")
        )
    assert not any(flags)
    assert owned == 0


@pytest.mark.parametrize("role", APP_ROLES)
@pytest.mark.parametrize("statement", ["DELETE FROM jobs", "CREATE TABLE t (id int)"])
async def test_application_roles_cannot(engine_for: EngineFor, role: str, statement: str) -> None:
    with pytest.raises(ProgrammingError, match="permission denied"):
        async with engine_for(role).begin() as conn:
            await conn.execute(text(statement))


async def test_api_role_cannot_update_jobs(engine_for: EngineFor) -> None:
    with pytest.raises(ProgrammingError, match="permission denied"):
        async with engine_for("app_api").begin() as conn:
            await conn.execute(text("UPDATE jobs SET status = 'failed'"))


async def test_enqueue_rolls_back_with_its_transaction(
    engine_for: EngineFor, test_kind: str
) -> None:
    api = engine_for("app_api")
    async with api.connect() as conn:
        await jobs.enqueue(conn, kind=test_kind, queue="dispatch")
        await conn.rollback()
        count = await conn.scalar(
            text("SELECT count(*) FROM jobs WHERE kind = :kind"), {"kind": test_kind}
        )
    assert count == 0


async def test_dedupe_key_blocks_a_second_open_job(engine_for: EngineFor, test_kind: str) -> None:
    api = engine_for("app_api")
    assert await add_job(api, test_kind, dedupe_key=test_kind) is not None
    assert await add_job(api, test_kind, dedupe_key=test_kind) is None


async def test_concurrent_claims_never_overlap(engine_for: EngineFor, test_kind: str) -> None:
    dispatcher = engine_for("app_dispatcher")
    async with dispatcher.begin() as conn:
        for _ in range(5):
            await jobs.enqueue(conn, kind=test_kind, queue="dispatch")

    async def claim_one(number: int) -> UUID | None:
        async with dispatcher.begin() as conn:
            job = await jobs.claim(conn, queues=["dispatch"], worker_id=f"w{number}")
        return job.id if job else None

    claimed = [c for c in await asyncio.gather(*(claim_one(n) for n in range(10))) if c]
    assert len(claimed) == len(set(claimed)) == 5


async def test_expired_lease_is_reclaimed_and_old_worker_is_fenced_off(
    engine_for: EngineFor, test_kind: str
) -> None:
    engine = engine_for("app_dispatcher")
    async with engine.begin() as conn:
        await jobs.enqueue(conn, kind=test_kind, queue="dispatch", max_attempts=2)
    async with engine.begin() as conn:
        first = await jobs.claim(conn, queues=["dispatch"], worker_id="old", lease_seconds=0)
    async with engine.begin() as conn:
        second = await jobs.claim(conn, queues=["dispatch"], worker_id="new", lease_seconds=0)
    assert first and second and first.id == second.id
    async with engine.begin() as conn:
        assert await jobs.complete(conn, first, worker_id="old") is False
    # The last attempt also timed out, so the job fails instead of hanging forever.
    async with engine.begin() as conn:
        assert await jobs.claim(conn, queues=["dispatch"], worker_id="new") is None
    assert await read_job(engine, first.id) == ("failed", 2, "lease_expired")


async def test_worker_runs_handlers_and_records_failures(
    engine_for: EngineFor, test_kind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(worker, "QUEUES", ("dispatch",))
    engine = engine_for("app_worker")
    seen: list[UUID] = []

    async def succeed(_: AsyncEngine, job: jobs.Job) -> None:
        seen.append(job.id)

    async def explode(_: AsyncEngine, job: jobs.Job) -> None:
        raise ValueError("private detail")

    async def enqueue() -> UUID | None:
        async with engine.begin() as conn:
            return await jobs.enqueue(conn, kind=test_kind, queue="dispatch", max_attempts=1)

    good = await enqueue()
    assert await worker.run_once(engine, "w", {test_kind: succeed})
    assert seen == [good]
    assert await read_job(engine, good) == ("succeeded", 1, None)

    bad = await enqueue()
    assert await worker.run_once(engine, "w", {test_kind: explode})
    assert await read_job(engine, bad) == ("failed", 1, "ValueError")

    unknown = await enqueue()
    assert await worker.run_once(engine, "w", {})
    assert await read_job(engine, unknown) == ("failed", 1, "unknown_job_kind")
