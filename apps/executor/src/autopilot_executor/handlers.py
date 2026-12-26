"""What each allowlisted action does. The catalog in packages/ only describes them."""

import sys
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import psutil
from autopilot_process_catalog import CATALOG as PROCESSES

from autopilot_executor import programs, temp_files

SERVICE_WAIT_SECONDS = 60
UNIT_FOLDERS = ("/etc/systemd/system", "/usr/lib/systemd/system", "/lib/systemd/system")
RESTART_NOTICE = "Your college's IT staff are restarting this computer. Save your work now."


@dataclass(frozen=True)
class Outcome:
    code: str = "ok"
    metrics: dict[str, int] = field(default_factory=dict)


def _by_exit_code(code: int) -> Outcome:
    return Outcome("ok" if code == 0 else "failed")


def refresh_inventory(_: Mapping[str, Any]) -> Outcome:
    memory = psutil.virtual_memory().total
    return Outcome(metrics={"cpu_cores": psutil.cpu_count() or 1, "memory_bytes": memory})


def flush_dns_cache(_: Mapping[str, Any]) -> Outcome:
    if sys.platform == "win32":
        return _by_exit_code(programs.start("ipconfig", ["/flushdns"]))
    if not Path(programs.locate("resolvectl")).exists():
        return Outcome("not_supported")  # This Linux does not keep a DNS cache of its own.
    return _by_exit_code(programs.start("resolvectl", ["flush-caches"]))


def sync_time(_: Mapping[str, Any]) -> Outcome:
    if sys.platform == "win32":
        return _by_exit_code(programs.start("w32tm", ["/resync"]))
    unit = _installed_unit("time_service")
    if unit is None:
        return Outcome("service_not_installed")
    if unit.startswith("chrony"):
        return _by_exit_code(programs.start("chronyc", ["makestep"]))
    # The others check the time as soon as they start.
    return _by_exit_code(programs.start("systemctl", ["restart", unit]))


def clear_temp_files(params: Mapping[str, Any]) -> Outcome:
    tally = temp_files.clear(temp_files.folders(), params["min_age_days"])
    return Outcome(metrics=dict(vars(tally)))


def restart_service(params: Mapping[str, Any]) -> Outcome:
    key = params["service_key"]
    if sys.platform == "win32":
        return _restart_windows_service(PROCESSES[key].windows.service)
    unit = _installed_unit(key)
    if unit is None:
        return Outcome("service_not_installed")
    return _by_exit_code(programs.start("systemctl", ["restart", unit]))


def _installed_unit(key: str) -> str | None:
    for unit in PROCESSES[key].linux.units:
        if any(Path(folder, unit).exists() for folder in UNIT_FOLDERS):
            return unit
    return None


def _restart_windows_service(name: str) -> Outcome:
    if sys.platform != "win32":
        return Outcome("not_supported")

    def reaches(state: str) -> bool:
        deadline = time.monotonic() + SERVICE_WAIT_SECONDS
        while service.status() != state:
            if time.monotonic() > deadline:
                return False
            time.sleep(0.5)
        return True

    try:
        service = psutil.win_service_get(name)
        if service.status() != "stopped":
            programs.start("sc", ["stop", name])
            if not reaches("stopped"):
                return Outcome("failed")
        programs.start("sc", ["start", name])
        return Outcome("ok" if reaches("running") else "failed")
    except psutil.NoSuchProcess:
        return Outcome("service_not_installed")


def restart_computer(params: Mapping[str, Any]) -> Outcome:
    delay = params["delay_seconds"]
    if sys.platform == "win32":
        # "Planned, other" reason, so Windows does not ask why it was restarted.
        arguments = ["/r", "/t", str(delay), "/d", "p:0:0", "/c", RESTART_NOTICE]
    else:
        arguments = ["-r", f"+{-(-delay // 60)}", RESTART_NOTICE]
    return _by_exit_code(programs.start("shutdown", arguments))


def boot_marker() -> str:
    """Changes at every start. Boot times do not work, because clocks get corrected."""
    if sys.platform != "win32":
        return Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    import winreg

    path = r"SYSTEM\CurrentControlSet\Control\Session Manager\Memory Management\PrefetchParameters"
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path) as key:
        return str(winreg.QueryValueEx(key, "BootId")[0])


Handler = Callable[[Mapping[str, Any]], Outcome]
HANDLERS: Mapping[str, Handler] = {
    "refresh_inventory": refresh_inventory,
    "flush_dns_cache": flush_dns_cache,
    "sync_time": sync_time,
    "clear_temp_files": clear_temp_files,
    "restart_service": restart_service,
    "restart_computer": restart_computer,
}
