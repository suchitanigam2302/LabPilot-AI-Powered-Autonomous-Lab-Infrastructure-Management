"""Runs the agent as a Windows service.

Unlike a scheduled task, a service hears about a shutdown before Windows stops
the network, so it can still tell the server.
"""

import ctypes
import logging
import os
import sys
import threading
from collections.abc import Callable

log = logging.getLogger("autopilot_agent")

NAME = "AILabAutopilotAgent"
# From winsvc.h.
OWN_PROCESS = 0x10
STOPPED, STOP_PENDING, RUNNING = 1, 3, 4
CONTROL_STOP, CONTROL_INTERROGATE, CONTROL_PRESHUTDOWN = 1, 4, 15
ACCEPT_STOP, ACCEPT_PRESHUTDOWN = 0x1, 0x100
NOT_IMPLEMENTED = 120
# How long Windows should wait for the agent to finish.
STOP_MILLISECONDS = 10_000


class Status(ctypes.Structure):
    _fields_ = [
        (name, ctypes.c_uint32)
        for name in ("type", "state", "accepted", "exit_code", "own_code", "step", "wait")
    ]


def status(state: int) -> Status:
    accepted = ACCEPT_STOP | ACCEPT_PRESHUTDOWN if state == RUNNING else 0
    wait = STOP_MILLISECONDS if state == STOP_PENDING else 0
    return Status(OWN_PROCESS, state, accepted, 0, 0, 0, wait)


def on_control(control: int, stop: threading.Event, report: Callable[[int], None]) -> int:
    """Answer a request from Windows. Must return at once."""
    if control in (CONTROL_STOP, CONTROL_PRESHUTDOWN):
        report(STOP_PENDING)
        stop.set()
        return 0
    return 0 if control == CONTROL_INTERROGATE else NOT_IMPLEMENTED


def serve(work: Callable[[threading.Event], None]) -> None:
    """Run `work` until Windows stops the service."""
    if sys.platform != "win32":
        raise SystemExit("Only Windows uses this command.")
    from ctypes import wintypes

    api = ctypes.WinDLL("advapi32", use_last_error=True)
    main_type = ctypes.WINFUNCTYPE(None, wintypes.DWORD, ctypes.c_void_p)
    handler_type = ctypes.WINFUNCTYPE(
        wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, ctypes.c_void_p
    )

    class Entry(ctypes.Structure):
        _fields_ = [("name", wintypes.LPWSTR), ("main", main_type)]

    api.RegisterServiceCtrlHandlerExW.argtypes = [wintypes.LPCWSTR, handler_type, ctypes.c_void_p]
    api.RegisterServiceCtrlHandlerExW.restype = ctypes.c_void_p
    api.SetServiceStatus.argtypes = [ctypes.c_void_p, ctypes.POINTER(Status)]
    api.StartServiceCtrlDispatcherW.argtypes = [ctypes.POINTER(Entry)]

    stop = threading.Event()
    handle: list[int] = []

    def report(state: int) -> None:
        if handle:
            api.SetServiceStatus(handle[0], ctypes.byref(status(state)))

    handler = handler_type(lambda control, *_: on_control(control, stop, report))

    def service_main(*_: object) -> None:
        try:
            handle.append(api.RegisterServiceCtrlHandlerExW(NAME, handler, None))
            report(RUNNING)
            work(stop)
        except BaseException:
            log.exception("the agent failed")
            logging.shutdown()
            # Windows restarts a service only if it ends without saying that it stopped.
            os._exit(1)
        report(STOPPED)

    entry = main_type(service_main)
    table = (Entry * 2)(Entry(NAME, entry), Entry(None, main_type()))
    if not api.StartServiceCtrlDispatcherW(table):
        raise SystemExit("Only Windows can start this. Use: autopilot-agent run")
