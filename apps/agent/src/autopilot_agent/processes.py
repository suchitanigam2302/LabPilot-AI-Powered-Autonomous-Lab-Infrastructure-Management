"""Readings for the few system processes an administrator selected.

Other processes are never reported, not even as a count. On Windows the agent
asks the service manager only about the selected services and never lists
processes. On Linux it looks for the selected names among system accounts.
"""

import os
import sys
import time
from collections.abc import Iterable
from pathlib import Path

import psutil
from autopilot_contracts import ProcessReading, ProcessState
from autopilot_process_catalog import CATALOG, SystemProcess

# Accounts below this are reserved for the system, so a student cannot use them.
FIRST_PERSONAL_UID = 1000
UNIT_FOLDERS = ("/etc/systemd/system", "/usr/lib/systemd/system", "/lib/systemd/system")


class ProcessReader:
    def __init__(self) -> None:
        # Previous processor time per process, to work out an average.
        self._previous: dict[tuple[int, float], tuple[float, float]] = {}

    def read(self, keys: Iterable[str]) -> list[ProcessReading]:
        entries = [CATALOG[key] for key in keys if key in CATALOG]
        if not entries:
            return []
        if sys.platform == "win32":
            found = [self._windows(entry) for entry in entries]
        else:
            found = self._linux(entries)
        return [reading for reading in found if reading is not None]

    def _windows(self, entry: SystemProcess) -> ProcessReading | None:
        if sys.platform != "win32":
            return None
        try:
            service = psutil.win_service_get(entry.windows.service)
            if service.status() == "running":
                pid = service.pid()
                processes = [psutil.Process(pid)] if pid else []
                return self._running(entry, processes)
            disabled = service.start_type() == "disabled"
        except psutil.NoSuchProcess:
            return ProcessReading(process_key=entry.key, state="not_installed")
        except (psutil.Error, OSError):
            return None  # Unknown is not the same as stopped.
        return ProcessReading(process_key=entry.key, state="disabled" if disabled else "stopped")

    def _linux(self, entries: list[SystemProcess]) -> list[ProcessReading | None]:
        if sys.platform == "win32":
            return []
        if not psutil.pid_exists(1) or not os.path.exists("/proc/1/stat"):
            return []  # The system hides other accounts' processes from us.
        wanted = {name: entry.key for entry in entries for name in entry.linux.names}
        running: dict[str, list[psutil.Process]] = {}
        for process in psutil.process_iter():
            try:
                key = wanted.get(process.name())
                if key and process.uids().real < FIRST_PERSONAL_UID:
                    running.setdefault(key, []).append(process)
            except psutil.Error:
                continue
        return [
            self._running(entry, running[entry.key])
            if entry.key in running
            else ProcessReading(process_key=entry.key, state=_linux_unit_state(entry.linux.units))
            for entry in entries
        ]

    def _running(self, entry: SystemProcess, processes: list[psutil.Process]) -> ProcessReading:
        if not entry.reports_usage:
            return ProcessReading(process_key=entry.key, state="running")
        now = time.monotonic()
        memory = 0
        cpu: float | None = None
        seen = {}
        for process in processes:
            try:
                times = process.cpu_times()
                memory += process.memory_info().rss
                identity = (process.pid, process.create_time())
            except (psutil.Error, OSError):
                continue
            used = sum(times[:2])  # User and system time.
            seen[identity] = (now, used)
            if identity in self._previous:
                then, before = self._previous[identity]
                if now > then:
                    share = 100 * (used - before) / (now - then) / (psutil.cpu_count() or 1)
                    cpu = min(100.0, (cpu or 0) + max(0.0, share))
        self._previous = seen
        return ProcessReading(
            process_key=entry.key,
            state="running",
            cpu_percent=None if cpu is None else round(cpu, 1),
            memory_bytes=memory or None,
        )


def _linux_unit_state(units: Iterable[str]) -> ProcessState:
    installed = [u for u in units if any(Path(f, u).exists() for f in UNIT_FOLDERS)]
    if not installed:
        return "not_installed"
    # systemd starts a unit at boot when it is linked from a ".wants" folder.
    if any(list(Path(UNIT_FOLDERS[0]).glob(f"*.wants/{unit}")) for unit in installed):
        return "stopped"
    return "disabled"
