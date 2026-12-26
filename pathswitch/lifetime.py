"""One lifetime for all of pathswitch: the tray, the watcher and the tunnel's service.

The owner starts and quits the tray; the rest follows it (asked 2026-12-24, when only the
icon could be switched off and the watcher ran regardless).

  * The watcher needs SYSTEM and the tray has no elevation, so the tray starts the watcher's
    scheduled task, which has no trigger of its own and which signed-in users may run but not
    change (scripts/deploy.py). The tray asks again while the watcher is not answering, which
    is also how a crashed one comes back.
  * The tray holds a named mutex while it is open. Windows drops it however the tray ends, a
    crash or a sign-out included, so the watcher never outlives it by mistake.
  * The watcher starts the tunnel's service, and when it ends gives everything back.

Quit is told apart from a crash by a mark in control.json (pathswitch.control): after a quit
the watcher ends at once; without the mark it waits ``GRACE_S`` for a tray being replaced, and
holds a routed game's connection until the game exits. Stdlib only.
"""

from __future__ import annotations

import ctypes
import subprocess
import sys

TASK = "pathswitch"
MUTEX = "Global\\pathswitch-open"  # Global: the watcher runs in another session
GRACE_S = 10.0
RETRY_S = 5.0  # between two asks: Windows ignores one while the last watcher is still ending
NO_WINDOW = 0x08000000  # CREATE_NO_WINDOW
SYNCHRONIZE = 0x00100000
ERROR_FILE_NOT_FOUND = 2


def start_cmd() -> list[str]:
    """argv starting the watcher; Windows ignores it when one runs already."""
    return ["schtasks", "/Run", "/TN", TASK]


def service_name(tunnel: str) -> str:
    """The Windows service WireGuard runs ``tunnel`` as."""
    return f"WireGuardTunnel${tunnel}"


def service_cmd(tunnel: str, on: bool) -> list[str]:
    """argv starting or stopping the tunnel's service, returning once it has."""
    return ["net", "start" if on else "stop", service_name(tunnel)]


def start_watcher() -> str | None:
    """Ask Windows to start the watcher; why it would not, or None."""
    try:
        r = subprocess.run(  # noqa: S603 - start_cmd() is a fixed argv, nothing in it is input
            start_cmd(),
            capture_output=True,
            text=True,
            timeout=10,
            creationflags=NO_WINDOW,
            check=False,
        )
    except (OSError, ValueError, subprocess.SubprocessError) as e:
        return f"{type(e).__name__}: {e}"
    return None if r.returncode == 0 else (r.stderr or r.stdout).strip()


def hold_open() -> int | None:
    """Say that the tray is open, until this process ends. The handle, never to be closed."""
    if sys.platform != "win32":
        return None
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateMutexW.restype = ctypes.c_void_p
    return kernel.CreateMutexW(None, False, MUTEX)


def tray_open(name: str = MUTEX) -> bool:
    """Whether a tray is open in any session. Only "no such name" says no: any other refusal
    means the name is there."""
    if sys.platform != "win32":
        return False
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenMutexW.restype = ctypes.c_void_p
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = kernel.OpenMutexW(SYNCHRONIZE, False, name)
    if handle:
        kernel.CloseHandle(handle)
        return True
    return ctypes.get_last_error() != ERROR_FILE_NOT_FOUND


class Follower:
    """The watcher's side: when to end, given what the tray is doing."""

    def __init__(self) -> None:
        self.gone_since: float | None = None
        self.holding = False  # going on without a tray, for a routed game alone

    def ending(self, now: float, is_open: bool, quit_asked: bool, game_on: bool) -> str | None:
        """Why the watcher should end now, or None to go on."""
        if is_open:
            self.gone_since, self.holding = None, False
            return None
        if quit_asked:
            return "the owner quit pathswitch"
        if self.gone_since is None:
            self.gone_since = now
        if now - self.gone_since < GRACE_S:
            return None
        self.holding = game_on
        return None if game_on else "the tray is not open"
