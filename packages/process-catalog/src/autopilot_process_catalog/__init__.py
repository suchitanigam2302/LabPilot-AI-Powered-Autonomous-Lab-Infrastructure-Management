"""The complete list of system processes that can be monitored.

The reasoning is in docs/PROCESS_CATALOG.md. Adding an entry needs a privacy
review and a new agent release. Never add browsers, office tools, games, chat,
developer tools, script interpreters or anything else a student starts.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Literal

OsFamily = Literal["windows", "linux"]


@dataclass(frozen=True)
class WindowsMatch:
    """One Windows service. Windows itself vouches for the account it runs under."""

    service: str


@dataclass(frozen=True)
class LinuxMatch:
    """Kernel process names (at most 15 characters) and the systemd units behind them."""

    names: frozenset[str]
    units: tuple[str, ...]


@dataclass(frozen=True)
class SystemProcess:
    key: str
    title: str
    purpose: str
    windows: WindowsMatch
    linux: LinuxMatch
    # CPU and memory are reported only where the load itself is the problem.
    reports_usage: bool = False
    # Where "stopped" means something is wrong, rather than idle.
    should_run_on: frozenset[OsFamily] = frozenset()


_ENTRIES = (
    SystemProcess(
        key="antimalware_engine",
        title="Antivirus engine",
        purpose="Scans often cause high CPU use, and a stopped engine leaves a computer exposed.",
        windows=WindowsMatch("WinDefend"),
        linux=LinuxMatch(frozenset({"clamd"}), ("clamav-daemon.service", "clamd@scan.service")),
        reports_usage=True,
        should_run_on=frozenset({"windows", "linux"}),
    ),
    SystemProcess(
        key="os_update",
        title="Operating system updates",
        purpose="Installing updates explains temporary slowness and restarts.",
        windows=WindowsMatch("TrustedInstaller"),
        linux=LinuxMatch(
            frozenset({"unattended-upgr", "packagekitd"}),
            ("unattended-upgrades.service", "packagekit.service"),
        ),
    ),
    SystemProcess(
        key="print_spooler",
        title="Print service",
        purpose="Nobody can print when it stops, which is a common lab fault.",
        windows=WindowsMatch("Spooler"),
        linux=LinuxMatch(frozenset({"cupsd"}), ("cups.service",)),
        # On Linux the print service normally exits when idle.
        should_run_on=frozenset({"windows"}),
    ),
    SystemProcess(
        key="time_service",
        title="Clock synchronization",
        purpose="A wrong clock breaks sign-in and secure websites.",
        windows=WindowsMatch("W32Time"),
        linux=LinuxMatch(
            frozenset({"systemd-timesyn", "chronyd", "ntpd"}),
            ("systemd-timesyncd.service", "chrony.service", "chronyd.service", "ntpsec.service"),
        ),
    ),
)

CATALOG: Mapping[str, SystemProcess] = MappingProxyType({entry.key: entry for entry in _ENTRIES})

__all__ = ["CATALOG", "LinuxMatch", "OsFamily", "SystemProcess", "WindowsMatch"]
