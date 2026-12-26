import argparse
import json
import platform
import sys
from collections.abc import Sequence

import psutil
from autopilot_contracts import PROTOCOL_VERSION

from autopilot_agent import __version__

SUPPORTED_SYSTEMS = ("Windows", "Linux")


def environment_report() -> dict[str, object]:
    """Describe whether the agent can run here. Collects no monitoring data."""
    system = platform.system()
    return {
        "agent_version": __version__,
        "protocol_version": PROTOCOL_VERSION,
        "system": system,
        "supported": system in SUPPORTED_SYSTEMS,
        "psutil_version": psutil.__version__,
        "temperature_sensors_available": hasattr(psutil, "sensors_temperatures"),
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="autopilot-agent", description=__doc__)
    parser.add_argument("--version", action="version", version=__version__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("check", help="check that the agent can run on this computer")
    parser.parse_args(argv)

    report = environment_report()
    print(json.dumps(report, indent=2))
    return 0 if report["supported"] else 1


if __name__ == "__main__":
    sys.exit(main())
