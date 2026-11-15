"""Ask the OS not to slow down work the user is waiting on.

Windows 11 runs a windowless background process, which the backend is, in
"EcoQoS": its threads go to the efficiency cores at a low clock. That is
right for idle housekeeping and wrong for indexing a file or answering a
search, which someone is watching. On an Intel Core Ultra laptop on battery
the embedding model ran at 96 tokens/s throttled and 1,000 tokens/s opted
out, and used less CPU time in total because the work finished sooner.

`user_waiting()` counts such work. While anything is counted, the process
opts out of execution-speed throttling; when the count returns to zero,
Windows decides again. When Battery Saver is on, the user has asked for
efficiency, so the opt-out is skipped. A failed call only logs: this is a
scheduling hint and never a reason to fail the work. Other platforms do
not throttle a child process this way, so this is a no-op there.
"""

from __future__ import annotations

import contextlib
import logging
import sys
import threading
from collections.abc import Iterator

logger = logging.getLogger(__name__)

_LOCK = threading.Lock()
_WAITING = 0


@contextlib.contextmanager
def user_waiting() -> Iterator[None]:
    """Run the block at full speed (nesting and threads share one count)."""
    global _WAITING
    with _LOCK:
        _WAITING += 1
        if _WAITING == 1:
            _apply(fast=not _battery_saver_on())
    try:
        yield
    finally:
        with _LOCK:
            _WAITING -= 1
            if _WAITING == 0:
                _apply(fast=False)


def _apply(*, fast: bool) -> None:
    """fast=True opts out of execution-speed throttling; False returns the
    choice to Windows (the default it had before)."""
    if sys.platform != "win32":
        return
    import ctypes
    from ctypes import wintypes

    class PowerThrottlingState(ctypes.Structure):
        _fields_ = [
            ("Version", wintypes.ULONG),
            ("ControlMask", wintypes.ULONG),
            ("StateMask", wintypes.ULONG),
        ]

    process_power_throttling = 4  # PROCESS_INFORMATION_CLASS
    execution_speed = 0x1  # PROCESS_POWER_THROTTLING_EXECUTION_SPEED
    state = PowerThrottlingState(1, execution_speed if fast else 0, 0)
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        kernel32.SetProcessInformation.argtypes = [
            wintypes.HANDLE,
            ctypes.c_int,
            ctypes.c_void_p,
            wintypes.DWORD,
        ]
        kernel32.SetProcessInformation.restype = wintypes.BOOL
        if not kernel32.SetProcessInformation(
            kernel32.GetCurrentProcess(),
            process_power_throttling,
            ctypes.byref(state),
            ctypes.sizeof(state),
        ):
            logger.debug(
                "could not set power throttling (error %d)", ctypes.get_last_error()
            )
    except (AttributeError, OSError):
        logger.debug("power throttling is not available here", exc_info=True)


def _battery_saver_on() -> bool:
    if sys.platform != "win32":
        return False
    import ctypes
    from ctypes import wintypes

    class SystemPowerStatus(ctypes.Structure):
        _fields_ = [
            ("ACLineStatus", wintypes.BYTE),
            ("BatteryFlag", wintypes.BYTE),
            ("BatteryLifePercent", wintypes.BYTE),
            ("SystemStatusFlag", wintypes.BYTE),
            ("BatteryLifeTime", wintypes.DWORD),
            ("BatteryFullLifeTime", wintypes.DWORD),
        ]

    status = SystemPowerStatus()
    try:
        if not ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(status)):
            return False
    except (AttributeError, OSError):
        return False
    return bool(status.SystemStatusFlag & 1)
