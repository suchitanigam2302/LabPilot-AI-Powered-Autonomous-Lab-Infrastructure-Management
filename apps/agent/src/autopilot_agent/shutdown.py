"""Windows ends console programs at shutdown without the signals that Python knows.

Linux needs nothing here, because systemd sends SIGTERM.
"""

import sys
import threading

# From wincon.h: the console window was closed, or the computer shuts down.
CLOSE, SHUTDOWN = 2, 6
# Windows ends the program after about 5 seconds in any case.
WAIT_SECONDS = 4.5
_handlers: list[object] = []


def on_console_event(event: int, stop: threading.Event, finished: threading.Event) -> bool:
    """Runs in a thread of its own. The program ends as soon as this returns."""
    if event not in (CLOSE, SHUTDOWN):
        return False
    stop.set()
    finished.wait(WAIT_SECONDS)
    return True


def finish_before_shutdown(stop: threading.Event, finished: threading.Event) -> None:
    """Set `stop` when Windows shuts down, and hold it up briefly until `finished` is set."""
    if sys.platform == "win32":
        import ctypes

        handler = ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_uint)(
            lambda event: on_console_event(event, stop, finished)
        )
        # Windows keeps only the address, so Python must not free it.
        _handlers.append(handler)
        ctypes.windll.kernel32.SetConsoleCtrlHandler(handler, True)
