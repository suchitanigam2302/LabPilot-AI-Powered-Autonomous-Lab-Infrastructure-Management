"""Connects this computer to its lab without anyone present.

The installer leaves the server's address and the enrollment token in the data
folder. The agent uses them once a network is there, then deletes them.
"""

import logging
import os
import random
import threading
from collections.abc import Callable
from pathlib import Path

from pydantic import BaseModel, ValidationError

from autopilot_agent.client import Refused, Unavailable, check_url
from autopilot_agent.store import Identity, write_private

log = logging.getLogger("autopilot_agent")

LOOK_SECONDS = 5
FIRST_RETRY_SECONDS = 15
MAX_RETRY_SECONDS = 300
# The server counts refusals, and other computers of the lab use the same token.
MAX_REFUSED_SECONDS = 3600


class Setup(BaseModel):
    server: str
    token: str
    # Whether to leave an earlier enrollment behind.
    replace: bool = False

    @staticmethod
    def path(folder: Path) -> Path:
        return folder / "setup.json"

    def save(self, folder: Path) -> None:
        write_private(self.path(folder), self.model_dump_json())

    @classmethod
    def load(cls, folder: Path) -> "Setup | None":
        try:
            return cls.model_validate_json(cls.path(folder).read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (ValidationError, UnicodeDecodeError):
            log.error("the setup file is damaged; run the setup again")
            cls.forget(folder)
            return None

    @classmethod
    def forget(cls, folder: Path) -> None:
        cls.path(folder).unlink(missing_ok=True)


def prepare(folder: Path, server: str, token: str, *, replace: bool) -> bool:
    """Leave everything for the agent to join. False if this computer already did."""
    server, token = check_url(server), token.strip()
    if not token:
        raise ValueError("Give an enrollment token.")
    if Identity.path(folder).exists() and not replace:
        return False
    Setup(server=server, token=token, replace=replace).save(folder)
    return True


def join(
    folder: Path,
    stop: threading.Event,
    enroll: Callable[[Setup], str],
    jitter: Callable[[float, float], float] = random.uniform,
) -> Identity | None:
    """Wait until this computer belongs to a lab. None if the agent has to stop first."""
    failures = 0
    waiting = False
    while not stop.is_set():
        setup = Setup.load(folder)
        saved = Identity.load(folder)
        if saved and not (setup and setup.replace):
            Setup.forget(folder)
            return saved
        if setup is None:
            if not waiting:
                log.info("waiting for: autopilot-agent setup")
            waiting = True
            stop.wait(LOOK_SECONDS)
            continue
        waiting = False
        try:
            log.info(enroll(setup))
            Setup.forget(folder)
            continue
        except Unavailable as error:
            longest, reason = MAX_RETRY_SECONDS, f"the server cannot be reached: {error}"
        except Refused as error:
            if error.code == "invalid_enrollment_token":
                log.error("cannot join: %s", error)
                Setup.forget(folder)
                continue
            # For example while monitoring is off, or just after a reinstallation.
            longest, reason = MAX_REFUSED_SECONDS, str(error)
        limit = min(longest, FIRST_RETRY_SECONDS * 2 ** min(failures, 10))
        failures += 1
        # Computers of a lab start together, so they must not all return together.
        delay = jitter(limit / 2, limit)
        log.warning("cannot join yet (%s), retrying in %.0f s", reason, delay)
        _wait(folder, setup, stop, delay)
    return None


def _wait(folder: Path, used: Setup, stop: threading.Event, seconds: float) -> None:
    """Wait, but not after someone has given a new token."""
    while seconds > 0 and not stop.is_set() and Setup.load(folder) == used:
        stop.wait(min(LOOK_SECONDS, seconds))
        seconds -= LOOK_SECONDS


def remove_data(folder: Path) -> None:
    """Delete everything the agent has stored, including its credential."""
    for pattern in ("identity.*", "setup.*", "buffer.sqlite3*", "agent.log*"):
        for file in folder.glob(pattern):
            file.unlink(missing_ok=True)
    if folder.is_dir() and not any(folder.iterdir()):
        os.rmdir(folder)
