"""Taskbar tray icon for pathswitch: shows what it is doing, and turns it off or on.

Started at logon in the owner's session by the ``pathswitch-tray`` task (deploy.py) under
``pythonw.exe``: no console, no elevation. Every two seconds it reads the watcher's
status.json and redraws; right-click for the menu:

  * Turn pathswitch OFF / ON: writes the off switch (pathswitch/control.py), which the
    watcher obeys within a second: every game route removed, nothing routed. Off survives a
    reboot. A reboot also clears every route pathswitch ever adds, whatever state it is in.
  * Open log: the watcher's log in Notepad.
  * Quit tray: closes the icon only; the watcher keeps running.

Icons: blue (i) normal, yellow (!) game on a backup network or a data cap reached,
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
from ctypes import wintypes as w
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from pathswitch import traystate
from pathswitch.config import STATE_DIR
from pathswitch.control import CONTROL_PATH, control_text, read_enabled

LOG_PATH = Path(r"C:\ProgramData\netlog\pathswitch.log")
STATUS_PATH = STATE_DIR / "status.json"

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
    traystate.BACKUP: IDI_WARNING,
    traystate.LIMIT: IDI_WARNING,
    traystate.OFF: IDI_ERROR,
    traystate.PROBLEM: IDI_ERROR,
}


def read_status(path: Path = STATUS_PATH) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def write_switch(enabled: bool, path: Path = CONTROL_PATH) -> bool:
    """Write the off switch in place (the owner may modify that file but not create files
    beside it); False when Windows refused."""
    try:
        path.write_text(control_text(enabled), encoding="utf-8")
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


# WINFUNCTYPE exists on Windows only; the fallback keeps the module importable for tests.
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
        self.user32 = ctypes.WinDLL("user32", use_last_error=True)
        self.shell32 = ctypes.WinDLL("shell32")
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
        self.current: traystate.View | None = None
        self._proc = WNDPROC(self._wndproc)  # kept referenced for the window's lifetime
        hinst = ctypes.WinDLL("kernel32").GetModuleHandleW(None)
        wc = WNDCLASSW(lpfnWndProc=self._proc, hInstance=hinst, lpszClassName="pathswitch-tray")
        u.RegisterClassW(ctypes.byref(wc))
        self.hwnd = u.CreateWindowExW(
            0, "pathswitch-tray", "pathswitch", 0, 0, 0, 0, 0, None, None, hinst, None
        )
        self.nid = NOTIFYICONDATAW(cbSize=ctypes.sizeof(NOTIFYICONDATAW), hWnd=self.hwnd, uID=1)
        self.nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
        self.nid.uCallbackMessage = CALLBACK
        self.added = False
        self.refresh()
        u.SetTimer(self.hwnd, 1, 2000, None)

    # ---- drawing ----
    def refresh(self) -> None:
        self.switch_on = read_enabled(CONTROL_PATH, self.switch_on)
        new = traystate.view(read_status(), self.switch_on, dt.datetime.now())
        for title, text in traystate.notices(self.current, new):
            self.notify(title, text, NIIF_WARNING)
        self.current = new
        self.nid.hIcon = self.user32.LoadIconW(None, ctypes.c_void_p(ICONS[new.kind]))
        self.nid.szTip = new.tip[:127]
        self.nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
        self.shell32.Shell_NotifyIconW(
            NIM_MODIFY if self.added else NIM_ADD, ctypes.byref(self.nid)
        )
        self.added = True

    def notify(self, title: str, text: str, flags: int = NIIF_INFO) -> None:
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
        u.AppendMenuW(h, MF_STRING, CMD_QUIT, "Quit tray (pathswitch keeps running)")
        pt = w.POINT()
        u.GetCursorPos(ctypes.byref(pt))
        u.SetForegroundWindow(self.hwnd)
        cmd = u.TrackPopupMenu(h, TPM_RIGHTBUTTON | TPM_RETURNCMD, pt.x, pt.y, 0, self.hwnd, None)
        u.PostMessageW(self.hwnd, WM_NULL, 0, 0)
        u.DestroyMenu(h)
        self.command(cmd)

    def command(self, cmd: int) -> None:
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
        elif cmd == CMD_LOG:
            with contextlib.suppress(OSError):
                os.startfile(LOG_PATH)  # noqa: S606 - opens the log in the owner's editor
        elif cmd == CMD_QUIT:
            self.user32.DestroyWindow(self.hwnd)

    def _wndproc(self, hwnd, msg, wparam, lparam):  # noqa: ANN001 - Win32 callback signature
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
    Tray().loop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
