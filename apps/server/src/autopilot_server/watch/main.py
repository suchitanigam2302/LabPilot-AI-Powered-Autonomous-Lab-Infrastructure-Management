"""Tells the platform team by email when LabPilot itself has a problem.

It runs apart from the worker and sends its emails itself, so that a stopped worker, a
full queue or a missing database cannot keep it quiet.
"""

import argparse
import asyncio
import logging
import shutil
import signal
import smtplib
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path

import httpx2
import structlog
from sqlalchemy.ext.asyncio import AsyncEngine

from autopilot_server.config import WatchSettings
from autopilot_server.db.engine import create_engine
from autopilot_server.logging import configure_logging
from autopilot_server.smtp import Send, deliver, write
from autopilot_server.watch.checks import (
    DATABASE_CHECKS,
    TITLES,
    News,
    Tracker,
    database_problems,
    disk_problems,
    read_status,
)

log = structlog.stdlib.get_logger(__name__)
TIMEOUT_SECONDS = 10
ALIVE = Path(tempfile.gettempdir()) / "autopilot-watch.alive"
ALIVE_MAX_AGE_SECONDS = 300


def describe(news: News) -> tuple[str, str]:
    """Subject and text of the email."""
    names = [TITLES[key] for key in (*news.started, *news.continuing)]
    if names:
        more = f" (and {len(names) - 1} more)" if len(names) > 1 else ""
        subject = f"[LabPilot] Problem: {names[0]}{more}"
    else:
        subject = f"[LabPilot] Over: {TITLES[news.ended[0]]}"
    parts = [
        f"{heading}\n" + "\n".join(f"- {TITLES[key]}. {detail}" for key, detail in items.items())
        for heading, items in (("NEW", news.started), ("STILL GOING ON", news.continuing))
        if items
    ]
    if news.ended:
        parts.append("NO LONGER SEEN\n" + "\n".join(f"- {TITLES[key]}" for key in news.ended))
    parts.append('What to do: "When you get an alert" in docs/OPERATIONS.md')
    return subject, "\n\n".join(parts) + "\n"


class Watch:
    def __init__(
        self,
        settings: WatchSettings,
        engine: AsyncEngine,
        send: Send = deliver,
        transport: httpx2.AsyncBaseTransport | None = None,
    ) -> None:
        self._settings = settings
        self._engine = engine
        self._send = send
        self._transport = transport
        self._tracker = Tracker()

    async def round(self, now: datetime) -> None:
        found: dict[str, str] = {}
        unknown: frozenset[str] = frozenset()
        async with httpx2.AsyncClient(timeout=TIMEOUT_SECONDS, transport=self._transport) as http:
            found |= await self._ask_api(http)
            usage = await asyncio.to_thread(shutil.disk_usage, "/")
            found |= disk_problems(usage.free, usage.total)
            try:
                async with asyncio.timeout(TIMEOUT_SECONDS), self._engine.connect() as conn:
                    status = await read_status(conn)
                found |= database_problems(
                    status,
                    expect_backups=self._settings.expect_backups,
                    size_limit_gb=self._settings.database_size_limit_gb,
                )
            except Exception as error:
                # Only the type: connection errors can include host and user names.
                found["database"] = f"{type(error).__name__}."
                unknown = DATABASE_CHECKS
            self._tracker.update(found, unknown)
            if await self._tell(now):
                await self._sign_of_life(http)

    async def _ask_api(self, http: httpx2.AsyncClient) -> dict[str, str]:
        if not self._settings.api_url:
            return {}
        try:
            code = (await http.get(f"{self._settings.api_url}/readyz")).status_code
        except httpx2.HTTPError as error:
            return {"api": f"{type(error).__name__}."}
        return {} if code == 200 else {"api": f"It answers with status {code}."}

    async def _tell(self, now: datetime) -> bool:
        """Returns False if someone should know something, but could not be told."""
        news = self._tracker.news(now)
        recipients = self._settings.recipients
        if not news:
            return bool(recipients) or not self._tracker.open
        for key, detail in (news.started | news.continuing).items():
            log.error("platform_problem", check=key, detail=detail)
        for key in news.ended:
            log.info("platform_problem_ended", check=key)
        if recipients and not await self._mail(*describe(news)):
            return False  # Tried again in the next round.
        self._tracker.told(news, now)
        return bool(recipients) or not self._tracker.open

    async def _mail(self, subject: str, body: str) -> bool:
        reached = False
        for address in self._settings.recipients:
            message = write(self._settings, address, subject, body)
            try:
                await asyncio.to_thread(self._send, self._settings, message)
                reached = True
            except (OSError, smtplib.SMTPException) as error:
                log.error("alert_not_sent", error_type=type(error).__name__)
        return reached

    async def _sign_of_life(self, http: httpx2.AsyncClient) -> None:
        """An outside service raises the alarm when this stops, for example with the server."""
        url = self._settings.heartbeat_url.get_secret_value()
        if not url:
            return
        try:
            (await http.get(url)).raise_for_status()
        except httpx2.HTTPError as error:
            # Its address is secret, and the message would contain it.
            log.warning("heartbeat_not_sent", error_type=type(error).__name__)


async def run(settings: WatchSettings, stop: asyncio.Event) -> None:
    engine = create_engine(settings)
    watch = Watch(settings, engine)
    log.info("watch_started")
    if not settings.recipients:
        log.warning("alerts_only_in_this_log", hint="Set ALERT_EMAILS and SMTP_HOST")
    try:
        while not stop.is_set():
            try:
                await watch.round(datetime.now(UTC))
                ALIVE.touch()
            except Exception as error:
                log.error("watch_round_failed", error_type=type(error).__name__)
            try:
                await asyncio.wait_for(stop.wait(), settings.watch_seconds)
            except TimeoutError:
                pass
    finally:
        await engine.dispose()


def is_alive() -> bool:
    try:
        return time.time() - ALIVE.stat().st_mtime < ALIVE_MAX_AGE_SECONDS
    except FileNotFoundError:
        return False


async def serve() -> None:
    settings = WatchSettings()
    configure_logging(settings.log_level)
    # Otherwise it logs every address that it asks, including the secret one.
    for name in ("httpx2", "httpcore2"):
        logging.getLogger(name).setLevel(logging.WARNING)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: loop.call_soon_threadsafe(stop.set))
    await run(settings, stop)


def main() -> None:
    parser = argparse.ArgumentParser(description="AI Lab Autopilot watch")
    parser.add_argument("--check", action="store_true", help="exit 0 if it is running")
    if parser.parse_args().check:
        sys.exit(0 if is_alive() else 1)
    asyncio.run(serve())
