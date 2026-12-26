"""What the server is told about this computer itself."""

import ctypes
import hashlib
import os
import platform
import re
import socket
import sys
from pathlib import Path

import psutil
from autopilot_contracts import Inventory, OsFamily

_PLACEHOLDER_IDS = {
    b"\x00" * 16,
    b"\xff" * 16,
    # Shipped by some mainboard makers on every unit.
    bytes.fromhex("00020003000400050006000700080009"),
}


def os_family() -> OsFamily | None:
    if sys.platform == "win32":
        return "windows"
    return "linux" if sys.platform == "linux" else None


def system_uuid(table: bytes) -> bytes | None:
    """Find the hardware ID in SMBIOS tables: structure type 1, bytes 8 to 24."""
    position = 0
    while position + 4 <= len(table):
        kind, length = table[position], table[position + 1]
        if length < 4:
            return None
        if kind == 1 and length >= 24 and len(table) >= position + 24:
            value = table[position + 8 : position + 24]
            swapped = value[3::-1] + value[5:3:-1] + value[7:5:-1] + value[8:]
            return None if {value, swapped} & _PLACEHOLDER_IDS else value
        end = table.find(b"\x00\x00", position + length)
        if end < 0:
            return None
        position = end + 2
    return None


def _windows_hardware_id() -> str:
    if sys.platform != "win32":
        raise RuntimeError("Windows only")
    import winreg

    kernel = ctypes.windll.kernel32
    signature = 0x52534D42  # "RSMB"
    size = kernel.GetSystemFirmwareTable(signature, 0, None, 0)
    if size > 8:
        buffer = ctypes.create_string_buffer(size)
        if kernel.GetSystemFirmwareTable(signature, 0, buffer, size) == size:
            if value := system_uuid(buffer.raw[8:]):
                return f"smbios:{value.hex()}"
    # Copied along with a disk image, so it is only a fallback.
    path = r"SOFTWARE\Microsoft\Cryptography"
    access = winreg.KEY_READ | winreg.KEY_WOW64_64KEY
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path, 0, access) as key:
        return f"machine:{winreg.QueryValueEx(key, 'MachineGuid')[0]}"


def _linux_hardware_id() -> str:
    # The SMBIOS ID needs root on Linux, so use built-in network cards. USB
    # adapters are skipped because they move between computers.
    addresses = []
    for card in Path("/sys/class/net").glob("*"):
        device = os.path.realpath(card / "device")
        if "/pci" in device and "/usb" not in device:
            try:
                addresses.append((card / "address").read_text().strip())
            except OSError:
                continue
    if addresses:
        return "network:" + ",".join(sorted(addresses))
    return "machine:" + Path("/etc/machine-id").read_text().strip()


def fingerprint() -> str:
    """A hash that differs between computers, even when their disks are identical."""
    hardware = _windows_hardware_id() if sys.platform == "win32" else _linux_hardware_id()
    return "sha256:" + hashlib.sha256(f"autopilot-fingerprint-v1|{hardware}".encode()).hexdigest()


def os_version() -> str:
    if sys.platform == "win32":
        version = sys.getwindowsversion()
        name = "11" if version.build >= 22000 else str(version.major)
        return f"Windows {name} (build {version.build})"
    try:
        return platform.freedesktop_os_release()["PRETTY_NAME"]
    except (OSError, KeyError):
        return "Linux"


def clean(value: str) -> str:
    return re.sub(r"[\x00-\x1f\x7f]", "", value)[:255] or "unknown"


def inventory() -> Inventory:
    return Inventory(
        hostname=clean(socket.gethostname()),
        os_version=clean(os_version()),
        cpu_cores=psutil.cpu_count(),
        memory_bytes=psutil.virtual_memory().total,
    )
