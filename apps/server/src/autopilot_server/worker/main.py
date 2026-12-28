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
from autopilot_server.error_reports import ErrorReporter
from autopilot_server.logging import configure_logging
from autopilot_server.mail import QUEUE as MAIL_QUEUE
from autopilot_server.worker import diagnosis, tasks
from autopilot_server.worker.mail import KINDS, Mailer, MailFailed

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
    errors: ErrorReporter | None = None,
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
        except MailFailed as exc:
            log.warning("mail_failed", job_id=str(job.id), kind=job.kind, reason=str(exc))
            error = f"mail_{exc}"
        except Exception as exc:
            log.exception("job_failed", job_id=str(job.id), kind=job.kind)
            if errors:
                errors.add(exc, str(job.id))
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


async def run_queue(
    engine: AsyncEngine,
    worker_id: str,
    queue: str,
    handlers: Mapping[str, Handler],
    lease_seconds: int,
    stop: asyncio.Event,
    errors: ErrorReporter,
) -> None:
    """Work that waits for others has a line of its own, so it never delays monitoring."""
    while not stop.is_set():
        found = False
        try:
            found = await run_once(
                engine,
                worker_id,
                handlers,
                queues=(queue,),
                lease_seconds=lease_seconds,
                errors=errors,
            )
        except Exception as error:
            log.warning("queue_poll_failed", queue=queue, error_type=type(error).__name__)
        if not found:
            await _wait(stop)


async def run(settings: WorkerSettings, stop: asyncio.Event) -> None:
    engine = create_engine(settings)
    worker_id = f"worker-{uuid4()}"
    log.info("worker_started", worker_id=worker_id)
    scheduler = tasks.Scheduler(alert_emails=bool(settings.smtp_host))
    runner = diagnosis.Runner(settings)
    mailer = Mailer(settings)
    mails = {f"mail.{kind}": mailer.handle for kind in KINDS}
    errors = ErrorReporter("worker")
    others = [
        asyncio.create_task(errors.run(engine)),
    ]
    others += [
        asyncio.create_task(
            run_queue(
                engine,
                f"{worker_id}-ai{n}",
                QUEUE,
                {JOB: runner.handle},
                AI_LEASE_SECONDS,
                stop,
                errors,
            )
        )
        for n in range(AI_WORKERS)
    ]
    others.append(
        asyncio.create_task(
            run_queue(engine, f"{worker_id}-mail", MAIL_QUEUE, mails, LEASE_SECONDS, stop, errors)
        )
    )
    try:
        while not stop.is_set():
            found = False
            try:
                await scheduler.tick(engine)
                found = await run_once(engine, worker_id, tasks.HANDLERS, errors=errors)
                # Touched only after reaching the database, so an outage shows as unhealthy.
                HEARTBEAT.touch()
            except Exception as error:
                log.warning("worker_poll_failed", error_type=type(error).__name__)
            if not found:
                await _wait(stop)
    finally:
        for task in others:
            # A diagnosis that is cut short is marked as failed by the next worker.
            task.cancel()
        await asyncio.gather(*others, return_exceptions=True)
        await errors.flush(engine)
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
