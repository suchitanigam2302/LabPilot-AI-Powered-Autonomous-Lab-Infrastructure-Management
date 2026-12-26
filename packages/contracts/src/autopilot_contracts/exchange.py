"""The folder where the monitoring agent and the executor pass messages.

inbox/<command_id>.command   written by the agent: a signed envelope
outbox/<command_id>.json     written by the executor: a CommandEvent
outbox/status.json           written by the executor every minute: an ExecutorStatus

A folder needs no port or pipe that another account could reach. Only
administrators can create it, so its existence shows that they installed the
executor. The executor trusts signatures, never the files themselves.
"""

import os
import sys
from pathlib import Path

INBOX = "inbox"
OUTBOX = "outbox"
STATUS_FILE = "status.json"
COMMAND_SUFFIX = ".command"
EVENT_SUFFIX = ".json"
STATUS_SECONDS = 60


def default_exchange() -> Path:
    if sys.platform == "win32":
        # Unlike ProgramData, ordinary users cannot create folders here.
        base = os.environ.get("ProgramFiles", r"C:\Program Files")
        return Path(base) / "AILabAutopilotExecutor" / "exchange"
    return Path("/var/lib/autopilot-exchange")
