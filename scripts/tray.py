"""pathswitch as the owner sees it: opening this starts it, quitting this ends it.

Started in the owner's session by its entry in Windows' Startup apps, when the owner has that
on, or from the Start menu's "pathswitch" (deploy.py installs both), under ``pythonw.exe``: no
console, no elevation. It starts the watcher, and starts it again while it does not answer;
the watcher ends when this does (pathswitch/lifetime.py). Every two seconds it reads the watcher's
status.json and redraws; right-click for the menu:

  * Turn pathswitch OFF / ON: writes the off switch (pathswitch/control.py), which the
    watcher obeys within a second: every game route removed, nothing routed. Off survives a
    reboot. A reboot also clears every route pathswitch ever adds, whatever state it is in.
  * Open log: the watcher's log in Notepad. The tray keeps its own beside it, tray.log:
    a line when it starts, every notice it shows with the reason, and each time the
    watcher stopped answering (UNANSWERED) and answered again (RECOVERED). The icon turns
    red at once; the notice waits traystate.PATIENCE_S, as most such times are over by then.
  * Quit pathswitch: ends all of it, the watcher and the tunnel too. In a routed game the
    menu says that this disconnects it.

Icons: blue (i) normal or starting, yellow (!) game on a backup network or a data cap reached,
red (x) off or the watcher not answering. Notifications for every change that costs
mobile data (pathswitch/traystate.py). Windows-only, stdlib only (ctypes).
"""

from __future__ import annotations

import contextlib
import ctypes
import datetime as dt
import json
import os
import sys
import time
from ctypes import wintypes as w
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from pathswitch import lifetime, traystate
from pathswitch.config import STATE_DIR
from pathswitch.control import CONTROL_PATH, control_text, read_enabled

LOG_PATH = Path(r"C:\ProgramData\netlog\pathswitch.log")
STATUS_PATH = STATE_DIR / "status.json"
# Users may create files in netlog (deploy.py's ACL), not write the watcher's log there.
TRAY_LOG = LOG_PATH.with_name("tray.log")

WM_DESTROY, WM_COMMAND, WM_TIMER, WM_NULL = 0x0002, 0x0111, 0x0113, 0x0000
WM_LBUTTONUP, WM_RBUTTONUP, WM_APP = 0x0202, 0x0205, 0x8000
NIM_ADD, NIM_MODIFY, NIM_DELETE = 0, 1, 2
NIF_MESSAGE, NIF_ICON, NIF_TIP, NIF_INFO = 0x1, 0x2, 0x4, 0x10
NIIF_INFO, NIIF_WARNING = 0x1, 0x2
IDI_ERROR, IDI_WARNING, IDI_INFORMATION = 32513, 32515, 32516
MF_STRING, MF_GRAYED, MF_SEPARATOR = 0x0, 0x1, 0x800
TPM_RIGHTBUTTON, TPM_RETURNCMD = 0x2, 0x100
CMD_TOGGLE, CMD_LOG, CMD_QUIT = 1, 2, 3
ERROR_ALREADY_EXISTS = 183
CALLBACK = WM_APP + 1

ICONS = {
    traystate.OK: IDI_INFORMATION,
    traystate.STARTING: IDI_INFORMATION,
    traystate.BACKUP: IDI_WARNING,
    traystate.LIMIT: IDI_WARNING,
    traystate.OFF: IDI_ERROR,
    traystate.PROBLEM: IDI_ERROR,
}


def read_status_why(path: Path = STATUS_PATH) -> tuple[dict | None, str]:
    """status.json as a dict, or None and why not (for the tray's log)."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        return None, f"{type(e).__name__}: {e}"
    if not isinstance(data, dict):
        return None, f"not a JSON object: {type(data).__name__}"
    return data, ""


def read_status(path: Path = STATUS_PATH) -> dict | None:
    return read_status_why(path)[0]


def notice_line(title: str, text: str, why: str = "") -> str:
    """The log line for a notice the tray shows: what the owner read, then why."""
    line = f"NOTICE {title}: {text}"
    return f"{line} [{why}]" if why else line


def log_line(text: str, now: dt.datetime, path: Path = TRAY_LOG) -> bool:
    """Append one line to the tray's log, stamped like the watcher's; False when Windows
    refused. Every notice the tray shows goes here: a pop-up is gone in seconds, and the
    watcher's log is SYSTEM's alone, so the owner's tray cannot write to it."""
    stamp = now.strftime("%Y-%m-%d %H:%M:%S.") + f"{now.microsecond // 1000:03d}"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as f:
            f.write(f"{stamp} {' '.join(text.split())}\n")
    except OSError:
        return False
    return True


def awake_s() -> float:
    """Seconds on a clock that stops while the PC sleeps. ``time.monotonic`` does so
    everywhere but on Windows, where it counts the hours asleep too."""
    if sys.platform != "win32":
        return time.monotonic()
    ticks = ctypes.c_ulonglong()  # of 100 ns
    ctypes.WinDLL("kernel32").QueryUnbiasedInterruptTime(ctypes.byref(ticks))
    return ticks.value / 1e7


def write_switch(enabled: bool, path: Path = CONTROL_PATH, quitting: bool = False) -> bool:
    """Write the off switch in place (the owner may modify that file but not create files
    beside it); False when Windows refused."""
    try:
        path.write_text(control_text(enabled, quitting), encoding="utf-8")
    except OSError:
        return False
    return True


class GUID(ctypes.Structure):
    _fields_ = [("data", ctypes.c_ubyte * 16)]


class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [
        ("cbSize", w.DWORD),
        ("hWnd", w.HWND),
        ("uID", w.UINT),
        ("uFlags", w.UINT),
        ("uCallbackMessage", w.UINT),
        ("hIcon", w.HICON),
        ("szTip", w.WCHAR * 128),
        ("dwState", w.DWORD),
        ("dwStateMask", w.DWORD),
        ("szInfo", w.WCHAR * 256),
        ("uVersion", w.UINT),
        ("szInfoTitle", w.WCHAR * 64),
        ("dwInfoFlags", w.DWORD),
        ("guidItem", GUID),
        ("hBalloonIcon", w.HICON),
    ]


# Both exist on Windows only; the fallbacks keep the module importable for tests.
WinDLL: Any = getattr(ctypes, "WinDLL", None)
WNDPROC = getattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE)(
    ctypes.c_ssize_t, w.HWND, w.UINT, w.WPARAM, w.LPARAM
)


class WNDCLASSW(ctypes.Structure):
    _fields_ = [
        ("style", w.UINT),
        ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", w.HINSTANCE),
        ("hIcon", w.HICON),
        ("hCursor", w.HANDLE),
        ("hbrBackground", w.HBRUSH),
        ("lpszMenuName", w.LPCWSTR),
        ("lpszClassName", w.LPCWSTR),
    ]


class Tray:
    def __init__(self) -> None:
        self.user32 = WinDLL("user32", use_last_error=True)
        self.shell32 = WinDLL("shell32")
        u = self.user32
        u.DefWindowProcW.argtypes = [w.HWND, w.UINT, w.WPARAM, w.LPARAM]
        u.DefWindowProcW.restype = ctypes.c_ssize_t
        u.LoadIconW.argtypes = [w.HINSTANCE, ctypes.c_void_p]
        u.LoadIconW.restype = w.HICON
        u.CreateWindowExW.argtypes = [
            w.DWORD,
            w.LPCWSTR,
            w.LPCWSTR,
            w.DWORD,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            w.HWND,
            w.HMENU,
            w.HINSTANCE,
            w.LPVOID,
        ]
        u.CreateWindowExW.restype = w.HWND
        u.AppendMenuW.argtypes = [w.HMENU, w.UINT, ctypes.c_size_t, w.LPCWSTR]
        u.TrackPopupMenu.argtypes = [
            w.HMENU,
            w.UINT,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            w.HWND,
            ctypes.c_void_p,
        ]
        u.CreatePopupMenu.restype = w.HMENU
        u.PostMessageW.argtypes = [w.HWND, w.UINT, w.WPARAM, w.LPARAM]
        u.SetTimer.argtypes = [w.HWND, ctypes.c_size_t, w.UINT, ctypes.c_void_p]
        self.shell32.Shell_NotifyIconW.argtypes = [w.DWORD, ctypes.POINTER(NOTIFYICONDATAW)]
        self.taskbar_created = u.RegisterWindowMessageW("TaskbarCreated")
        self.switch_on = read_enabled(CONTROL_PATH, True)
        write_switch(self.switch_on)  # clears the mark an earlier quit left
        self.game_on = False  # a routed game is running
        self.asked: float | None = None  # when the watcher was last asked to start (awake_s)
        self.current: traystate.View | None = None  # what the icon shows
        # What the owner knows of (traystate.settle).
        self.told: traystate.View | None = traystate.View(
            traystate.STARTING, "pathswitch: starting"
        )
        self.outage: traystate.Outage | None = None  # the watcher not answering, while it lasts
        self._proc = WNDPROC(self._wndproc)  # kept referenced for the window's lifetime
        hinst = WinDLL("kernel32").GetModuleHandleW(None)
        wc = WNDCLASSW(lpfnWndProc=self._proc, hInstance=hinst, lpszClassName="pathswitch-tray")
        u.RegisterClassW(ctypes.byref(wc))
        self.hwnd = u.CreateWindowExW(
            0, "pathswitch-tray", "pathswitch", 0, 0, 0, 0, 0, None, None, hinst, None
        )
        self.nid = NOTIFYICONDATAW(cbSize=ctypes.sizeof(NOTIFYICONDATAW), hWnd=self.hwnd, uID=1)
        self.nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
        self.nid.uCallbackMessage = CALLBACK
        self.added = False
        # checks/tray_check.py counts false alarms from the first start that says "notices after".
        log_line(
            f"TRAY START pid {os.getpid()}, notices after {traystate.PATIENCE_S:.0f} s awake: "
            f"{Path(__file__).resolve()}",
            dt.datetime.now(),
        )
        self.refresh()
        if not self.switch_on:
            self.notify(
                "pathswitch is still turned OFF",
                "Games are not protected. Right-click the icon and turn it on.",
            )
        u.SetTimer(self.hwnd, 1, int(traystate.READ_S * 1000), None)

    # ---- the watcher ----
    def ensure_watcher(self, status: dict | None, now: dt.datetime, awake: float) -> None:
        """Start the watcher when the tray opens, and again while it does not answer."""
        if self.asked is not None and (
            not traystate.stale(status, now) or awake - self.asked < lifetime.RETRY_S
        ):
            return
        self.asked = awake
        if refused := lifetime.start_watcher():
            log_line(f"START REFUSED: {refused}", now)

    # ---- drawing ----
    def refresh(self) -> None:
        self.switch_on = read_enabled(CONTROL_PATH, self.switch_on)
        now = dt.datetime.now()
        status, read_error = read_status_why()
        self.game_on = bool(status and status.get("game"))
        self.ensure_watcher(status, now, awake_s())
        new = traystate.view(status, self.switch_on, now)
        why = ""
        if new.kind == traystate.PROBLEM:
            why = traystate.problem_reason(status, now, read_error)
        before, outage, awake = self.told, self.outage, awake_s()
        self.told, self.outage = traystate.settle(before, new, outage, awake)
        known = before is not None and before.kind != traystate.STARTING
        if outage is None and self.outage is not None and known:
            log_line(f"UNANSWERED: {why}", now)
        for title, text in traystate.notices(before, self.told):
            self.notify(title, text, NIIF_WARNING, why)
        if outage is not None and self.outage is None:
            log_line(f"RECOVERED: {new.tip} [{outage.describe(awake)}]", now)
        self.current = view = traystate.shown(self.told, new)
        self.nid.hIcon = self.user32.LoadIconW(None, ctypes.c_void_p(ICONS[view.kind]))
        self.nid.szTip = view.tip[:127]
        self.nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
        self.shell32.Shell_NotifyIconW(
            NIM_MODIFY if self.added else NIM_ADD, ctypes.byref(self.nid)
        )
        self.added = True

    def notify(self, title: str, text: str, flags: int = NIIF_INFO, why: str = "") -> None:
        log_line(notice_line(title, text, why), dt.datetime.now())
        self.nid.uFlags = NIF_INFO
        self.nid.szInfoTitle = title[:63]
        self.nid.szInfo = text[:255]
        self.nid.dwInfoFlags = flags
        if self.added:
            self.shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(self.nid))

    # ---- menu ----
    def menu(self) -> None:
        u = self.user32
        h = u.CreatePopupMenu()
        u.AppendMenuW(h, MF_STRING | MF_GRAYED, 0, (self.current.tip if self.current else "")[:120])
        u.AppendMenuW(h, MF_SEPARATOR, 0, None)
        u.AppendMenuW(h, MF_STRING, CMD_TOGGLE, traystate.toggle_label(self.switch_on))
        u.AppendMenuW(h, MF_STRING, CMD_LOG, "Open log")
        quit_label = traystate.quit_label(self.game_on)
        u.AppendMenuW(h, MF_STRING, CMD_QUIT, quit_label)
        pt = w.POINT()
        u.GetCursorPos(ctypes.byref(pt))
        u.SetForegroundWindow(self.hwnd)
        cmd = u.TrackPopupMenu(h, TPM_RIGHTBUTTON | TPM_RETURNCMD, pt.x, pt.y, 0, self.hwnd, None)
        u.PostMessageW(self.hwnd, WM_NULL, 0, 0)
        u.DestroyMenu(h)
        self.command(cmd, quit_label)

    def command(self, cmd: int, quit_label: str) -> None:
        """Do what the owner chose; ``quit_label`` is what Quit read in the menu."""
        if cmd == CMD_TOGGLE:
            want = not self.switch_on
            if write_switch(want):
                self.switch_on = want
                self.notify(
                    "pathswitch " + ("ON" if want else "OFF"),
                    "Games are protected again from their next launch."
                    if want
                    else "Game routes removed within a second. Games use the normal connection.",
                )
            else:
                self.notify(
                    "Could not change pathswitch", f"Windows refused to write {CONTROL_PATH}."
                )
            self.refresh()
        elif cmd == CMD_LOG and sys.platform == "win32":
            with contextlib.suppress(OSError):
                os.startfile(LOG_PATH)  # noqa: S606 - opens the log in the owner's editor
        elif cmd == CMD_QUIT:
            write_switch(self.switch_on, quitting=True)
            log_line(f"QUIT by the owner: {quit_label}", dt.datetime.now())
            self.user32.DestroyWindow(self.hwnd)

    def _wndproc(self, hwnd: int, msg: int, wparam: int, lparam: int) -> int:
        if msg == CALLBACK and lparam in (WM_RBUTTONUP, WM_LBUTTONUP):
            self.menu()
            return 0
        if msg == WM_TIMER:
            self.refresh()
            return 0
        if msg == self.taskbar_created:  # Explorer restarted: the icon must be added again
            self.added = False
            self.refresh()
            return 0
        if msg == WM_DESTROY:
            self.shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(self.nid))
            self.user32.PostQuitMessage(0)
            return 0
        return self.user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def loop(self) -> None:
        msg = w.MSG()
        while self.user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            self.user32.TranslateMessage(ctypes.byref(msg))
            self.user32.DispatchMessageW(ctypes.byref(msg))


def main() -> int:
    if sys.platform != "win32":
        print("the tray is Windows-only")
        return 1
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW(None, False, "Local\\pathswitch-tray")
    if ctypes.get_last_error() == ERROR_ALREADY_EXISTS:
        return 0  # one icon per session
    lifetime.hold_open()
    Tray().loop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
