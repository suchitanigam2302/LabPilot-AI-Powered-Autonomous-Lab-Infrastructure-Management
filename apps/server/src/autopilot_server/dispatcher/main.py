"""Dispatcher process. It has no network port, and talks only to the database."""

import argparse
import asyncio
import signal
import sys
import tempfile
import time
from pathlib import Path

import structlog

from autopilot_server.config import DispatcherSettings
from autopilot_server.db.engine import create_engine
from autopilot_server.dispatcher import service
from autopilot_server.dispatcher.envelope import CommandSigner
from autopilot_server.logging import configure_logging

log = structlog.stdlib.get_logger(__name__)
POLL_SECONDS = 2.0
HEARTBEAT = Path(tempfile.gettempdir()) / "autopilot-dispatcher.alive"
HEARTBEAT_MAX_AGE_SECONDS = 60


async def run(settings: DispatcherSettings, stop: asyncio.Event) -> None:
    signer = CommandSigner(settings.command_signing_secret.get_secret_value())
    engine = create_engine(settings)
    log.info("dispatcher_started", key_id=signer.key_id)
    try:
        while not stop.is_set():
            try:
                await service.run_once(engine, signer)
                # Touched only after reaching the database, so an outage shows as unhealthy.
                HEARTBEAT.touch()
            except Exception as error:
                log.warning("dispatcher_poll_failed", error_type=type(error).__name__)
            try:
                await asyncio.wait_for(stop.wait(), POLL_SECONDS)
            except TimeoutError:
                pass
    finally:
        await engine.dispose()
        log.info("dispatcher_stopped")


def is_alive() -> bool:
    try:
        return time.time() - HEARTBEAT.stat().st_mtime < HEARTBEAT_MAX_AGE_SECONDS
    except FileNotFoundError:
        return False


def check_environment(settings: DispatcherSettings) -> None:
    if settings.app_env == "production":
        # A key in an environment variable can be copied. See docs/IMPLEMENTATION_PLAN.md, S4.
        raise SystemExit("Production needs the signing key in a key management service first.")


async def serve(settings: DispatcherSettings) -> None:
    configure_logging(settings.log_level)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: loop.call_soon_threadsafe(stop.set))
    await run(settings, stop)


def main() -> None:
    parser = argparse.ArgumentParser(description="AI Lab Autopilot dispatcher")
    parser.add_argument("--check", action="store_true", help="exit 0 if the dispatcher is healthy")
    parser.add_argument(
        "--public-key", action="store_true", help="print the key to pin on lab computers"
    )
    args = parser.parse_args()
    if args.check:
        sys.exit(0 if is_alive() else 1)
    settings = DispatcherSettings()
    if args.public_key:
        print(CommandSigner(settings.command_signing_secret.get_secret_value()).public_key)
        return
    check_environment(settings)
    asyncio.run(serve(settings))
