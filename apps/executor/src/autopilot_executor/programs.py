"""The only module that starts other programs.

Each program is a fixed file started directly with separate arguments, never
through a shell. Output is thrown away, because it could hold personal data.
"""

import ctypes
import subprocess
import sys
from collections.abc import Sequence
from typing import Literal

Program = Literal["ipconfig", "w32tm", "sc", "shutdown", "resolvectl", "systemctl", "chronyc"]

_LINUX: dict[str, str] = {
    "resolvectl": "/usr/bin/resolvectl",
    "systemctl": "/usr/bin/systemctl",
    "chronyc": "/usr/bin/chronyc",
    "shutdown": "/usr/sbin/shutdown",
}
_WINDOWS = {"ipconfig", "w32tm", "sc", "shutdown"}


def windows_folder(system32: bool = True) -> str:
    """Ask Windows itself, because environment variables can be changed."""
    if sys.platform != "win32":
        raise RuntimeError("Windows only")
    buffer = ctypes.create_unicode_buffer(260)
    kernel = ctypes.windll.kernel32
    ask = kernel.GetSystemDirectoryW if system32 else kernel.GetSystemWindowsDirectoryW
    if not ask(buffer, len(buffer)):
        raise OSError("The Windows folder is unknown.")
    return buffer.value


def locate(program: Program) -> str:
    if sys.platform == "win32":
        if program not in _WINDOWS:
            raise FileNotFoundError(program)
        return f"{windows_folder()}\\{program}.exe"
    return _LINUX[program]


def start(program: Program, arguments: Sequence[str], timeout: int = 60) -> int:
    """Run a program to its end and return its exit code."""
    path = locate(program)
    return subprocess.run(  # noqa: S603 - a fixed path, no shell, arguments from code
        [path, *arguments],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        cwd="/" if sys.platform != "win32" else windows_folder(),
        timeout=timeout,
        check=False,
    ).returncode
