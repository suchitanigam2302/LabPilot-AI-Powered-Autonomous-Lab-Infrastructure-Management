"""Processor, memory and drive readings.

A drive that cannot be read is left out. It is never reported as empty.
"""

import os
import sys
from datetime import datetime

import psutil
from autopilot_contracts import Sample, Volume

MAX_VOLUMES = 32
# Removable drives and system areas. Their names can also identify a person.
_SKIPPED_LINUX = ("/media", "/run", "/mnt", "/boot", "/snap", "/var/snap", "/var/lib/docker")


def _windows_mounts() -> tuple[str, list[str]]:
    main = os.environ.get("SystemDrive", "C:") + "\\"
    fixed = [p.mountpoint for p in psutil.disk_partitions() if "fixed" in p.opts.split(",")]
    return main, sorted(m for m in fixed if m.upper() != main.upper())


def _linux_mounts() -> tuple[str, list[str]]:
    seen = {os.stat("/").st_dev}
    others = []
    for part in sorted(psutil.disk_partitions(), key=lambda p: p.mountpoint):
        mount = part.mountpoint
        if (
            not part.device.startswith("/dev/")
            or part.device.startswith("/dev/loop")
            or "ro" in part.opts.split(",")
            or any(mount == skip or mount.startswith(skip + "/") for skip in _SKIPPED_LINUX)
        ):
            continue
        try:
            # Containers mount single files, which are not drives.
            if not os.path.isdir(mount) or (device := os.stat(mount).st_dev) in seen:
                continue
        except OSError:
            continue
        seen.add(device)
        others.append(mount)
    return "/", others


def volumes() -> list[Volume]:
    """Fixed drives by role. Mount points are never reported."""
    main, others = _windows_mounts() if sys.platform == "win32" else _linux_mounts()
    named = [("system", main), *((f"data_{i}", m) for i, m in enumerate(others, start=1))]
    found = []
    for name, mount in named[:MAX_VOLUMES]:
        try:
            usage = psutil.disk_usage(mount)
        except OSError:
            continue  # For example, an encrypted drive that is locked.
        if usage.total > 0:
            free = min(usage.free, usage.total)
            found.append(Volume(name=name, total_bytes=usage.total, free_bytes=free))
    return found


def _clamp(value: float) -> float:
    return min(100.0, max(0.0, value))


def start_measuring() -> None:
    """Processor use is an average since the previous reading, so take a first one."""
    psutil.cpu_percent(interval=None)


def sample(minute: datetime) -> Sample:
    return Sample(
        ts=minute,
        cpu_percent=_clamp(psutil.cpu_percent(interval=None)),
        memory_percent=_clamp(psutil.virtual_memory().percent),
        volumes=volumes(),
    )
