"""Deletes old files from the system's shared temporary folders.

Anyone can create files there, so a student could plant a link that points
somewhere important. Every file is therefore checked and deleted through an
open handle, which cannot be swapped for a link in between.
"""

import ctypes
import os
import stat
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from autopilot_executor.programs import windows_folder

DAY = 86400
MAX_SECONDS = 600
# Private folders of running services.
PRIVATE_PREFIXES = ("systemd-private-", "snap-private-tmp")


@dataclass
class Tally:
    files_deleted: int = 0
    bytes_freed: int = 0
    files_skipped: int = 0


def folders() -> list[Path]:
    if sys.platform == "win32":
        return [Path(windows_folder(system32=False)) / "Temp"]
    return [Path("/tmp"), Path("/var/tmp")]  # noqa: S108 - cleaned, not used


def clear(roots: list[Path], min_age_days: int) -> Tally:
    tally = Tally()
    now = time.time()
    for root in roots:
        if root.is_dir():
            walk = _clear_windows if sys.platform == "win32" else _clear_linux
            walk(root, now - min_age_days * DAY, now + MAX_SECONDS, tally)
    return tally


def _clear_linux(root: Path, cutoff: float, deadline: float, tally: Tally) -> None:
    if sys.platform == "win32":
        return
    top = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        device = os.fstat(top).st_dev
        # fwalk never follows links and keeps each folder open while we work in it.
        for _, names, files, folder in os.fwalk(".", dir_fd=top, follow_symlinks=False):
            if time.time() > deadline:
                return
            if os.fstat(folder).st_dev != device:
                names.clear()  # Another file system is mounted here.
                continue
            names[:] = [n for n in names if not n.startswith(PRIVATE_PREFIXES)]
            for name in files:
                try:
                    info = os.stat(name, dir_fd=folder, follow_symlinks=False)
                    newest = max(info.st_atime, info.st_mtime, info.st_ctime)
                    if not stat.S_ISREG(info.st_mode) or newest >= cutoff:
                        continue
                    os.unlink(name, dir_fd=folder)
                except OSError:
                    tally.files_skipped += 1
                    continue
                tally.files_deleted += 1
                tally.bytes_freed += info.st_size if info.st_nlink == 1 else 0
    finally:
        os.close(top)


class _FileInformation(ctypes.Structure):
    _fields_ = (
        ("attributes", ctypes.c_uint32),
        ("created", ctypes.c_uint32 * 2),
        ("accessed", ctypes.c_uint32 * 2),
        ("written", ctypes.c_uint32 * 2),
        ("volume", ctypes.c_uint32),
        ("size", ctypes.c_uint32 * 2),
        ("links", ctypes.c_uint32),
        ("index", ctypes.c_uint32 * 2),
    )

    def newest(self) -> float:
        # Windows counts in 100 ns steps since 1601.
        ticks = max(int(t[1] << 32) + t[0] for t in (self.created, self.accessed, self.written))
        return float(ticks / 10_000_000 - 11_644_473_600)


_DELETE = 0x00010000
_READ_ATTRIBUTES = 0x80
_SHARE_ALL = 0x7
_OPEN_EXISTING = 3
_OPEN_LINK_ITSELF = 0x00200000
_ALLOW_FOLDERS = 0x02000000
_FOLDER_OR_LINK = 0x10 | 0x400


class _Handle:
    """An open file. Never follows a link in the last part of the path."""

    _kernel: Any
    _value: ctypes.c_void_p

    def __init__(self, path: str, access: int) -> None:
        if sys.platform != "win32":
            raise RuntimeError("Windows only")
        self._kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        self._kernel.CreateFileW.restype = ctypes.c_void_p
        value = self._kernel.CreateFileW(
            "\\\\?\\" + path,
            access,
            _SHARE_ALL,
            None,
            _OPEN_EXISTING,
            _OPEN_LINK_ITSELF | _ALLOW_FOLDERS,
            None,
        )
        if value in (None, ctypes.c_void_p(-1).value):
            raise OSError(ctypes.get_last_error(), "cannot open")
        self._value = ctypes.c_void_p(value)

    def __enter__(self) -> "_Handle":
        return self

    def __exit__(self, *_: object) -> None:
        self._kernel.CloseHandle(self._value)

    def information(self) -> _FileInformation:
        found = _FileInformation()
        if not self._kernel.GetFileInformationByHandle(self._value, ctypes.byref(found)):
            raise OSError("cannot read information")
        return found

    def real_path(self) -> str:
        """Where the open file really is, after every link in its path."""
        buffer = ctypes.create_unicode_buffer(32768)
        length = self._kernel.GetFinalPathNameByHandleW(self._value, buffer, len(buffer), 0)
        if not 0 < length < len(buffer):
            raise OSError("cannot read the path")
        return buffer.value.casefold()

    def delete(self) -> None:
        yes = ctypes.c_ubyte(1)
        if not self._kernel.SetFileInformationByHandle(self._value, 4, ctypes.byref(yes), 1):
            raise OSError("cannot delete")


def _clear_windows(root: Path, cutoff: float, deadline: float, tally: Tally) -> None:
    with _Handle(str(root), _READ_ATTRIBUTES) as top:
        if top.information().attributes & 0x400:
            return  # The folder itself is a link.
        inside = top.real_path().rstrip("\\") + "\\"
    waiting = [str(root)]
    while waiting and time.time() < deadline:
        try:
            entries = list(os.scandir(waiting.pop()))
        except OSError:
            tally.files_skipped += 1
            continue
        for entry in entries:
            try:
                if entry.is_symlink() or entry.is_junction():
                    continue
                if entry.is_dir(follow_symlinks=False):
                    waiting.append(entry.path)
                    continue
                with _Handle(entry.path, _DELETE | _READ_ATTRIBUTES) as file:
                    info = file.information()
                    if info.attributes & _FOLDER_OR_LINK or info.newest() >= cutoff:
                        continue
                    if not file.real_path().startswith(inside):
                        tally.files_skipped += 1
                        continue
                    file.delete()
            except OSError:
                tally.files_skipped += 1
                continue
            tally.files_deleted += 1
            tally.bytes_freed += (info.size[0] << 32) + info.size[1] if info.links == 1 else 0
