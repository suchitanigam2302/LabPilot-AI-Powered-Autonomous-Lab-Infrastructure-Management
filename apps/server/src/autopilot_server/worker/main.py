"""Worker process: leases jobs and runs their handlers."""

import argparse
import asyncio
import signal
import sys
import tempfile
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from pathlib import Path
from uuid import uuid4

import structlog
from sqlalchemy.ext.asyncio import AsyncEngine

from autopilot_server.config import WorkerSettings
from autopilot_server.db import jobs
from autopilot_server.db.engine import create_engine
from autopilot_server.diagnoses import JOB, QUEUE
from autopilot_server.logging import configure_logging
from autopilot_server.worker import diagnosis, tasks

log = structlog.stdlib.get_logger(__name__)

Handler = Callable[[AsyncEngine, jobs.Job], Awaitable[None]]
# The dispatcher takes no jobs. It reads approved requests itself.
QUEUES = ("default",)
POLL_SECONDS = 2.0
LEASE_SECONDS = 60
LEASE_MARGIN_SECONDS = 10  # Handlers stop before the lease ends, so no job runs twice.
# Diagnoses wait for an AI provider, so they never share a line with monitoring.
AI_WORKERS = 2
AI_LEASE_SECONDS = 180
HEARTBEAT = Path(tempfile.gettempdir()) / "autopilot-worker.alive"
HEARTBEAT_MAX_AGE_SECONDS = 90


async def run_once(
    engine: AsyncEngine,
    worker_id: str,
    handlers: Mapping[str, Handler],
    *,
    queues: Sequence[str] | None = None,
    lease_seconds: int = LEASE_SECONDS,
) -> bool:
    """Run at most one job. Returns whether a job was found."""
    async with engine.begin() as conn:
        job = await jobs.claim(
            conn, queues=queues or QUEUES, worker_id=worker_id, lease_seconds=lease_seconds
        )
    if job is None:
        return False

    error: str | None = None
    handler = handlers.get(job.kind)
    if handler is None:
        error = "unknown_job_kind"
    else:
        try:
            async with asyncio.timeout(lease_seconds - LEASE_MARGIN_SECONDS):
                await handler(engine, job)
        except Exception as exc:
            log.exception("job_failed", job_id=str(job.id), kind=job.kind)
            error = type(exc).__name__

    async with engine.begin() as conn:
        if error is None:
            held = await jobs.complete(conn, job, worker_id=worker_id)
        else:
            held = await jobs.fail(conn, job, worker_id=worker_id, error=error)
    log.info("job_finished", job_id=str(job.id), kind=job.kind, error=error, lease_held=held)
    return True


async def _wait(stop: asyncio.Event) -> None:
    try:
        await asyncio.wait_for(stop.wait(), POLL_SECONDS)
    except TimeoutError:
        pass


async def run_diagnoses(
    engine: AsyncEngine, worker_id: str, handler: Handler, stop: asyncio.Event
) -> None:
    while not stop.is_set():
        found = False
        try:
            found = await run_once(
                engine,
                worker_id,
                {JOB: handler},
                queues=(QUEUE,),
                lease_seconds=AI_LEASE_SECONDS,
            )
        except Exception as error:
            log.warning("diagnosis_poll_failed", error_type=type(error).__name__)
        if not found:
            await _wait(stop)


async def run(settings: WorkerSettings, stop: asyncio.Event) -> None:
    engine = create_engine(settings)
    worker_id = f"worker-{uuid4()}"
    log.info("worker_started", worker_id=worker_id)
    scheduler = tasks.Scheduler()
    runner = diagnosis.Runner(settings)
    diagnosing = [
        asyncio.create_task(run_diagnoses(engine, f"{worker_id}-ai{n}", runner.handle, stop))
        for n in range(AI_WORKERS)
    ]
    try:
        while not stop.is_set():
            found = False
            try:
                await scheduler.tick(engine)
                found = await run_once(engine, worker_id, tasks.HANDLERS)
                # Touched only after reaching the database, so an outage shows as unhealthy.
                HEARTBEAT.touch()
            except Exception as error:
                log.warning("worker_poll_failed", error_type=type(error).__name__)
            if not found:
                await _wait(stop)
    finally:
        for task in diagnosing:
            # A diagnosis that is cut short is marked as failed by the next worker.
            task.cancel()
        await asyncio.gather(*diagnosing, return_exceptions=True)
        await engine.dispose()
        log.info("worker_stopped", worker_id=worker_id)


def is_alive() -> bool:
    try:
        return time.time() - HEARTBEAT.stat().st_mtime < HEARTBEAT_MAX_AGE_SECONDS
    except FileNotFoundError:
        return False


async def serve() -> None:
    settings = WorkerSettings()
    configure_logging(settings.log_level)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: loop.call_soon_threadsafe(stop.set))
    await run(settings, stop)


def main() -> None:
    parser = argparse.ArgumentParser(description="AI Lab Autopilot worker")
    parser.add_argument("--check", action="store_true", help="exit 0 if the worker is healthy")
    if parser.parse_args().check:
        sys.exit(0 if is_alive() else 1)
    asyncio.run(serve())
