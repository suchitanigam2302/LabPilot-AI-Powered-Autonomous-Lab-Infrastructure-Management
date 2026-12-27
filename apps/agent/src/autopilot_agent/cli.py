"""Read-only monitoring agent for lab computers."""

import argparse
import getpass
import json
import logging
import logging.handlers
import os
import signal
import sys
import threading
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

import psutil
from autopilot_contracts import PROTOCOL_VERSION, EnrollRequest, EnrollResponse
from autopilot_contracts.exchange import default_exchange
from autopilot_process_catalog import CATALOG

from autopilot_agent import __version__, collectors, hardware, identity
from autopilot_agent.client import Client, Refused, Unavailable, check_url
from autopilot_agent.exchange import Exchange
from autopilot_agent.joining import Setup, join, prepare, remove_data
from autopilot_agent.processes import ProcessReader
from autopilot_agent.runner import Runner
from autopilot_agent.service import serve
from autopilot_agent.shutdown import finish_before_shutdown
from autopilot_agent.store import Buffer, Identity, default_folder, prepare_folder

log = logging.getLogger("autopilot_agent")
TOKEN_VARIABLE = "AUTOPILOT_ENROLLMENT_TOKEN"  # noqa: S105 - a variable name


def environment_report() -> dict[str, object]:
    """Describe whether the agent can run here. Collects no monitoring data."""
    return {
        "agent_version": __version__,
        "protocol_version": PROTOCOL_VERSION,
        "system": sys.platform,
        "supported": identity.os_family() is not None,
        "psutil_version": psutil.__version__,
    }


def show() -> dict[str, object]:
    """Exactly what could be sent, so anyone can check it. Nothing is sent."""
    collectors.start_measuring()
    minute = datetime.now(UTC).replace(second=0, microsecond=0)
    threading.Event().wait(1)
    return {
        "computer": identity.inventory().model_dump(),
        "sample": collectors.sample(minute).model_dump(mode="json"),
        "system_processes_if_selected": [
            reading.model_dump() for reading in ProcessReader().read(CATALOG)
        ],
    }


def ask_for_token() -> str:
    return os.environ.get(TOKEN_VARIABLE) or getpass.getpass("Enrollment token: ")


def setup(folder: Path, server: str, token: str | None, *, replace: bool) -> str:
    """Let the installed agent join a lab by itself."""
    check_url(server)
    if not folder.is_dir():
        raise SystemExit("Install the agent first.")
    # Only the Windows installer passes the token, and nobody watches it.
    waits = token is None
    if not prepare(folder, server, token or ask_for_token(), replace=replace):
        return "This computer is already enrolled. Use --replace to enroll it again."
    if replace:
        return "Restart the agent's service to enroll this computer again."
    pause = threading.Event()
    for _ in range(30 if waits else 0):
        pause.wait(1)
        if Identity.path(folder).exists():
            return "Enrolled."
        if not Setup.path(folder).exists():
            raise SystemExit("The server refused the token. See the agent's log.")
    return "The agent will join as soon as it can reach the server. See its log."


def enroll(folder: Path, server: str, token: str | None = None, *, replace: bool) -> str:
    server = check_url(server)
    family = identity.os_family()
    if family is None:
        raise SystemExit("This operating system is not supported.")
    prepare_folder(folder)
    if Identity.path(folder).exists() and not replace:
        raise SystemExit("This computer is already enrolled. Use --replace to enroll it again.")
    if sys.platform != "win32" and os.geteuid() == 0:
        # Root sees other hardware identifiers than the service, and would own the files.
        raise SystemExit("Use this instead: autopilot-agent setup")
    # Not a command-line option, because other accounts can see those.
    token = token or ask_for_token()
    found = hardware.read() if sys.platform != "win32" else None
    fingerprint = found.fingerprint() if found else identity.fingerprint()
    if found and not found.copies_are_noticed:
        print(
            "Warning: this computer shows no hardware identifier. If its disk is copied, "
            "the copy cannot be told apart.",
            file=sys.stderr,
        )
    details = identity.inventory()
    reply = Client(server, fingerprint).post(
        "/enroll",
        EnrollRequest(
            enrollment_token=token.strip(),
            fingerprint_hash=fingerprint,
            hostname=details.hostname,
            os_family=family,
            os_version=details.os_version,
            agent_version=__version__,
        ),
        EnrollResponse,
    )
    Identity(
        server_url=server,
        computer_id=reply.computer_id,
        credential=reply.credential,
        org_id=reply.org_id,
        fingerprint=fingerprint if found else None,
        hardware=found,
    ).save(folder)
    # Anything kept from an earlier enrollment belongs to that one.
    for name in ("buffer.sqlite3", "buffer.sqlite3-journal"):
        (folder / name).unlink(missing_ok=True)
    return f"Enrolled as {reply.computer_id}."


def start_log(folder: Path, log_file: bool) -> None:
    handler: logging.Handler = logging.StreamHandler()
    if log_file:
        handler = logging.handlers.RotatingFileHandler(
            folder / "agent.log", maxBytes=1_000_000, backupCount=2, encoding="utf-8"
        )
    logging.basicConfig(
        level=logging.INFO, handlers=[handler], format="%(asctime)s %(levelname)s %(message)s"
    )


def run(folder: Path, log_file: bool) -> None:
    if sys.platform != "win32" and os.geteuid() == 0:
        raise SystemExit("Do not run the agent as root. It needs no special rights.")
    prepare_folder(folder)
    start_log(folder, log_file)
    stop = threading.Event()
    for name in (signal.SIGINT, signal.SIGTERM):
        signal.signal(name, lambda *_: stop.set())
    finished = threading.Event()
    finish_before_shutdown(stop, finished)
    try:
        work(folder, stop)
    finally:
        finished.set()


def work(folder: Path, stop: threading.Event) -> None:
    """Join a lab if necessary, then monitor until stopped."""
    saved = join(
        folder, stop, lambda new: enroll(folder, new.server, new.token, replace=new.replace)
    )
    if saved is None:
        return
    buffer = Buffer(folder)
    try:
        fingerprint, improved = identity.enrolled_fingerprint(saved)

        def remember() -> None:
            try:
                if improved:
                    improved.save(folder)
            except OSError as error:
                # Tried again at the next start.
                log.warning("cannot save the hardware record: %s", error)

        client = Client(saved.server_url, fingerprint, saved.credential)
        exchange = Exchange(default_exchange())
        Runner(client, buffer, exchange=exchange, accepted=remember).run(stop)
    finally:
        buffer.close()


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="autopilot-agent", description=__doc__)
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument("--data-dir", type=Path, default=default_folder())
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("check", help="check that the agent can run on this computer")
    commands.add_parser("show", help="print what would be collected here, without sending it")
    joining = commands.add_parser(
        "enroll",
        help=f"connect this computer to a lab; asks for the token or reads {TOKEN_VARIABLE}",
    )
    joining.add_argument("--server", required=True, help="for example https://lab.example.com")
    joining.add_argument("--replace", action="store_true", help="replace an earlier enrollment")
    installed = commands.add_parser(
        "setup",
        help=f"let the installed agent join a lab; asks for the token or reads {TOKEN_VARIABLE}",
    )
    installed.add_argument("--server", required=True, help="for example https://lab.example.com")
    installed.add_argument("--replace", action="store_true", help="replace an earlier enrollment")
    # Other accounts may see it, so people should not use it.
    installed.add_argument("--token", help=argparse.SUPPRESS)
    commands.add_parser("remove-data", help="delete the credential, stored readings and log")
    if sys.platform == "win32":
        commands.add_parser("service", help="used by Windows to start the agent")
    running = commands.add_parser("run", help="monitor this computer until stopped")
    running.add_argument("--log-file", action="store_true", help="log to a file in the data folder")
    args = parser.parse_args(argv)

    if args.command == "check":
        report = environment_report()
        print(json.dumps(report, indent=2))
        return 0 if report["supported"] else 1
    if args.command == "show":
        print(json.dumps(show(), indent=2))
        return 0
    try:
        if args.command == "enroll":
            print(enroll(args.data_dir, args.server, replace=args.replace))
        elif args.command == "setup":
            print(setup(args.data_dir, args.server, args.token, replace=args.replace))
        elif args.command == "remove-data":
            remove_data(args.data_dir)
        elif args.command == "service":
            start_log(args.data_dir, log_file=True)
            serve(lambda stop: work(args.data_dir, stop))
        else:
            run(args.data_dir, args.log_file)
    except Unavailable as error:
        raise SystemExit(f"The server cannot be reached: {error}") from None
    except (Refused, ValueError, OSError) as error:
        raise SystemExit(str(error)) from None
    return 0


if __name__ == "__main__":
    sys.exit(main())
