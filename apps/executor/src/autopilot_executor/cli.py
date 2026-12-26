"""Runs signed, allowlisted maintenance actions on this lab computer."""

import argparse
import ctypes
import json
import logging
import logging.handlers
import os
import signal
import sys
import threading
from collections.abc import Sequence
from pathlib import Path

from autopilot_action_catalog import CATALOG
from autopilot_contracts.exchange import default_exchange

from autopilot_executor import __version__
from autopilot_executor.config import Config, default_state
from autopilot_executor.journal import Journal
from autopilot_executor.service import Executor

# High-risk actions stay off until an administrator of this computer allows them.
DEFAULT_ACTIONS = sorted(key for key, action in CATALOG.items() if action.risk != "high")


def is_administrator() -> bool:
    if sys.platform == "win32":
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    return os.geteuid() == 0


def setup(state: Path, agent_data: Path, keys: list[str], allow: list[str]) -> str:
    """Pin this computer's identity and the dispatcher's key. Read once, never updated remotely."""
    identity = json.loads((agent_data / "identity.json").read_text(encoding="utf-8"))
    if not identity.get("org_id"):
        raise SystemExit(
            "Enroll the monitoring agent again first: autopilot-agent enroll --replace"
        )
    config = Config(
        org_id=identity["org_id"],
        computer_id=identity["computer_id"],
        dispatcher_keys=keys,
        allowed_actions=sorted({*DEFAULT_ACTIONS, *allow}),
    )
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    temporary = state / "config.tmp"
    temporary.unlink(missing_ok=True)
    handle = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(handle, "w", encoding="utf-8") as file:
        file.write(config.model_dump_json(indent=2))
    os.replace(temporary, Config.path(state))
    return f"This computer accepts: {', '.join(config.allowed_actions)}."


def run(state: Path, exchange: Path, log_file: bool) -> None:
    config = Config.load(state)
    handler: logging.Handler = logging.StreamHandler()
    if log_file:
        handler = logging.handlers.RotatingFileHandler(
            state / "executor.log", maxBytes=1_000_000, backupCount=2, encoding="utf-8"
        )
    logging.basicConfig(
        level=logging.INFO, handlers=[handler], format="%(asctime)s %(levelname)s %(message)s"
    )
    stop = threading.Event()
    for name in (signal.SIGINT, signal.SIGTERM):
        signal.signal(name, lambda *_: stop.set())
    journal = Journal(state)
    try:
        Executor(config, journal, exchange).run(stop)
    finally:
        journal.close()


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="autopilot-executor", description=__doc__)
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument("--state-dir", type=Path, default=default_state())
    commands = parser.add_subparsers(dest="command", required=True)
    pinning = commands.add_parser("setup", help="pin the dispatcher's key; run by the installer")
    pinning.add_argument("--agent-data", type=Path, required=True)
    pinning.add_argument("--dispatcher-key", action="append", required=True)
    pinning.add_argument(
        "--allow",
        action="append",
        default=[],
        choices=sorted(CATALOG),
        help="also allow a high-risk action on this computer",
    )
    running = commands.add_parser("run", help="wait for signed commands until stopped")
    running.add_argument("--exchange", type=Path, default=default_exchange())
    running.add_argument("--log-file", action="store_true")
    args = parser.parse_args(argv)
    if not is_administrator():
        raise SystemExit("The executor needs administrator rights.")
    try:
        if args.command == "setup":
            print(setup(args.state_dir, args.agent_data, args.dispatcher_key, args.allow))
        else:
            run(args.state_dir, args.exchange, args.log_file)
    except (ValueError, OSError) as error:
        raise SystemExit(str(error)) from None
    return 0


if __name__ == "__main__":
    sys.exit(main())
