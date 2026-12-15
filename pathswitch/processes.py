"""Find the game's processes through the Windows API.

``tasklist`` took a second on an idle PC (2026-12-15) and several while a game loaded, so
the watcher saw a launch ten seconds late. A process snapshot takes about 30 ms. Stdlib
only (see pathquality.py).
"""

from __future__ import annotations

import ctypes
import sys
from collections.abc import Iterable, Iterator

SNAPPROCESS = 0x2
INVALID_HANDLE = ctypes.c_void_p(-1).value


class ProcessEntry(ctypes.Structure):
    """PROCESSENTRY32W."""

    _fields_ = [
        ("dwSize", ctypes.c_uint32),
        ("cntUsage", ctypes.c_uint32),
        ("th32ProcessID", ctypes.c_uint32),
        ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", ctypes.c_uint32),
        ("cntThreads", ctypes.c_uint32),
        ("th32ParentProcessID", ctypes.c_uint32),
        ("pcPriClassBase", ctypes.c_int32),
        ("dwFlags", ctypes.c_uint32),
        ("szExeFile", ctypes.c_wchar * 260),
    ]


def matching(processes: Iterable[tuple[str, int]], images: Iterable[str]) -> set[int]:
    """PIDs whose image is one of ``images``, case-insensitively."""
    want = {i.lower() for i in images}
    return {pid for name, pid in processes if name.lower() in want}


def snapshot() -> Iterator[tuple[str, int]]:
    """(image, pid) of every running process. Raises OSError when Windows refuses."""
    if sys.platform != "win32":
        raise OSError("CreateToolhelp32Snapshot is Windows-only")
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
    kernel.CreateToolhelp32Snapshot.argtypes = [ctypes.c_uint32, ctypes.c_uint32]
    for step in (kernel.Process32FirstW, kernel.Process32NextW):
        step.argtypes = [ctypes.c_void_p, ctypes.POINTER(ProcessEntry)]
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = kernel.CreateToolhelp32Snapshot(SNAPPROCESS, 0)
    if handle == INVALID_HANDLE:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        entry = ProcessEntry(dwSize=ctypes.sizeof(ProcessEntry))
        more = kernel.Process32FirstW(handle, ctypes.byref(entry))
        while more:
            yield entry.szExeFile, entry.th32ProcessID
            more = kernel.Process32NextW(handle, ctypes.byref(entry))
    finally:
        kernel.CloseHandle(handle)
